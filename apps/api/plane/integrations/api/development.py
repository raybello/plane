# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Development panel API: the branches, PRs, commits and GitHub issues linked to a work item."""

import re

from rest_framework import status
from rest_framework.response import Response

from plane.db.models import Issue, ProjectMember
from plane.integrations.api.views import ADMIN, SessionAPIView, forbidden, workspace_role
from plane.integrations.conf import is_github_integration_enabled
from plane.integrations.constants import EntityKind, LinkType
from plane.integrations.github.client import GitHubClient
from plane.integrations.github.errors import GitHubError, GitHubNotFound
from plane.integrations.github.linkback import sync_linkback
from plane.integrations.github.pull_requests import upsert_pull_request
from plane.integrations.linking.service import link_manually, unlink_manually
from plane.integrations.models import (
    IntegrationInstallation,
    IntegrationRepoProjectMapping,
    IntegrationRepository,
    SyncRecord,
    WorkItemExternalLink,
)
from plane.integrations.preferences import get_settings, update_settings

PR_URL_RE = re.compile(r"^https?://(?P<host>[^/]+)/(?P<repo>[^/]+/[^/]+)/pull/(?P<number>\d+)(?:[/?#].*)?$")
ENTITY_ORDER = {EntityKind.PULL_REQUEST: 0, EntityKind.BRANCH: 1, EntityKind.COMMIT: 2, EntityKind.ISSUE: 3}
DATA_FIELDS = (
    "head_ref",
    "base_ref",
    "draft",
    "merged_at",
    "closed_at",
    "additions",
    "deletions",
    "changed_files",
    "author",
    "reviews",
    "requested_reviewers",
    "requested_teams",
    "checks",
    "previews",
    "message",
    "branch",
)


def project_role(user, issue):
    member = ProjectMember.objects.filter(project_id=issue.project_id, member=user, is_active=True).first()
    return member.role if member else None


def serialize_link(link):
    entity = link.entity
    sync = None
    if link.link_type == LinkType.SYNCED:
        record = SyncRecord.objects.filter(entity=entity, issue_id=link.issue_id, comment__isnull=True).first()
        sync = {
            "last_synced_at": record.last_synced_at if record else None,
            "last_error": record.last_error if record else "",
        }
    return {
        "sync": sync,
        "id": str(link.id),
        "link_type": link.link_type,
        "source": link.source,
        "created_at": link.created_at,
        "entity": {
            "id": str(entity.id),
            "kind": entity.kind,
            "number": entity.number,
            "title": entity.title,
            "url": entity.url,
            "state": entity.state,
            "author_login": entity.author_login,
            "external_id": entity.external_id,
            "repository": entity.repository.full_name if entity.repository_id else None,
            "updated_at": entity.external_updated_at or entity.updated_at,
            "data": {key: entity.data[key] for key in DATA_FIELDS if key in entity.data},
        },
    }


