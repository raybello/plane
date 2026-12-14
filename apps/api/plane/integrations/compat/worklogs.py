# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Work logs for the MCP `work_log` tool and `project worklog_summary`, stored in integration_work_logs.

Plane CE has no worklog model. Durations are minutes, as on Plane Cloud. Project members log time; only
the person who logged an entry, or a project admin, may change or delete it. Logging doesn't depend on the
project's `is_time_tracking_enabled` flag (CE has no time tracking UI to switch it on).
"""

from typing import Dict

from django.db.models import Sum
from rest_framework import status
from rest_framework.response import Response

from plane.api.views.base import BaseAPIView
from plane.app.permissions import ProjectEntityPermission
from plane.db.models import ProjectMember
from plane.integrations.compat.work_items import work_items
from plane.integrations.models import IntegrationWorkLog

MAX_MINUTES = 60 * 24 * 7  # one entry covers at most a week
ADMIN = 20


def _error(message: str, code=status.HTTP_400_BAD_REQUEST) -> Response:
    return Response({"error": message}, status=code)


def _iso(value):
    return value.isoformat() if value else None


def serialize(log: IntegrationWorkLog) -> Dict:
    return {
        "id": str(log.id),
        "created_at": _iso(log.created_at),
        "updated_at": _iso(log.updated_at),
        "description": log.description,
        "duration": log.duration,
        "created_by": str(log.created_by_id) if log.created_by_id else None,
        "updated_by": str(log.updated_by_id) if log.updated_by_id else None,
        "project_id": str(log.project_id),
        "workspace_id": str(log.workspace_id),
        "issue_id": str(log.issue_id),
        "logged_by": str(log.logged_by_id),
    }


def _duration(value, *, required: bool):
    if value in (None, ""):
        return (None, "duration is required (minutes).") if required else (None, None)
    try:
        minutes = int(value)
    except (TypeError, ValueError):
        return None, "duration must be a whole number of minutes."
    if minutes < 1 or minutes > MAX_MINUTES:
        return None, f"duration must be between 1 and {MAX_MINUTES} minutes."
    return minutes, None


def _description(value):
    if value is None:
        return None, None
    if not isinstance(value, str):
        return None, "description must be text."
    if len(value) > 5000:
        return None, "description is too long (5000 characters at most)."
    return value, None


def _work_item(slug, project_id, work_item_id):
    return work_items().filter(pk=work_item_id, project_id=project_id, workspace__slug=slug).first()


class WorkItemWorkLogsAPIEndpoint(BaseAPIView):
    """GET/POST /api/v1/workspaces/<slug>/projects/<project_id>/work-items/<work_item_id>/worklogs/"""

    permission_classes = [ProjectEntityPermission]

    def get(self, request, slug, project_id, work_item_id):
        if _work_item(slug, project_id, work_item_id) is None:
            return _error("Work item not found.", status.HTTP_404_NOT_FOUND)
        logs = IntegrationWorkLog.objects.filter(issue_id=work_item_id, project_id=project_id)
        return Response([serialize(log) for log in logs])

    def post(self, request, slug, project_id, work_item_id):
        issue = _work_item(slug, project_id, work_item_id)
        if issue is None:
            return _error("Work item not found.", status.HTTP_404_NOT_FOUND)
        minutes, error = _duration(request.data.get("duration"), required=True)
        if error:
            return _error(error)
        description, error = _description(request.data.get("description"))
        if error:
            return _error(error)
        log = IntegrationWorkLog.objects.create(
            workspace_id=issue.workspace_id,
            project_id=issue.project_id,
            issue=issue,
            duration=minutes,
            description=description or "",
            logged_by=request.user,
            created_by=request.user,
            updated_by=request.user,
        )
        return Response(serialize(log), status=status.HTTP_201_CREATED)


class WorkItemWorkLogDetailAPIEndpoint(BaseAPIView):
    """PATCH/DELETE …/work-items/<work_item_id>/worklogs/<work_log_id>/"""

    permission_classes = [ProjectEntityPermission]

    def _log(self, request, slug, project_id, work_item_id, work_log_id):
        log = IntegrationWorkLog.objects.filter(
            pk=work_log_id, issue_id=work_item_id, project_id=project_id, workspace__slug=slug
        ).first()
        if log is None:
            return None, _error("Work log not found.", status.HTTP_404_NOT_FOUND)
        is_admin = ProjectMember.objects.filter(
            project_id=project_id, member=request.user, role=ADMIN, is_active=True
        ).exists()
        if log.logged_by_id != request.user.id and not is_admin:
            return None, _error("Only the person who logged this time or a project admin can change it.", 403)
        return log, None

    def patch(self, request, slug, project_id, work_item_id, work_log_id):
        log, error = self._log(request, slug, project_id, work_item_id, work_log_id)
        if error:
            return error
        minutes, problem = _duration(request.data.get("duration"), required=False)
        if problem:
            return _error(problem)
        description, problem = _description(request.data.get("description"))
        if problem:
            return _error(problem)
        if minutes is not None:
            log.duration = minutes
        if description is not None:
            log.description = description
        log.updated_by = request.user
        log.save()
        return Response(serialize(log))

    def delete(self, request, slug, project_id, work_item_id, work_log_id):
        log, error = self._log(request, slug, project_id, work_item_id, work_log_id)
        if error:
            return error
        log.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class ProjectWorkLogSummaryAPIEndpoint(BaseAPIView):
    """GET /api/v1/workspaces/<slug>/projects/<project_id>/total-worklogs/: minutes per work item."""

    permission_classes = [ProjectEntityPermission]

    def get(self, request, slug, project_id):
        rows = (
            IntegrationWorkLog.objects.filter(project_id=project_id, workspace__slug=slug)
            .values("issue_id")
            .annotate(duration=Sum("duration"))
            .order_by("-duration")
        )
        return Response([{"issue_id": str(row["issue_id"]), "duration": row["duration"]} for row in rows])
