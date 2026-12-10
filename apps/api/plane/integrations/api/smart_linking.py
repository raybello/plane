# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Smart linking API: list, accept and dismiss auto-link suggestions on merged pull requests."""

from typing import Any, Dict, List, Set

from rest_framework import status
from rest_framework.response import Response

from plane.db.models import Issue, ProjectMember
from plane.integrations.api.development import serialize_link
from plane.integrations.api.views import ADMIN, MEMBER, SessionAPIView, forbidden, workspace_role
from plane.integrations.constants import EntityKind, LinkType
from plane.integrations.github.client import GitHubClient
from plane.integrations.github.errors import GitHubError
from plane.integrations.github.linkback import sync_linkback
from plane.integrations.linking.service import link_manually
from plane.integrations.models import ExternalEntity, WorkItemExternalLink


class SmartLinkingSuggestionsEndpoint(SessionAPIView):
    """List merged PRs that have pending auto-link suggestions in the workspace."""

    def get(self, request, slug):
        workspace, role = workspace_role(request.user, slug)
        if workspace is None or role is None or role < MEMBER:
            return forbidden()

        entities = list(
            ExternalEntity.objects.filter(
                workspace=workspace,
                kind=EntityKind.PULL_REQUEST,
                data__has_key="auto_link_suggestions",
            )
            .select_related("repository")
            .order_by("-updated_at")[:50]
        )
        if not entities:
            return Response([])

        accessible_project_ids: Set[str] = set()
        if role != ADMIN:
            accessible_project_ids = {
                str(pid)
                for pid in ProjectMember.objects.filter(
                    workspace=workspace, member=request.user, is_active=True
                ).values_list("project_id", flat=True)
            }

        entity_ids = [entity.id for entity in entities]
        linked_pairs = {
            (str(row["entity_id"]), str(row["issue_id"]))
            for row in WorkItemExternalLink.objects.filter(entity_id__in=entity_ids, is_skipped=False).values(
                "entity_id", "issue_id"
            )
        }

        candidate_issue_ids: Set[str] = set()
        for entity in entities:
            for item in entity.data.get("auto_link_suggestions") or []:
                if isinstance(item, dict) and item.get("status") == "pending" and item.get("issue_id"):
                    candidate_issue_ids.add(str(item["issue_id"]))

        live_issues = {
            str(issue.id): issue
            for issue in Issue.issue_objects.filter(workspace=workspace, pk__in=candidate_issue_ids).select_related(
                "project"
            )
        }

        results: List[Dict[str, Any]] = []
        for entity in entities:
            pending: List[Dict[str, Any]] = []
            for item in entity.data.get("auto_link_suggestions") or []:
                if not isinstance(item, dict) or item.get("status") != "pending":
                    continue
                issue_id = str(item.get("issue_id") or "")
                issue = live_issues.get(issue_id)
                if issue is None:
                    continue
                if role != ADMIN and str(issue.project_id) not in accessible_project_ids:
                    continue
                if (str(entity.id), issue_id) in linked_pairs:
                    continue
                pending.append(
                    {
                        "issue_id": issue_id,
                        "identifier": f"{issue.project.identifier}-{issue.sequence_id}",
                        "name": issue.name,
                        "project_id": str(issue.project_id),
                        "score": item.get("score", 0),
                        "reason": item.get("reason", ""),
                        "status": "pending",
                    }
                )
            if not pending:
                continue
            pending.sort(key=lambda row: row["score"], reverse=True)
            results.append(
                {
                    "entity_id": str(entity.id),
                    "number": entity.number,
                    "title": entity.title,
                    "url": entity.url,
                    "repository": entity.repository.full_name if entity.repository_id else None,
                    "author_login": entity.author_login,
                    "merged_at": entity.data.get("merged_at"),
                    "suggestions": pending,
                }
            )
        return Response(results)


