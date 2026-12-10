# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Pull request views computed from stored entities: the personal Reviews view and a project's PR list."""

from datetime import timedelta
from typing import Dict, Iterable, List, Optional, Set

from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework import status
from rest_framework.response import Response

from plane.db.models import ProjectMember
from plane.integrations.api.views import ADMIN, SessionAPIView, forbidden, workspace_role
from plane.integrations.conf import is_github_integration_enabled
from plane.integrations.constants import EntityKind
from plane.integrations.models import (
    ExternalEntity,
    ExternalUserMapping,
    IntegrationRepoProjectMapping,
    IntegrationUserAccount,
    WorkItemExternalLink,
)

RECENTLY_MERGED_DAYS = 14
MAX_ITEMS = 50
PROJECT_PAGE_SIZE = 100
PROJECT_MAX_PAGE_SIZE = 500
PR_STATES = ("open", "draft", "merged", "closed")


def review_summary(data: dict) -> Dict[str, int]:
    states = [review.get("state") for review in (data.get("reviews") or {}).values()]
    return {
        "approved": states.count("APPROVED"),
        "changes_requested": states.count("CHANGES_REQUESTED"),
        "commented": states.count("COMMENTED"),
        "pending": len(data.get("requested_reviewers") or []) + len(data.get("requested_teams") or []),
    }


def serialize_pull_request(entity: ExternalEntity, work_items: Optional[List[dict]] = None) -> dict:
    data = entity.data or {}
    checks = data.get("checks") or {}
    return {
        "id": str(entity.id),
        "number": entity.number,
        "title": entity.title,
        "url": entity.url,
        "state": entity.state,
        "repository": entity.repository.full_name if entity.repository_id else None,
        "author_login": entity.author_login,
        "author_avatar_url": (data.get("author") or {}).get("avatar_url", ""),
        "head_ref": data.get("head_ref", ""),
        "base_ref": data.get("base_ref", ""),
        "created_at": data.get("created_at"),
        "merged_at": data.get("merged_at"),
        "updated_at": entity.external_updated_at or entity.updated_at,
        "additions": data.get("additions"),
        "deletions": data.get("deletions"),
        "requested_reviewers": data.get("requested_reviewers") or [],
        "requested_teams": data.get("requested_teams") or [],
        "reviews": {
            login: {"state": review.get("state"), "avatar_url": review.get("avatar_url", "")}
            for login, review in (data.get("reviews") or {}).items()
        },
        "review_summary": review_summary(data),
        "checks": {key: checks.get(key) for key in ("state", "total", "failed", "pending")} if checks else None,
        "work_items": work_items or [],
    }


def linked_work_items(entity_ids: Iterable, *, project_ids: Optional[Set] = None) -> Dict[str, List[dict]]:
    """Active links per entity, limited to `project_ids` when given."""
    links = WorkItemExternalLink.objects.filter(
        entity_id__in=list(entity_ids), is_skipped=False, issue__deleted_at__isnull=True
    ).select_related("issue__project", "issue__state")
    if project_ids is not None:
        links = links.filter(project_id__in=project_ids)
    result: Dict[str, List[dict]] = {}
    for link in links.order_by("created_at"):
        issue = link.issue
        result.setdefault(str(link.entity_id), []).append(
            {
                "id": str(issue.id),
                "project_id": str(issue.project_id),
                "identifier": f"{issue.project.identifier}-{issue.sequence_id}",
                "name": issue.name,
                "link_type": link.link_type,
                "state_name": issue.state.name if issue.state_id else "",
                "state_group": issue.state.group if issue.state_id else "",
                "state_color": issue.state.color if issue.state_id else "",
            }
        )
    return result


def visible_project_ids(user, workspace, role) -> Optional[Set]:
    """None means every project (workspace admins)."""
    if role == ADMIN:
        return None
    return set(
        ProjectMember.objects.filter(
            member=user, workspace=workspace, is_active=True, deleted_at__isnull=True
        ).values_list("project_id", flat=True)
    )


def github_identities(user, workspace) -> Dict[str, Set]:
    """The GitHub logins and ids a Plane user is known by in this workspace."""
    logins: Set[str] = set()
    ids: Set[int] = set()
    for login, external_id in IntegrationUserAccount.objects.filter(user=user).values_list("login", "external_user_id"):
        logins.add(login.lower())
        ids.add(external_id)
    for login, external_id in ExternalUserMapping.objects.filter(user=user, workspace=workspace).values_list(
        "login", "external_user_id"
    ):
        logins.add(login.lower())
        ids.add(external_id)
    return {"logins": logins, "ids": ids}


def _is_author(entity: ExternalEntity, logins: Set[str], ids: Set[int]) -> bool:
    author = (entity.data or {}).get("author") or {}
    return (entity.author_login or "").lower() in logins or (author.get("id") is not None and author["id"] in ids)


def _merged_at(entity: ExternalEntity):
    value = (entity.data or {}).get("merged_at")
    parsed = parse_datetime(value) if isinstance(value, str) else None
    return parsed or entity.external_updated_at or entity.updated_at