class IssueDevelopmentEndpoint(SessionAPIView):
    def _issue(self, request, slug, project_id, issue_id):
        workspace, workspace_role_value = workspace_role(request.user, slug)
        if workspace is None:
            return None, None
        issue = (
            Issue.issue_objects.filter(workspace=workspace, project_id=project_id, pk=issue_id)
            .select_related("project", "workspace")
            .first()
        )
        if issue is None:
            return None, None
        role = project_role(request.user, issue)
        if role is None and workspace_role_value != ADMIN:
            return None, None
        return issue, role if role is not None else ADMIN

    def get(self, request, slug, project_id, issue_id):
        issue, role = self._issue(request, slug, project_id, issue_id)
        if issue is None:
            return forbidden()
        enabled = is_github_integration_enabled()
        connected = enabled and IntegrationInstallation.objects.filter(workspace_id=issue.workspace_id).exists()
        links = []
        if connected:
            queryset = (
                WorkItemExternalLink.objects.filter(issue=issue, is_skipped=False)
                .select_related("entity__repository")
                .exclude(entity__kind=EntityKind.BRANCH, entity__state="deleted")
            )
            links = sorted(
                (serialize_link(link) for link in queryset),
                key=lambda item: (ENTITY_ORDER.get(item["entity"]["kind"], 9), str(item["entity"]["updated_at"])),
            )
        sync_targets = []
        if connected and not any(item["link_type"] == LinkType.SYNCED for item in links):
            sync_targets = [
                {"mapping_id": str(mapping.id), "repository": mapping.repository.full_name}
                for mapping in IntegrationRepoProjectMapping.objects.filter(
                    project_id=issue.project_id, issue_sync_direction__in=["outbound", "bidirectional"]
                ).select_related("repository")
            ]
        return Response(
            {
                "enabled": connected,
                "can_edit": role is not None and role >= 15,
                "links": links,
                "sync_targets": sync_targets,
            }
        )

    def post(self, request, slug, project_id, issue_id):
        """Link a pull request by URL."""
        issue, role = self._issue(request, slug, project_id, issue_id)
        if issue is None or role < 15:
            return forbidden()
        match = PR_URL_RE.match(str(request.data.get("url") or "").strip())
        if not match:
            return Response({"error": "Paste a GitHub pull request URL."}, status=status.HTTP_400_BAD_REQUEST)
        link_type = request.data.get("link_type") or LinkType.CONTRIBUTES
        if link_type not in (LinkType.CLOSES, LinkType.CONTRIBUTES, LinkType.RELATES):
            return Response({"error": "Unknown link type."}, status=status.HTTP_400_BAD_REQUEST)

        repository = (
            IntegrationRepository.objects.filter(
                workspace_id=issue.workspace_id,
                full_name__iexact=match.group("repo"),
                installation__host__iexact=match.group("host"),
                removed_at__isnull=True,
            )
            .select_related("installation")
            .first()
        )
        if repository is None:
            return Response(
                {"error": "That repository isn't connected to this workspace."}, status=status.HTTP_400_BAD_REQUEST
            )
        client = GitHubClient.for_installation(repository.installation.external_installation_id)
        try:
            pr = client.get(f"/repos/{repository.full_name}/pulls/{match.group('number')}")
        except GitHubNotFound:
            return Response({"error": "Pull request not found."}, status=status.HTTP_404_NOT_FOUND)
        except GitHubError as exc:
            return Response({"error": f"GitHub error: {exc}"}, status=status.HTTP_502_BAD_GATEWAY)

        entity, _ = upsert_pull_request(repository, pr)
        link = link_manually(entity, issue, link_type, request.user)
        try:
            sync_linkback(entity, client)
        except GitHubError:
            pass  # the link stands; the comment catches up on the next PR event
        link.refresh_from_db()
        return Response(serialize_link(link), status=status.HTTP_201_CREATED)


class IssueDevelopmentLinkEndpoint(SessionAPIView):
    def delete(self, request, slug, project_id, issue_id, link_id):
        issue, role = IssueDevelopmentEndpoint()._issue(request, slug, project_id, issue_id)
        if issue is None or role < 15:
            return forbidden()
        link = (
            WorkItemExternalLink.objects.filter(issue=issue, pk=link_id)
            .select_related("entity__repository__installation")
            .first()
        )
        if link is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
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


BADGE_PRIORITY = {"open": 0, "draft": 1, "merged": 2, "closed": 3}


class ProjectPullRequestBadgesEndpoint(SessionAPIView):
    """Per work item PR summary for list and board views: one request per project."""

    def get(self, request, slug, project_id):
        workspace, ws_role = workspace_role(request.user, slug)
        if workspace is None:
            return forbidden()
        if (
            ws_role != ADMIN
            and not ProjectMember.objects.filter(project_id=project_id, member=request.user, is_active=True).exists()
        ):
            return forbidden()
        if not is_github_integration_enabled():
            return Response({"enabled": False, "items": {}})
        links = WorkItemExternalLink.objects.filter(
            project_id=project_id,
            workspace=workspace,
            is_skipped=False,
            entity__kind=EntityKind.PULL_REQUEST,
            link_type__in=[LinkType.CLOSES, LinkType.CONTRIBUTES],
        ).values("issue_id", "entity__state", "entity__data__checks__state")
        items = {}
        for link in links:
            key = str(link["issue_id"])
            item = items.setdefault(key, {"count": 0, "state": "closed", "checks": None})
            item["count"] += 1
            state = link["entity__state"]
            if BADGE_PRIORITY.get(state, 9) < BADGE_PRIORITY.get(item["state"], 9):
                item["state"] = state
            if state in ("open", "draft") and link["entity__data__checks__state"]:
                if item["checks"] != "failure":
                    item["checks"] = link["entity__data__checks__state"]
        return Response({"enabled": True, "items": items})


class WorkspaceGitHubSettingsEndpoint(SessionAPIView):
    def get(self, request, slug):
        workspace, role = workspace_role(request.user, slug)
        if workspace is None:
            return forbidden()
        return Response(get_settings(workspace.id))

    def patch(self, request, slug):
        workspace, role = workspace_role(request.user, slug)
        if role != ADMIN:
            return forbidden()
        try:
            return Response(update_settings(workspace.id, dict(request.data)))
        except ValueError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
