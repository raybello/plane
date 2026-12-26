# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Project milestones for the MCP `milestone` tool, stored in integration_milestones (CE has no milestone model).

- `…/projects/<project_id>/milestones/`: GET (paginated, by target date) and POST `{title, target_date?,
  external_source?, external_id?}`.
- `…/milestones/<milestone_id>/`: GET, PATCH (only the fields sent; `target_date: null` clears it) and DELETE (the
  work items stay, they just leave the milestone).
- `…/milestones/<milestone_id>/work-items/`: GET (paginated `{id, issue, milestone}` rows), POST `{"issues": [ids]}`
  adds work items (one already in another milestone moves here) and DELETE `{"issues": [ids]}` removes them.
  Every id must be a work item of the project, or the request answers 400 listing the unknown ones.

Project members and admins can write; guests can read.
"""

import datetime
import uuid
from typing import Dict, List, Optional, Tuple

from django.db import transaction
from rest_framework import status
from rest_framework.response import Response

from plane.api.views.base import BaseAPIView
from plane.app.permissions import ProjectEntityPermission
from plane.db.models import Project
from plane.integrations.compat.work_items import work_items
from plane.integrations.models import IntegrationMilestone, IntegrationMilestoneWorkItem

MAX_ITEMS = 1000


def _error(message: str, code=status.HTTP_400_BAD_REQUEST, **extra) -> Response:
    return Response({"error": message, **extra}, status=code)


def _iso(value):
    return value.isoformat() if value else None


def serialize(milestone: IntegrationMilestone) -> Dict:
    return {
        "id": str(milestone.id),
        "title": milestone.title,
        "target_date": _iso(milestone.target_date),
        "external_source": milestone.external_source,
        "external_id": milestone.external_id,
        "project": str(milestone.project_id),
        "workspace": str(milestone.workspace_id),
        "created_at": _iso(milestone.created_at),
        "updated_at": _iso(milestone.updated_at),
        "created_by": str(milestone.created_by_id) if milestone.created_by_id else None,
        "updated_by": str(milestone.updated_by_id) if milestone.updated_by_id else None,
    }


def serialize_item(row: IntegrationMilestoneWorkItem) -> Dict:
    return {
        "id": str(row.id),
        "issue": str(row.issue_id),
        "milestone": str(row.milestone_id),
        "created_at": _iso(row.created_at),
    }


def _fields(data, *, creating: bool) -> Tuple[Dict, Optional[str]]:
    out: Dict = {}
    if creating or "title" in data:
        title = data.get("title")
        if not isinstance(title, str) or not title.strip():
            return {}, "title is required."
        if len(title.strip()) > 255:
            return {}, "title is too long (255 characters at most)."
        out["title"] = title.strip()
    if "target_date" in data:
        value = data["target_date"]
        if value in (None, ""):
            out["target_date"] = None
        else:
            try:
                out["target_date"] = datetime.date.fromisoformat(str(value)[:10])
            except ValueError:
                return {}, "target_date must be a date (YYYY-MM-DD)."
    for key in ("external_source", "external_id"):
        if key in data:
            value = data[key]
            if value is not None and not isinstance(value, str):
                return {}, f"{key} must be text."
            out[key] = value[:255] if value else None
    return out, None


def _milestone(slug, project_id, milestone_id):
    return IntegrationMilestone.objects.filter(pk=milestone_id, project_id=project_id, workspace__slug=slug).first()


def _issue_ids(data, project_id) -> Tuple[List[uuid.UUID], Optional[Response]]:
    """The work item ids in `issues`, all checked to be work items of the project."""
    raw = data.get("issues") if isinstance(data, dict) else None
    if not isinstance(raw, list) or not raw:
        return [], _error('Pass "issues": a non-empty list of work item ids.')
    if len(raw) > MAX_ITEMS:
        return [], _error(f"Pass at most {MAX_ITEMS} work items at a time.")
    ids, unknown = [], []
    for value in raw:
        try:
            ids.append(uuid.UUID(str(value)))
        except (TypeError, ValueError, AttributeError):
            unknown.append(str(value))
    ids = list(dict.fromkeys(ids))
    found = set(work_items().filter(project_id=project_id, pk__in=ids).values_list("id", flat=True))
    unknown += [str(i) for i in ids if i not in found]
    if unknown:
        return [], _error("These aren't work items of this project: " + ", ".join(unknown), unknown_issue_ids=unknown)
    return ids, None


class MilestonesAPIEndpoint(BaseAPIView):
    """GET/POST /api/v1/workspaces/<slug>/projects/<project_id>/milestones/"""

    permission_classes = [ProjectEntityPermission]

    def get(self, request, slug, project_id):
        queryset = IntegrationMilestone.objects.filter(project_id=project_id, workspace__slug=slug).order_by(
            "target_date", "created_at", "id"
        )
        return self.paginate(
            request=request,
            queryset=queryset,
            on_results=lambda rows: [serialize(row) for row in rows],
            default_per_page=100,
        )

    def post(self, request, slug, project_id):
        project = Project.objects.filter(pk=project_id, workspace__slug=slug).first()
        if project is None:
            return _error("Project not found.", status.HTTP_404_NOT_FOUND)
        fields, problem = _fields(request.data, creating=True)
        if problem:
            return _error(problem)
        milestone = IntegrationMilestone.objects.create(
            workspace_id=project.workspace_id,
            project=project,
            created_by=request.user,
            updated_by=request.user,
            **fields,
        )
        return Response(serialize(milestone), status=status.HTTP_201_CREATED)


class MilestoneDetailAPIEndpoint(BaseAPIView):
    """GET/PATCH/DELETE …/projects/<project_id>/milestones/<milestone_id>/"""

    permission_classes = [ProjectEntityPermission]

    def get(self, request, slug, project_id, milestone_id):
        milestone = _milestone(slug, project_id, milestone_id)
        if milestone is None:
            return _error("Milestone not found.", status.HTTP_404_NOT_FOUND)
        return Response(serialize(milestone))

    def patch(self, request, slug, project_id, milestone_id):
        milestone = _milestone(slug, project_id, milestone_id)
        if milestone is None:
            return _error("Milestone not found.", status.HTTP_404_NOT_FOUND)
        fields, problem = _fields(request.data, creating=False)
        if problem:
            return _error(problem)
        for key, value in fields.items():
            setattr(milestone, key, value)
        milestone.updated_by = request.user
        milestone.save()
        return Response(serialize(milestone))

    def delete(self, request, slug, project_id, milestone_id):
        milestone = _milestone(slug, project_id, milestone_id)
        if milestone is None:
            return _error("Milestone not found.", status.HTTP_404_NOT_FOUND)
        milestone.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class MilestoneWorkItemsAPIEndpoint(BaseAPIView):
    """GET/POST/DELETE …/projects/<project_id>/milestones/<milestone_id>/work-items/"""

    permission_classes = [ProjectEntityPermission]

    def get(self, request, slug, project_id, milestone_id):
        milestone = _milestone(slug, project_id, milestone_id)
        if milestone is None:
            return _error("Milestone not found.", status.HTTP_404_NOT_FOUND)
        queryset = IntegrationMilestoneWorkItem.objects.filter(
            milestone=milestone, issue__in=work_items().filter(project_id=project_id)
        ).order_by("created_at", "id")
        return self.paginate(
            request=request,
            queryset=queryset,
            on_results=lambda rows: [serialize_item(row) for row in rows],
            default_per_page=100,
        )

    def post(self, request, slug, project_id, milestone_id):
        milestone = _milestone(slug, project_id, milestone_id)
        if milestone is None:
            return _error("Milestone not found.", status.HTTP_404_NOT_FOUND)
        ids, error = _issue_ids(request.data, project_id)
        if error:
            return error
        rows = []
        with transaction.atomic():
            for issue_id in ids:
                row, _ = IntegrationMilestoneWorkItem.objects.update_or_create(
                    issue_id=issue_id,
                    defaults={"milestone": milestone, "project_id": milestone.project_id},
                    create_defaults={
                        "milestone": milestone,
                        "project_id": milestone.project_id,
                        "created_by": request.user,
                    },
                )
                rows.append(row)
        return Response([serialize_item(row) for row in rows], status=status.HTTP_200_OK)

    def delete(self, request, slug, project_id, milestone_id):
        milestone = _milestone(slug, project_id, milestone_id)
        if milestone is None:
            return _error("Milestone not found.", status.HTTP_404_NOT_FOUND)
        ids, error = _issue_ids(request.data, project_id)
        if error:
            return error
        IntegrationMilestoneWorkItem.objects.filter(milestone=milestone, issue_id__in=ids).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
