# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Project estimates for the MCP `project_estimate` tool, on CE's Estimate / EstimatePoint.

The SDK treats a project as having at most one estimate, addressed as `…/projects/<project_id>/estimates/`.
On CE that's the project's active estimate (`project.estimate`), or, when none is linked yet, its most
recently created one. Linking (`project.estimate`) and setting a work item's `estimate_point` already work
through CE's project and work item routes.

- `…/estimates/`: GET, POST (`{name, type?: points|categories, description?, last_used?}`; a second estimate
  answers 400 with the existing one's id), PATCH (name, description) and DELETE (unlinks the project; work
  items lose their estimate points through the foreign key).
- `…/estimates/<estimate_id>/estimate-points/`: GET (by key) and POST (a JSON array of `{value, key?,
  description?}`; values at most 20 characters, numeric for a points estimate).
- `…/estimate-points/<estimate_point_id>/`: PATCH and DELETE (work items using the point lose it, with an
  activity entry, and later keys shift down, as in CE's own view).

Project members and admins can write; guests can read. Time estimates are a Plane Cloud feature.
"""

import json
from typing import Dict, List, Optional, Tuple

from django.db import transaction
from django.db.models import Max
from django.utils import timezone
from rest_framework import status
from rest_framework.response import Response

from plane.api.views.base import BaseAPIView
from plane.app.permissions import ProjectEntityPermission
from plane.bgtasks.issue_activities_task import issue_activity
from plane.db.models import Estimate, EstimatePoint, Issue, Project
from plane.utils.cache import invalidate_cache_directly
from plane.utils.estimate import NON_NUMERIC_ESTIMATE_ERROR, is_numeric_estimate

TYPES = ("points", "categories")
MAX_VALUE = 20


def _error(message: str, code=status.HTTP_400_BAD_REQUEST) -> Response:
    return Response({"error": message}, status=code)


def _iso(value):
    return value.isoformat() if value else None


def serialize_estimate(estimate: Estimate) -> Dict:
    return {
        "id": str(estimate.id),
        "name": estimate.name,
        "description": estimate.description,
        "type": estimate.type,
        "last_used": estimate.last_used,
        "external_id": None,
        "external_source": None,
        "created_at": _iso(estimate.created_at),
        "updated_at": _iso(estimate.updated_at),
        "project": str(estimate.project_id),
        "workspace": str(estimate.workspace_id),
    }


def serialize_point(point: EstimatePoint) -> Dict:
    return {
        "id": str(point.id),
        "estimate": str(point.estimate_id),
        "key": point.key,
        "value": point.value,
        "description": point.description,
        "external_id": None,
        "external_source": None,
        "created_at": _iso(point.created_at),
        "updated_at": _iso(point.updated_at),
    }


def _invalidate(request) -> None:
    # CE's web app caches the workspace estimates list (see plane/app/views/estimate/base.py).
    invalidate_cache_directly(path="/api/workspaces/:slug/estimates/", url_params=True, user=False, request=request)


def project_estimate(slug, project_id) -> Optional[Estimate]:
    project = Project.objects.filter(pk=project_id, workspace__slug=slug).first()
    if project is None:
        return None
    if project.estimate_id:
        linked = Estimate.objects.filter(pk=project.estimate_id, project_id=project_id).first()
        if linked is not None:
            return linked
    return Estimate.objects.filter(project_id=project_id).order_by("-last_used", "-created_at").first()


def _value(value, estimate_type) -> Tuple[Optional[str], Optional[str]]:
    if value is None or str(value).strip() == "":
        return None, "value is required."
    value = str(value).strip()
    if len(value) > MAX_VALUE:
        return None, f"value must be at most {MAX_VALUE} characters."
    if estimate_type == "points" and not is_numeric_estimate(value):
        return None, NON_NUMERIC_ESTIMATE_ERROR
    return value, None


def _key(value) -> Tuple[Optional[int], Optional[str]]:
    try:
        key = int(value)
    except (TypeError, ValueError):
        return None, "key must be a whole number."
    if key < 0:
        return None, "key can't be negative."
    return key, None


class ProjectEstimateAPIEndpoint(BaseAPIView):
    """GET/POST/PATCH/DELETE /api/v1/workspaces/<slug>/projects/<project_id>/estimates/"""

    permission_classes = [ProjectEntityPermission]

    def get(self, request, slug, project_id):
        estimate = project_estimate(slug, project_id)
        if estimate is None:
            return _error("This project has no estimate yet. Create one, then add its points.", 404)
        return Response(serialize_estimate(estimate))

    def post(self, request, slug, project_id):
        existing = project_estimate(slug, project_id)
        if existing is not None:
            return _error(
                f"This project already has an estimate ({existing.name}, id {existing.id}). Update it, or delete it "
                "first; a project has one estimate."
            )
        name = request.data.get("name")
        if not isinstance(name, str) or not name.strip():
            return _error("name is required.")
        estimate_type = request.data.get("type") or "points"
        if estimate_type == "time":
            return _error("Time estimates are a Plane Cloud feature. Use points or categories.")
        if estimate_type not in TYPES:
            return _error("type must be points or categories.")
        project = Project.objects.get(pk=project_id)
        estimate = Estimate.objects.create(
            name=name.strip()[:255],
            description=str(request.data.get("description") or ""),
            type=estimate_type,
            last_used=bool(request.data.get("last_used", True)),
            project=project,
            workspace_id=project.workspace_id,
        )
        _invalidate(request)
        return Response(serialize_estimate(estimate), status=status.HTTP_201_CREATED)

    def patch(self, request, slug, project_id):
        estimate = project_estimate(slug, project_id)
        if estimate is None:
            return _error("This project has no estimate yet.", 404)
        fields = []
        if "name" in request.data and request.data["name"] is not None:
            if not isinstance(request.data["name"], str) or not request.data["name"].strip():
                return _error("name can't be empty.")
            estimate.name = request.data["name"].strip()[:255]
            fields.append("name")
        if "description" in request.data and request.data["description"] is not None:
            estimate.description = str(request.data["description"])
            fields.append("description")
        if not fields:
            return _error("Pass name or description.")
        estimate.save(update_fields=fields + ["updated_at"])
        _invalidate(request)
        return Response(serialize_estimate(estimate))

    def delete(self, request, slug, project_id):
        estimate = project_estimate(slug, project_id)
        if estimate is None:
            return _error("This project has no estimate.", 404)
        with transaction.atomic():
            Project.objects.filter(pk=project_id, estimate_id=estimate.id).update(estimate=None)
            estimate.delete()
        _invalidate(request)
        return Response(status=status.HTTP_204_NO_CONTENT)


def _estimate(slug, project_id, estimate_id) -> Optional[Estimate]:
    return Estimate.objects.filter(pk=estimate_id, project_id=project_id, workspace__slug=slug).first()


class EstimatePointsAPIEndpoint(BaseAPIView):
    """GET/POST …/projects/<project_id>/estimates/<estimate_id>/estimate-points/"""

    permission_classes = [ProjectEntityPermission]

    def get(self, request, slug, project_id, estimate_id):
        if _estimate(slug, project_id, estimate_id) is None:
            return _error("Estimate not found.", status.HTTP_404_NOT_FOUND)
        points = EstimatePoint.objects.filter(estimate_id=estimate_id).order_by("key", "created_at")
        return Response([serialize_point(point) for point in points])

    def post(self, request, slug, project_id, estimate_id):
        estimate = _estimate(slug, project_id, estimate_id)
        if estimate is None:
            return _error("Estimate not found.", status.HTTP_404_NOT_FOUND)
        items = request.data if isinstance(request.data, list) else [request.data]
        if not items or not all(isinstance(item, dict) for item in items):
            return _error('Send a JSON array of points: [{"value": "1", "key": 0}].')
        next_key = (EstimatePoint.objects.filter(estimate_id=estimate_id).aggregate(top=Max("key"))["top"] or 0) + 1
        if not EstimatePoint.objects.filter(estimate_id=estimate_id).exists():
            next_key = 0
        points: List[EstimatePoint] = []
        for item in items:
            value, problem = _value(item.get("value"), estimate.type)
            if problem:
                return _error(problem)
            if item.get("key") is None:
                key, next_key = next_key, next_key + 1
            else:
                key, problem = _key(item.get("key"))
                if problem:
                    return _error(problem)
            points.append(
                EstimatePoint(
                    estimate=estimate,
                    key=key,
                    value=value,
                    description=str(item.get("description") or ""),
                    project_id=project_id,
                    workspace_id=estimate.workspace_id,
                    created_by=request.user,
                    updated_by=request.user,
                )
            )
        created = EstimatePoint.objects.bulk_create(points)
        _invalidate(request)
        return Response([serialize_point(point) for point in created], status=status.HTTP_201_CREATED)


class EstimatePointDetailAPIEndpoint(BaseAPIView):
    """PATCH/DELETE …/estimates/<estimate_id>/estimate-points/<estimate_point_id>/"""

    permission_classes = [ProjectEntityPermission]

    def _point(self, slug, project_id, estimate_id, point_id):
        estimate = _estimate(slug, project_id, estimate_id)
        if estimate is None:
            return None, None
        return estimate, EstimatePoint.objects.filter(pk=point_id, estimate_id=estimate_id).first()

    def patch(self, request, slug, project_id, estimate_id, estimate_point_id):
        estimate, point = self._point(slug, project_id, estimate_id, estimate_point_id)
        if point is None:
            return _error("Estimate point not found.", status.HTTP_404_NOT_FOUND)
        fields = []
        if request.data.get("value") is not None:
            value, problem = _value(request.data["value"], estimate.type)
            if problem:
                return _error(problem)
            point.value = value
            fields.append("value")
        if request.data.get("key") is not None:
            key, problem = _key(request.data["key"])
            if problem:
                return _error(problem)
            point.key = key
            fields.append("key")
        if request.data.get("description") is not None:
            point.description = str(request.data["description"])
            fields.append("description")
        if not fields:
            return _error("Pass value, key or description.")
        point.updated_by = request.user
        point.save(update_fields=fields + ["updated_by", "updated_at"])
        _invalidate(request)
        return Response(serialize_point(point))

    def delete(self, request, slug, project_id, estimate_id, estimate_point_id):
        _, point = self._point(slug, project_id, estimate_id, estimate_point_id)
        if point is None:
            return _error("Estimate point not found.", status.HTTP_404_NOT_FOUND)
        issues = Issue.issue_objects.filter(project_id=project_id, workspace__slug=slug, estimate_point_id=point.id)
        for issue in issues:
            issue_activity.delay(
                type="issue.activity.updated",
                requested_data=json.dumps({"estimate_point": None}),
                actor_id=str(request.user.id),
                issue_id=str(issue.id),
                project_id=str(project_id),
                current_instance=json.dumps({"estimate_point": str(point.id)}),
                epoch=int(timezone.now().timestamp()),
            )
        with transaction.atomic():
            Issue.all_objects.filter(estimate_point_id=point.id).update(estimate_point=None)
            later = list(EstimatePoint.objects.filter(estimate_id=estimate_id, key__gt=point.key))
            for other in later:
                other.key -= 1
            EstimatePoint.objects.bulk_update(later, ["key"], batch_size=10)
            point.delete()
        _invalidate(request)
        return Response(status=status.HTTP_204_NO_CONTENT)
