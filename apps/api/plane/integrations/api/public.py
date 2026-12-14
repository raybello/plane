# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Public REST API (/api/v1/) endpoints for GitHub development links and branch names (F8.1).

Each work item route exists twice: by UUID (`projects/<project_id>/work-items/<uuid>/…`) and by
identifier (`work-items/<KEY-123>/…`, AGENT_PLAN A1). The identifier routes also accept a UUID.
"""

from django.urls import path
from rest_framework import status
from rest_framework.response import Response

from plane.api.views.base import BaseAPIView
from plane.db.models import Issue
from plane.integrations.agents.access import AccessDenied, work_item_for
from plane.integrations.agents.resolve import WorkItemNotFound
from plane.integrations.agents.tokens import project_scope_denial
from plane.integrations.api.agent_tools import urlpatterns as agent_tool_urlpatterns
from plane.integrations.api.agents_public import urlpatterns as agent_urlpatterns
from plane.integrations.api.development import PR_URL_RE, project_role, serialize_link
from plane.integrations.api.views import ADMIN, MEMBER, workspace_role
from plane.integrations.conf import is_github_integration_enabled
from plane.integrations.constants import EntityKind, LinkType
from plane.integrations.github.client import GitHubClient
from plane.integrations.github.errors import GitHubError, GitHubNotFound
from plane.integrations.github.git_workflow import branch_name, personal_format
from plane.integrations.github.linkback import sync_linkback
from plane.integrations.agents.attribution import describe as describe_attribution
from plane.integrations.github.pull_requests import upsert_pull_request
from plane.integrations.github.previews import active_previews
from plane.integrations.linking.service import link_manually, unlink_manually
from plane.integrations.models import (
    ExternalEntity,
    IntegrationInstallation,
    IntegrationRepository,
    WorkItemExternalLink,
)
from plane.integrations.preferences import get_settings

VALID_LINK_TYPES = (LinkType.CLOSES, LinkType.CONTRIBUTES, LinkType.RELATES)


def _serialize_pr(link: WorkItemExternalLink) -> dict:
    entity = link.entity
    data = entity.data or {}
    return {
        "link_id": str(link.id),
        "entity_id": str(entity.id),
        "link_type": link.link_type,
        "source": link.source,
        "created_at": link.created_at,
        "repository": entity.repository.full_name if entity.repository_id else None,
        "number": entity.number,
        "title": entity.title,
        "url": entity.url,
        "state": entity.state,
        "author_login": entity.author_login,
        "agent": describe_attribution(entity),
        "head_ref": data.get("head_ref", ""),
        "base_ref": data.get("base_ref", ""),
        "draft": bool(data.get("draft", False)),
        "merged_at": data.get("merged_at"),
        "closed_at": data.get("closed_at"),
        "additions": data.get("additions"),
        "deletions": data.get("deletions"),
        "changed_files": data.get("changed_files"),
        "reviews": data.get("reviews") or {},
        "requested_reviewers": data.get("requested_reviewers") or [],
        "requested_teams": data.get("requested_teams") or [],
        "checks": data.get("checks"),
        "previews": active_previews(entity),
        "updated_at": entity.external_updated_at or entity.updated_at,
    }


def _serialize_branch(link: WorkItemExternalLink) -> dict:
    entity = link.entity
    return {
        "link_id": str(link.id),
        "entity_id": str(entity.id),
        "link_type": link.link_type,
        "source": link.source,
        "created_at": link.created_at,
        "repository": entity.repository.full_name if entity.repository_id else None,
        "name": entity.external_id,
        "url": entity.url,
        "state": entity.state,
        "author_login": entity.author_login,
        "agent": describe_attribution(entity),
        "updated_at": entity.external_updated_at or entity.updated_at,
    }


def _serialize_commit(link: WorkItemExternalLink) -> dict:
    entity = link.entity
    data = entity.data or {}
    return {
        "link_id": str(link.id),
        "entity_id": str(entity.id),
        "link_type": link.link_type,
        "source": link.source,
        "created_at": link.created_at,
        "repository": entity.repository.full_name if entity.repository_id else None,
        "sha": entity.external_id,
        "message": data.get("message") or entity.title,
        "branch": data.get("branch", ""),
        "url": entity.url,
        "author_login": entity.author_login,
        "agent": describe_attribution(entity),
        "updated_at": entity.external_updated_at or entity.updated_at,
    }


class _WorkItemDevelopmentPublicBase(BaseAPIView):
    """Base view for /api/v1/ work item development endpoints with API-key auth and membership checks."""

    def _resolve_issue(self, request, slug, project_id, work_item_id, *, require_write: bool = False):
        workspace, ws_role = workspace_role(request.user, slug)
        if workspace is None:
            return None, Response(
                {"error": "You don't have permission to access this workspace."},
                status=status.HTTP_403_FORBIDDEN,
            )
        issue = (
            Issue.issue_objects.filter(workspace=workspace, project_id=project_id, pk=work_item_id)
            .select_related("project", "workspace")
            .first()
        )
        if issue is None:
            return None, Response({"error": "Work item not found."}, status=status.HTTP_404_NOT_FOUND)
        scope_error = project_scope_denial(request, issue.project_id)
        if scope_error:
            return None, Response({"error": scope_error}, status=status.HTTP_403_FORBIDDEN)
        role = project_role(request.user, issue)
        effective_role = role if role is not None else (ADMIN if ws_role == ADMIN else None)
        if effective_role is None:
            return None, Response(
                {"error": "You don't have permission to access this project."},
                status=status.HTTP_403_FORBIDDEN,
            )
        if require_write and effective_role < MEMBER:
            return None, Response(
                {"error": "You don't have permission to modify development links on this work item."},
                status=status.HTTP_403_FORBIDDEN,
            )
        return issue, None


class WorkItemDevelopmentPublicAPIEndpoint(_WorkItemDevelopmentPublicBase):
    """GET /api/v1/workspaces/<slug>/projects/<project_id>/work-items/<work_item_id>/development/"""

    def get(self, request, slug, project_id, work_item_id):
        issue, error = self._resolve_issue(request, slug, project_id, work_item_id)
        if error is not None:
            return error

        enabled = is_github_integration_enabled()
        connected = enabled and IntegrationInstallation.objects.filter(workspace_id=issue.workspace_id).exists()
        pull_requests = []
        branches = []
        commits = []
        if connected:
            queryset = (
                WorkItemExternalLink.objects.filter(issue=issue, is_skipped=False)
                .select_related("entity__repository")
                .exclude(entity__kind=EntityKind.BRANCH, entity__state="deleted")
                .order_by("created_at")
            )
            for link in queryset:
                kind = link.entity.kind
                if kind == EntityKind.PULL_REQUEST:
                    pull_requests.append(_serialize_pr(link))
                elif kind == EntityKind.BRANCH:
                    branches.append(_serialize_branch(link))
                elif kind == EntityKind.COMMIT:
                    commits.append(_serialize_commit(link))

        return Response(
            {
                "enabled": connected,
                "work_item_id": str(issue.id),
                "identifier": f"{issue.project.identifier}-{issue.sequence_id}",
                "pull_requests": pull_requests,
                "branches": branches,
                "commits": commits,
            }
        )


class WorkItemDevelopmentLinksPublicAPIEndpoint(_WorkItemDevelopmentPublicBase):
    """POST /api/v1/workspaces/<slug>/projects/<project_id>/work-items/<work_item_id>/development/links/"""

    def post(self, request, slug, project_id, work_item_id):
        issue, error = self._resolve_issue(request, slug, project_id, work_item_id, require_write=True)
        if error is not None:
            return error

        data = request.data or {}
        link_type = str(data.get("link_type") or LinkType.CLOSES).strip()
        if link_type not in VALID_LINK_TYPES:
            return Response(
                {"error": f"Invalid link_type. Must be one of: {', '.join(VALID_LINK_TYPES)}."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        kind = str(data.get("kind") or "").strip().lower()
        branch_ref = str(data.get("branch") or "").strip()
        if kind == "branch" or (branch_ref and not data.get("url") and not data.get("number")):
            return self._link_branch(request, issue, data, branch_ref, link_type)
        return self._link_pull_request(request, issue, data, link_type)

    def _link_branch(self, request, issue, data, branch_ref: str, link_type: str):
        repo_name = str(data.get("repository") or "").strip()
        if not repo_name or not branch_ref:
            return Response(
                {"error": "Both 'repository' and 'branch' are required to link a branch."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        repository = (
            IntegrationRepository.objects.filter(
                workspace_id=issue.workspace_id,
                full_name__iexact=repo_name,
                removed_at__isnull=True,
            )
            .select_related("installation")
            .first()
        )
        if repository is None:
            return Response(
                {"error": "That repository isn't connected to this workspace."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        entity, _ = ExternalEntity.objects.update_or_create(
            provider=repository.installation.provider,
            repository=repository,
            kind=EntityKind.BRANCH,
            external_id=branch_ref,
            defaults={
                "workspace_id": repository.workspace_id,
                "title": branch_ref,
                "url": f"{repository.html_url}/tree/{branch_ref}" if repository.html_url else "",
                "state": "active",
            },
        )
        link = link_manually(entity, issue, link_type, request.user)
        link.refresh_from_db()
        return Response(serialize_link(link), status=status.HTTP_201_CREATED)

    def _link_pull_request(self, request, issue, data, link_type: str):
        url_value = str(data.get("url") or "").strip()
        host = None
        if url_value:
            match = PR_URL_RE.match(url_value)
            if not match:
                return Response(
                    {"error": "Provide a valid GitHub pull request URL or 'repository' and 'number'."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            host = match.group("host")
            repo_name = match.group("repo")
            pr_number = int(match.group("number"))
        else:
            repo_name = str(data.get("repository") or "").strip()
            raw_number = data.get("number")
            if not repo_name or raw_number is None:
                return Response(
                    {"error": "Provide a pull request 'url', or both 'repository' and 'number'."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            try:
                pr_number = int(raw_number)
                if pr_number <= 0:
                    raise ValueError
            except (TypeError, ValueError):
                return Response({"error": "Pull request 'number' must be a positive integer."}, status=400)

        repo_qs = IntegrationRepository.objects.filter(
            workspace_id=issue.workspace_id,
            full_name__iexact=repo_name,
            removed_at__isnull=True,
        ).select_related("installation")
        if host:
            repo_qs = repo_qs.filter(installation__host__iexact=host)
        repository = repo_qs.first()
        if repository is None:
            return Response(
                {"error": "That repository isn't connected to this workspace."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        client = GitHubClient.for_installation(repository.installation.external_installation_id)
        try:
            pr = client.get(f"/repos/{repository.full_name}/pulls/{pr_number}")
        except GitHubNotFound:
            return Response({"error": "Pull request not found."}, status=status.HTTP_404_NOT_FOUND)
        except GitHubError as exc:
            return Response({"error": f"GitHub error: {exc}"}, status=status.HTTP_502_BAD_GATEWAY)

        entity, _ = upsert_pull_request(repository, pr)
        link = link_manually(entity, issue, link_type, request.user)
        try:
            sync_linkback(entity, client)
        except GitHubError:
            pass
        link.refresh_from_db()
        return Response(serialize_link(link), status=status.HTTP_201_CREATED)


class WorkItemDevelopmentLinkDetailPublicAPIEndpoint(_WorkItemDevelopmentPublicBase):
    """DELETE /api/v1/workspaces/<slug>/projects/<project_id>/work-items/<work_item_id>/development/links/<link_id>/"""

    def delete(self, request, slug, project_id, work_item_id, link_id):
        issue, error = self._resolve_issue(request, slug, project_id, work_item_id, require_write=True)
        if error is not None:
            return error

        link = (
            WorkItemExternalLink.objects.filter(issue=issue, pk=link_id)
            .select_related("entity__repository__installation")
            .first()
        )
        if link is None:
            return Response({"error": "Development link not found."}, status=status.HTTP_404_NOT_FOUND)

        unlink_manually(link, request.user)
        entity = link.entity
        if entity.repository_id and entity.kind in (EntityKind.PULL_REQUEST, EntityKind.ISSUE):
            try:
                sync_linkback(
                    entity, GitHubClient.for_installation(entity.repository.installation.external_installation_id)
                )
            except GitHubError:
                pass
        return Response(status=status.HTTP_204_NO_CONTENT)


class WorkItemBranchNamePublicAPIEndpoint(_WorkItemDevelopmentPublicBase):
    """GET /api/v1/workspaces/<slug>/projects/<project_id>/work-items/<work_item_id>/development/branch-name/"""

    def get(self, request, slug, project_id, work_item_id):
        issue, error = self._resolve_issue(request, slug, project_id, work_item_id)
        if error is not None:
            return error

        template = (
            personal_format(issue.workspace_id, request.user.id)
            or get_settings(issue.workspace_id)["branch_name_format"]
        )
        return Response(
            {
                "branch_name": branch_name(issue, request.user),
                "template": template,
                "identifier": f"{issue.project.identifier}-{issue.sequence_id}",
            }
        )


# --- identifier routes (AGENT_PLAN A1) -------------------------------------------------------------


class _IdentifierRouteMixin:
    """Resolve the work item from `work-items/<KEY-123>/` instead of a project and UUID."""

    def _resolve_issue(self, request, slug, project_id, work_item_id, *, require_write: bool = False):
        # On identifier routes project_id is None and work_item_id holds KEY-123 (or a UUID).
        try:
            return work_item_for(request.user, slug, work_item_id, write=require_write, request=request), None
        except WorkItemNotFound as exc:
            return None, Response(exc.as_dict(), status=status.HTTP_404_NOT_FOUND)
        except AccessDenied as exc:
            return None, Response({"error": exc.message}, status=exc.status)


class WorkItemDevelopmentByIdentifierAPIEndpoint(_IdentifierRouteMixin, WorkItemDevelopmentPublicAPIEndpoint):
    """GET /api/v1/workspaces/<slug>/work-items/<KEY-123>/development/"""

    def get(self, request, slug, work_item):
        return super().get(request, slug, None, work_item)


class WorkItemDevelopmentLinksByIdentifierAPIEndpoint(_IdentifierRouteMixin, WorkItemDevelopmentLinksPublicAPIEndpoint):
    """POST /api/v1/workspaces/<slug>/work-items/<KEY-123>/development/links/"""

    def post(self, request, slug, work_item):
        return super().post(request, slug, None, work_item)


class WorkItemDevelopmentLinkDetailByIdentifierAPIEndpoint(
    _IdentifierRouteMixin, WorkItemDevelopmentLinkDetailPublicAPIEndpoint
):
    """DELETE /api/v1/workspaces/<slug>/work-items/<KEY-123>/development/links/<link_id>/"""

    def delete(self, request, slug, work_item, link_id):
        return super().delete(request, slug, None, work_item, link_id)


class WorkItemBranchNameByIdentifierAPIEndpoint(_IdentifierRouteMixin, WorkItemBranchNamePublicAPIEndpoint):
    """GET /api/v1/workspaces/<slug>/work-items/<KEY-123>/development/branch-name/"""

    def get(self, request, slug, work_item):
        return super().get(request, slug, None, work_item)


urlpatterns = [
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/work-items/<uuid:work_item_id>/development/",
        WorkItemDevelopmentPublicAPIEndpoint.as_view(http_method_names=["get"]),
        name="public-work-item-development",
    ),
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/work-items/<uuid:work_item_id>/development/links/",
        WorkItemDevelopmentLinksPublicAPIEndpoint.as_view(http_method_names=["post"]),
        name="public-work-item-development-links",
    ),
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/work-items/<uuid:work_item_id>/development/links/<uuid:link_id>/",
        WorkItemDevelopmentLinkDetailPublicAPIEndpoint.as_view(http_method_names=["delete"]),
        name="public-work-item-development-link-detail",
    ),
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/work-items/<uuid:work_item_id>/development/branch-name/",
        WorkItemBranchNamePublicAPIEndpoint.as_view(http_method_names=["get"]),
        name="public-work-item-development-branch-name",
    ),
    path(
        "workspaces/<str:slug>/work-items/<str:work_item>/development/",
        WorkItemDevelopmentByIdentifierAPIEndpoint.as_view(http_method_names=["get"]),
        name="public-work-item-development-by-identifier",
    ),
    path(
        "workspaces/<str:slug>/work-items/<str:work_item>/development/links/",
        WorkItemDevelopmentLinksByIdentifierAPIEndpoint.as_view(http_method_names=["post"]),
        name="public-work-item-development-links-by-identifier",
    ),
    path(
        "workspaces/<str:slug>/work-items/<str:work_item>/development/links/<uuid:link_id>/",
        WorkItemDevelopmentLinkDetailByIdentifierAPIEndpoint.as_view(http_method_names=["delete"]),
        name="public-work-item-development-link-detail-by-identifier",
    ),
    path(
        "workspaces/<str:slug>/work-items/<str:work_item>/development/branch-name/",
        WorkItemBranchNameByIdentifierAPIEndpoint.as_view(http_method_names=["get"]),
        name="public-work-item-development-branch-name-by-identifier",
    ),
    *agent_urlpatterns,
    *agent_tool_urlpatterns,
]

# Agent conventions block (E1), API-key auth.
from plane.integrations.api.agent_conventions import public_urlpatterns as agent_conventions_patterns  # noqa: E402

urlpatterns += agent_conventions_patterns

# Agent subscriptions and loop state (C1, C3), API-key auth.
from plane.integrations.api.agent_triggers import public_urlpatterns as agent_trigger_patterns  # noqa: E402

urlpatterns += agent_trigger_patterns
