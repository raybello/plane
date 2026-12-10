# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Read-only PR diff API (F8.4): fetches pull request file patches from GitHub using contents:read."""

from typing import Any, Dict, List, Optional, Tuple

from rest_framework import status
from rest_framework.response import Response

from plane.integrations.api.development import IssueDevelopmentEndpoint
from plane.integrations.api.views import SessionAPIView, forbidden, workspace_role
from plane.integrations.constants import EntityKind
from plane.integrations.github.client import GitHubClient
from plane.integrations.github.errors import GitHubError, GitHubNotFound, GitHubRequestError
from plane.integrations.models import ExternalEntity, IntegrationInstallation, WorkItemExternalLink
from plane.integrations.preferences import get_settings

DEFAULT_PER_PAGE = 30
MAX_PER_PAGE = 100
MAX_PATCH_CHARS = 100_000
CODE_ACCESS_ERROR = (
    "Code access (contents:read) is required to view pull request diffs. "
    "Enable repository contents read permission on the GitHub App installation."
)


def _parse_pagination(request) -> Tuple[int, int]:
    try:
        page = max(1, int(request.GET.get("page", 1)))
    except (TypeError, ValueError):
        page = 1
    try:
        per_page = int(request.GET.get("per_page", DEFAULT_PER_PAGE))
    except (TypeError, ValueError):
        per_page = DEFAULT_PER_PAGE
    per_page = max(1, min(MAX_PER_PAGE, per_page))
    return page, per_page


def _has_code_access(workspace_id, installation: IntegrationInstallation) -> bool:
    """Check F1.7 code-access toggle and installation permissions."""
    if not get_settings(workspace_id).get("code_access_enabled", True):
        return False
    config = installation.config or {}
    if config.get("code_access_enabled") is False:
        return False
    permissions = installation.permissions or {}
    if permissions and permissions.get("contents") not in ("read", "write"):
        return False
    return True


def _serialize_file(raw: Dict[str, Any]) -> Dict[str, Any]:
    patch: Optional[str] = raw.get("patch")
    additions = int(raw.get("additions") or 0)
    deletions = int(raw.get("deletions") or 0)
    changes = int(raw.get("changes") or (additions + deletions))
    file_status = str(raw.get("status") or "modified")

    is_binary = False
    truncated = False
    if patch is None:
        if changes == 0 and additions == 0 and deletions == 0 and file_status != "renamed":
            is_binary = True
        elif changes > 0:
            truncated = True
    elif len(patch) > MAX_PATCH_CHARS:
        patch = patch[:MAX_PATCH_CHARS]
        truncated = True

    return {
        "filename": raw.get("filename") or "",
        "previous_filename": raw.get("previous_filename"),
        "status": file_status,
        "additions": additions,
        "deletions": deletions,
        "changes": changes,
        "patch": patch,
        "is_binary": is_binary,
        "truncated": truncated,
        "blob_url": raw.get("blob_url") or "",
    }


def _fetch_pr_diff_response(request, entity: ExternalEntity) -> Response:
    if entity.repository_id is None or not entity.number:
        return Response({"error": "Pull request repository information is missing."}, status=status.HTTP_404_NOT_FOUND)

    repository = entity.repository
    installation = repository.installation
    if not _has_code_access(entity.workspace_id, installation):
        return Response(
            {"code": "code_access_required", "error": CODE_ACCESS_ERROR},
            status=status.HTTP_403_FORBIDDEN,
        )

    page, per_page = _parse_pagination(request)
    client = GitHubClient.for_installation(installation.external_installation_id)
    try:
        raw_files = client.get(
            f"/repos/{repository.full_name}/pulls/{entity.number}/files",
            params={"page": page, "per_page": per_page},
        )
    except GitHubRequestError as exc:
        if exc.status == 403:
            return Response(
                {"code": "code_access_required", "error": CODE_ACCESS_ERROR},
                status=status.HTTP_403_FORBIDDEN,
            )
        return Response({"error": f"GitHub error: {exc}"}, status=status.HTTP_502_BAD_GATEWAY)
    except GitHubNotFound:
        # GitHub returns 404 for private repos when contents:read is missing or repo access was revoked.
        return Response(
            {"code": "code_access_required", "error": CODE_ACCESS_ERROR},
            status=status.HTTP_403_FORBIDDEN,
        )
    except GitHubError as exc:
        return Response({"error": f"GitHub error: {exc}"}, status=status.HTTP_502_BAD_GATEWAY)

    files_list: List[Dict[str, Any]] = [_serialize_file(item) for item in (raw_files or [])]
    data = entity.data or {}
    changed_files = data.get("changed_files")
    if changed_files is None:
        changed_files = len(files_list)
    additions = data.get("additions")
    if additions is None:
        additions = sum(item["additions"] for item in files_list)
    deletions = data.get("deletions")
    if deletions is None:
        deletions = sum(item["deletions"] for item in files_list)

    has_more = len(files_list) == per_page and (
        data.get("changed_files") is None or page * per_page < int(data["changed_files"])
    )

    return Response(
        {
            "pull_request": {
                "id": str(entity.id),
                "number": entity.number,
                "title": entity.title,
                "repo": repository.full_name,
                "state": entity.state,
                "head_ref": data.get("head_ref", ""),
                "base_ref": data.get("base_ref", ""),
                "html_url": entity.url,
                "additions": additions,
                "deletions": deletions,
                "changed_files": changed_files,
            },
            "page": page,
            "per_page": per_page,
            "has_more": has_more,
            "files": files_list,
        }
    )


class IssuePullRequestDiffEndpoint(SessionAPIView):
    """Read-only diff for a pull request linked to a work item."""

    def get(self, request, slug, project_id, issue_id, entity_id):
        issue, _ = IssueDevelopmentEndpoint()._issue(request, slug, project_id, issue_id)
        if issue is None:
            return forbidden()

        linked = (
            WorkItemExternalLink.objects.filter(
                issue=issue,
                entity_id=entity_id,
                is_skipped=False,
                entity__kind=EntityKind.PULL_REQUEST,
                entity__workspace_id=issue.workspace_id,
            )
            .select_related("entity__repository__installation")
            .first()
        )
        if linked is None:
            return Response({"error": "Linked pull request not found."}, status=status.HTTP_404_NOT_FOUND)

        return _fetch_pr_diff_response(request, linked.entity)


class WorkspacePullRequestDiffEndpoint(SessionAPIView):
    """GET /api/integrations/workspaces/<slug>/github/pull-requests/<entity_id>/diff/"""

    def get(self, request, slug, entity_id):
        workspace, _ = workspace_role(request.user, slug)
        if workspace is None:
            return forbidden()

        entity = (
            ExternalEntity.objects.filter(
                pk=entity_id,
                workspace=workspace,
                kind=EntityKind.PULL_REQUEST,
            )
            .select_related("repository__installation")
            .first()
        )
        if entity is None:
            return Response({"error": "Pull request not found."}, status=status.HTTP_404_NOT_FOUND)

        return _fetch_pr_diff_response(request, entity)
