# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Public REST API (/api/v1/) for AI coding agents (AGENT_PLAN B1–B3), with X-API-Key auth.

GET  workspaces/<slug>/work-items/<KEY-123>/context/              B1 get_work_context
POST workspaces/<slug>/development/preview-links/                 B2 preview_links (dry run)
POST workspaces/<slug>/work-items/<KEY-123>/development/start/    B3 start_work
"""

from django.urls import path
from rest_framework import status
from rest_framework.response import Response

from plane.api.views.base import BaseAPIView
from plane.integrations.agents.access import AccessDenied, work_item_for, workspace_for
from plane.integrations.agents.context import SECTIONS, build_work_context
from plane.integrations.agents.preview import preview_links
from plane.integrations.agents.resolve import WorkItemNotFound
from plane.integrations.agents.start import StartWorkError, start_work
from plane.integrations.agents.tokens import request_scope

MAX_TEXT = 100_000


def _bool(value, default: bool) -> bool:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _error(message: str, code: int, **extra) -> Response:
    return Response({"error": message, **extra}, status=code)


class _AgentAPIView(BaseAPIView):
    def _work_item(self, request, slug, work_item, *, write=False):
        try:
            return work_item_for(request.user, slug, work_item, write=write, request=request), None
        except WorkItemNotFound as exc:
            return None, Response(exc.as_dict(), status=status.HTTP_404_NOT_FOUND)
        except AccessDenied as exc:
            return None, _error(exc.message, exc.status)


class WorkItemContextAPIEndpoint(_AgentAPIView):
    """GET …/work-items/<KEY-123>/context/?sections=description,development&max_chars=20000&review_comments=true"""

    def get(self, request, slug, work_item):
        issue, error = self._work_item(request, slug, work_item)
        if error is not None:
            return error
        sections = None
        raw_sections = request.query_params.get("sections")
        if raw_sections:
            sections = {part.strip() for part in raw_sections.split(",") if part.strip()}
            unknown = sorted(sections - set(SECTIONS))
            if unknown:
                return _error(
                    f"Unknown section(s): {', '.join(unknown)}. Choose from: {', '.join(SECTIONS)}.",
                    status.HTTP_400_BAD_REQUEST,
                )
        try:
            max_chars = int(request.query_params.get("max_chars") or 20000)
        except ValueError:
            return _error("max_chars must be a whole number, for example 20000.", status.HTTP_400_BAD_REQUEST)
        bundle = build_work_context(
            issue,
            max_chars=max_chars,
            sections=sections,
            user=request.user,
            review_threads=_bool(request.query_params.get("review_comments"), True),
        )
        return Response(bundle)


class PreviewLinksAPIEndpoint(_AgentAPIView):
    """POST …/development/preview-links/

    {branch?, title?, body?, commits?, repository?, number?, base_branch?, draft?, author?}
    """

    def post(self, request, slug):
        try:
            workspace, _role = workspace_for(request.user, slug)
        except AccessDenied as exc:
            return _error(exc.message, exc.status)
        data = request.data if isinstance(request.data, dict) else {}
        scope = request_scope(request)
        commits = data.get("commits") or []
        if isinstance(commits, str):
            commits = [commits]
        if not isinstance(commits, list):
            return _error("'commits' must be a list of commit messages.", status.HTTP_400_BAD_REQUEST)
        fields = {key: str(data.get(key) or "")[:MAX_TEXT] for key in ("branch", "title", "body")}
        if not any(fields.values()) and not commits:
            return _error(
                "Pass at least one of 'branch', 'title', 'body' or 'commits' to preview.", status.HTTP_400_BAD_REQUEST
            )
        number = data.get("number")
        if number not in (None, ""):
            try:
                number = int(number)
            except (TypeError, ValueError):
                return _error("'number' must be a pull request number.", status.HTTP_400_BAD_REQUEST)
        else:
            number = None
        result = preview_links(
            workspace,
            request.user,
            commits=[str(message or "")[:MAX_TEXT] for message in commits],
            repository=str(data.get("repository") or ""),
            number=number,
            base_branch=str(data.get("base_branch") or ""),
            draft=_bool(data.get("draft"), False),
            project_ids=set(scope.project_ids or []) if scope is not None else None,
            author=str(data.get("author") or "")[:100],
            **fields,
        )
        return Response(result)


class WorkItemStartAPIEndpoint(_AgentAPIView):
    """POST …/work-items/<KEY-123>/development/start/

    {repository?, base_branch?, branch?, create_branch?, draft_pr?, start?, assign?}
    """

    def post(self, request, slug, work_item):
        issue, error = self._work_item(request, slug, work_item, write=True)
        if error is not None:
            return error
        data = request.data if isinstance(request.data, dict) else {}
        create = data.get("create_branch")
        try:
            result = start_work(
                issue,
                request.user,
                repository=str(data.get("repository") or "").strip() or None,
                base_branch=str(data.get("base_branch") or "").strip() or None,
                branch=str(data.get("branch") or "").strip() or None,
                create_branch_on_github=None if create in (None, "") else _bool(create, False),
                draft_pr=_bool(data.get("draft_pr"), False),
                start=_bool(data.get("start"), True),
                assign=_bool(data.get("assign"), True),
            )
        except StartWorkError as exc:
            return _error(exc.message, exc.status)
        return Response(result)


urlpatterns = [
    path(
        "workspaces/<str:slug>/work-items/<str:work_item>/context/",
        WorkItemContextAPIEndpoint.as_view(http_method_names=["get"]),
        name="public-work-item-context",
    ),
    path(
        "workspaces/<str:slug>/development/preview-links/",
        PreviewLinksAPIEndpoint.as_view(http_method_names=["post"]),
        name="public-development-preview-links",
    ),
    path(
        "workspaces/<str:slug>/work-items/<str:work_item>/development/start/",
        WorkItemStartAPIEndpoint.as_view(http_method_names=["post"]),
        name="public-work-item-development-start",
    ),
]