class SmartLinkingSuggestionAcceptEndpoint(SessionAPIView):
    """Accept a pending auto-link suggestion: link the work item and mark it accepted."""

    def post(self, request, slug, entity_id):
        workspace, ws_role = workspace_role(request.user, slug)
        if workspace is None or ws_role is None or ws_role < MEMBER:
            return forbidden()

        entity = (
            ExternalEntity.objects.filter(workspace=workspace, pk=entity_id, kind=EntityKind.PULL_REQUEST)
            .select_related("repository__installation")
            .first()
        )
        if entity is None:
            return Response({"error": "Pull request not found."}, status=status.HTTP_404_NOT_FOUND)

        issue_id = str(request.data.get("issue_id") or "").strip()
        if not issue_id:
            return Response({"error": "issue_id is required."}, status=status.HTTP_400_BAD_REQUEST)

        link_type = request.data.get("link_type") or LinkType.CONTRIBUTES
        if link_type not in (LinkType.CLOSES, LinkType.CONTRIBUTES, LinkType.RELATES):
            return Response({"error": "Unknown link type."}, status=status.HTTP_400_BAD_REQUEST)

        issue = (
            Issue.issue_objects.filter(workspace=workspace, pk=issue_id).select_related("project", "workspace").first()
        )
        if issue is None:
            return Response({"error": "Work item not found."}, status=status.HTTP_404_NOT_FOUND)

        if ws_role != ADMIN:
            has_project_edit = ProjectMember.objects.filter(
                project_id=issue.project_id, member=request.user, is_active=True, role__gte=MEMBER
            ).exists()
            if not has_project_edit:
                return forbidden()

        link = link_manually(entity, issue, link_type, request.user)

        suggestions = list(entity.data.get("auto_link_suggestions") or [])
        updated = []
        found = False
        for item in suggestions:
            if isinstance(item, dict) and str(item.get("issue_id")) == str(issue.id):
                updated.append({**item, "status": "accepted"})
                found = True
            else:
                updated.append(item)
        if found:
            entity.data = {**entity.data, "auto_link_suggestions": updated}
            ExternalEntity.objects.filter(pk=entity.pk).update(data=entity.data)

        if entity.repository_id:
            try:
                sync_linkback(
                    entity,
                    GitHubClient.for_installation(entity.repository.installation.external_installation_id),
                )
            except GitHubError:
                pass

        link.refresh_from_db()
        return Response(
            {
                "entity_id": str(entity.id),
                "issue_id": str(issue.id),
                "status": "accepted",
                "link": serialize_link(link),
            }
        )


class SmartLinkingSuggestionDismissEndpoint(SessionAPIView):
    """Dismiss a pending auto-link suggestion so it won't reappear."""

    def post(self, request, slug, entity_id):
        workspace, ws_role = workspace_role(request.user, slug)
        if workspace is None or ws_role is None or ws_role < MEMBER:
            return forbidden()

        entity = ExternalEntity.objects.filter(workspace=workspace, pk=entity_id, kind=EntityKind.PULL_REQUEST).first()
        if entity is None:
            return Response({"error": "Pull request not found."}, status=status.HTTP_404_NOT_FOUND)

        issue_id = str(request.data.get("issue_id") or "").strip()
        if not issue_id:
            return Response({"error": "issue_id is required."}, status=status.HTTP_400_BAD_REQUEST)

        suggestions = list(entity.data.get("auto_link_suggestions") or [])
        updated = []
        found = False
        for item in suggestions:
            if isinstance(item, dict) and str(item.get("issue_id")) == issue_id:
                updated.append({**item, "status": "dismissed"})
                found = True
            else:
                updated.append(item)

        if not found:
            return Response({"error": "Suggestion not found."}, status=status.HTTP_404_NOT_FOUND)

        entity.data = {**entity.data, "auto_link_suggestions": updated}
        ExternalEntity.objects.filter(pk=entity.pk).update(data=entity.data)
        return Response({"entity_id": str(entity.id), "issue_id": issue_id, "status": "dismissed"})