class WorkspaceReviewsEndpoint(SessionAPIView):
    """F6.2: PRs waiting for my review, my open PRs, and my recently merged PRs."""

    def get(self, request, slug):
        workspace, role = workspace_role(request.user, slug)
        if workspace is None:
            return forbidden()
        if not is_github_integration_enabled():
            return Response({"enabled": False})
        identities = github_identities(request.user, workspace)
        logins, ids = identities["logins"], identities["ids"]
        response = {
            "enabled": True,
            "logins": sorted(logins),
            "awaiting_review": [],
            "my_open": [],
            "recently_merged": [],
        }
        if not logins and not ids:
            return Response(response)

        prs = ExternalEntity.objects.filter(
            workspace=workspace, kind=EntityKind.PULL_REQUEST, repository__isnull=False
        ).select_related("repository")
        since = timezone.now() - timedelta(days=RECENTLY_MERGED_DAYS)

        awaiting, mine, merged = [], [], []
        for entity in prs.filter(state__in=["open", "draft"]).order_by("-external_updated_at"):
            requested = {login.lower() for login in (entity.data or {}).get("requested_reviewers") or []}
            if _is_author(entity, logins, ids):
                mine.append(entity)
            elif entity.state == "open" and requested & logins:
                awaiting.append(entity)
        author_filter = Q(data__author__id__in=list(ids))
        for login in logins:
            author_filter |= Q(author_login__iexact=login)
        for entity in (
            prs.filter(state="merged")
            .filter(author_filter)
            .filter(Q(external_updated_at__gte=since) | Q(external_updated_at__isnull=True))
            .order_by("-external_updated_at")[: MAX_ITEMS * 2]
        ):
            if _merged_at(entity) >= since:
                merged.append(entity)

        awaiting, mine, merged = awaiting[:MAX_ITEMS], mine[:MAX_ITEMS], merged[:MAX_ITEMS]
        work_items = linked_work_items(
            [entity.id for entity in awaiting + mine + merged],
            project_ids=visible_project_ids(request.user, workspace, role),
        )
        for key, entities in (("awaiting_review", awaiting), ("my_open", mine), ("recently_merged", merged)):
            response[key] = [serialize_pull_request(e, work_items.get(str(e.id))) for e in entities]
        return Response(response)


class ProjectPullRequestsEndpoint(SessionAPIView):
    """F6.3: every PR of the repositories this project uses, with filters.

    Repositories count when they are mapped to the project (issue sync or automation) or when one of
    their PRs is linked to a work item of the project.
    Query: state=open,draft,merged,closed · author=<login> · failing=1 · linked=linked|unlinked ·
    repository=<id> · q=<text> · limit/offset.
    """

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
            return Response({"enabled": False})

        mapped = IntegrationRepoProjectMapping.objects.filter(project_id=project_id, workspace=workspace).values(
            "repository_id"
        )
        linked_entities = WorkItemExternalLink.objects.filter(
            project_id=project_id,
            is_skipped=False,
            issue__deleted_at__isnull=True,
            entity__kind=EntityKind.PULL_REQUEST,
        ).values("entity_id")
        used = ExternalEntity.objects.filter(pk__in=linked_entities).values("repository_id")
        prs = ExternalEntity.objects.filter(
            Q(repository_id__in=mapped) | Q(repository_id__in=used),
            workspace=workspace,
            kind=EntityKind.PULL_REQUEST,
        ).select_related("repository")

        repositories = sorted(
            {(str(repo_id), name) for repo_id, name in prs.values_list("repository_id", "repository__full_name")},
            key=lambda item: item[1].lower(),
        )
        authors = sorted({login for login in prs.values_list("author_login", flat=True) if login}, key=str.lower)

        states = [value for value in (request.GET.get("state") or "").split(",") if value in PR_STATES]
        if states:
            prs = prs.filter(state__in=states)
        if request.GET.get("author"):
            prs = prs.filter(author_login__iexact=request.GET["author"])
        if request.GET.get("repository"):
            prs = prs.filter(repository_id=request.GET["repository"])
        if request.GET.get("failing") in ("1", "true"):
            prs = prs.filter(data__checks__state="failure")
        linked = request.GET.get("linked")
        if linked == "linked":
            prs = prs.filter(pk__in=linked_entities)
        elif linked == "unlinked":
            prs = prs.exclude(pk__in=linked_entities)
        query = (request.GET.get("q") or "").strip()
        if query:
            text = Q(title__icontains=query) | Q(author_login__icontains=query)
            if query.lstrip("#").isdigit():
                text |= Q(number=int(query.lstrip("#")))
            prs = prs.filter(text)

        try:
            limit = max(1, min(int(request.GET.get("limit") or PROJECT_PAGE_SIZE), PROJECT_MAX_PAGE_SIZE))
            offset = max(0, int(request.GET.get("offset") or 0))
        except ValueError:
            return Response({"error": "limit and offset must be numbers."}, status=status.HTTP_400_BAD_REQUEST)
        total = prs.count()
        page = list(prs.order_by("-external_updated_at", "-created_at")[offset : offset + limit])
        work_items = linked_work_items([entity.id for entity in page], project_ids={project_id})
        return Response(
            {
                "enabled": True,
                "total": total,
                "limit": limit,
                "offset": offset,
                "repositories": [{"id": repo_id, "full_name": name} for repo_id, name in repositories],
                "authors": authors,
                "results": [serialize_pull_request(e, work_items.get(str(e.id))) for e in page],
            }
        )
