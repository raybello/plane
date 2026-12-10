# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Historical import of a mapping's existing GitHub issues: start, list with progress, cancel, resume."""

from datetime import datetime, timezone as dt_timezone

from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime
from rest_framework import status
from rest_framework.response import Response

from plane.integrations.api.views import ADMIN, SessionAPIView, forbidden, workspace_role
from plane.integrations.github.historical_import import ACTIVE, cancel_import, resume_import, start_import
from plane.integrations.github.issue_sync import INBOUND
from plane.integrations.models import IntegrationImportJob, IntegrationRepoProjectMapping

STATES = ("open", "closed", "all")
MAX_LABELS = 20
LIST_LIMIT = 10


def serialize_job(job: IntegrationImportJob):
    user = job.started_by
    return {
        "id": str(job.id),
        "mapping_id": str(job.mapping_id),
        "filters": job.filters or {},
        "status": job.status,
        "page": job.page,
        "imported": job.imported_count,
        "skipped": job.skipped_count,
        "failed": job.failed_count,
        "last_error": job.last_error,
        "waiting_until": job.next_run_at,
        "started_by": {"id": str(user.id), "display_name": user.display_name} if user else None,
        "created_at": job.created_at,
        "started_at": job.started_at,
        "finished_at": job.finished_at,
    }


def clean_filters(data):
    """Validate the filters of a new import. Returns (filters, error)."""
    state = data.get("state") or "open"
    if state not in STATES:
        return None, "State must be open, closed or all."
    labels = data.get("labels") or []
    if isinstance(labels, str):
        labels = labels.split(",")
    if not isinstance(labels, list) or not all(isinstance(label, str) for label in labels):
        return None, "Labels must be a list of label names."
    labels = list(dict.fromkeys(label.strip() for label in labels if label.strip()))
    if len(labels) > MAX_LABELS:
        return None, f"Choose at most {MAX_LABELS} labels."
    filters = {"state": state, "labels": labels}
    since = data.get("since")
    if since:
        try:
            moment = parse_datetime(str(since))
            if moment is None:
                day = parse_date(str(since))
                moment = datetime(day.year, day.month, day.day) if day else None
        except ValueError:
            moment = None
        if moment is None:
            return None, "Since must be a date (YYYY-MM-DD)."
        if timezone.is_naive(moment):
            moment = moment.replace(tzinfo=dt_timezone.utc)
        filters["since"] = moment.astimezone(dt_timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return filters, None


def _admin_mapping(request, slug, pk):
    workspace, role = workspace_role(request.user, slug)
    if role != ADMIN:
        return None
    return (
        IntegrationRepoProjectMapping.objects.filter(workspace=workspace, pk=pk)
        .select_related("repository", "project")
        .first()
    )


class IssueImportJobsEndpoint(SessionAPIView):
    def get(self, request, slug, pk):
        mapping = _admin_mapping(request, slug, pk)
        if mapping is None:
            return forbidden()
        jobs = IntegrationImportJob.objects.filter(mapping=mapping).select_related("started_by")[:LIST_LIMIT]
        return Response({"jobs": [serialize_job(job) for job in jobs]})

    def post(self, request, slug, pk):
        mapping = _admin_mapping(request, slug, pk)
        if mapping is None:
            return forbidden()
        if mapping.issue_sync_direction not in INBOUND or mapping.repository.removed_at:
            return Response(
                {"error": "Only a sync that brings GitHub issues into Plane can import them."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if IntegrationImportJob.objects.filter(mapping=mapping, status__in=ACTIVE).exists():
            return Response({"error": "An import is already running for this sync."}, status=status.HTTP_409_CONFLICT)
        filters, error = clean_filters(request.data)
        if error:
            return Response({"error": error}, status=status.HTTP_400_BAD_REQUEST)
        job = start_import(mapping, filters, request.user)
        return Response(serialize_job(job), status=status.HTTP_201_CREATED)


class IssueImportJobActionEndpoint(SessionAPIView):
    """POST .../imports/<job>/cancel/ or .../imports/<job>/resume/."""

    def post(self, request, slug, pk, job_id, action):
        mapping = _admin_mapping(request, slug, pk)
        if mapping is None:
            return forbidden()
        job = IntegrationImportJob.objects.filter(mapping=mapping, pk=job_id).first()
        if job is None:
            return Response({"error": "Import not found."}, status=status.HTTP_404_NOT_FOUND)
        if action == "cancel":
            if not cancel_import(job):
                return Response({"error": "This import has already finished."}, status=status.HTTP_400_BAD_REQUEST)
        elif action == "resume":
            if not resume_import(job):
                return Response({"error": "Only a failed or stalled import can resume."}, status=400)
        else:
            return Response({"error": "Unknown action."}, status=status.HTTP_404_NOT_FOUND)
        job.refresh_from_db()
        return Response(serialize_job(job))
