# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Historical import: backfill a mapped repository's existing GitHub issues into its project.

A job walks the repository's issues API one page at a time (oldest first, so pages stay stable
while new issues are opened). Each run claims the job with a short lease, imports the page through
the normal inbound sync (create_from_github), saves its cursor after every item and enqueues the
next page. Rate limits re-enqueue the job for when GitHub allows calls again instead of failing it.

What gets imported is what the filters select (state, any of some labels, updated since a date),
regardless of the mapping's label trigger. Pull requests and issues that already have a synced
work item are skipped, which also makes a reprocessed page harmless. Existing comments come
along when the mapping syncs comments. No linkback comment is posted on imported issues, so a
backfill doesn't notify everyone watching old issues.
"""

import logging
from datetime import timedelta
from typing import Any, Dict, Optional

from celery import shared_task
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from plane.integrations.constants import ImportStatus, LinkType
from plane.integrations.github.client import GitHubClient
from plane.integrations.github.comment_sync import is_plane_comment, upsert_plane_comment
from plane.integrations.github.errors import GitHubRateLimited, GitHubRetryableError
from plane.integrations.github.issue_sync import INBOUND, create_from_github, field_map, upsert_issue_entity
from plane.integrations.models import IntegrationImportJob, SyncRecord, WorkItemExternalLink

logger = logging.getLogger("plane.integrations")

PER_PAGE = 50
MAX_ATTEMPTS = 5  # consecutive transient failures (rate limits excluded) before the job fails
LEASE = timedelta(minutes=10)
STALLED_AFTER = timedelta(minutes=15)
ACTIVE = (ImportStatus.QUEUED, ImportStatus.RUNNING)


# --- scheduling ------------------------------------------------------------------------------


def enqueue(job_id, countdown: int = 0) -> None:
    transaction.on_commit(lambda: run_import_job.apply_async(args=[str(job_id)], countdown=countdown))


def start_import(mapping, filters: Dict[str, Any], user=None) -> IntegrationImportJob:
    job = IntegrationImportJob.objects.create(
        workspace_id=mapping.workspace_id, mapping=mapping, filters=filters, started_by=user
    )
    enqueue(job.id)
    return job


def cancel_import(job: IntegrationImportJob) -> bool:
    now = timezone.now()
    cancelled = IntegrationImportJob.objects.filter(pk=job.pk, status__in=ACTIVE).update(
        status=ImportStatus.CANCELLED, finished_at=now, next_run_at=None, updated_at=now
    )
    return bool(cancelled)


def resume_import(job: IntegrationImportJob) -> bool:
    """Continue a failed job from its cursor, or restart a stalled one whose worker went away."""
    now = timezone.now()
    stalled = Q(status__in=ACTIVE, next_run_at__isnull=True) & (
        Q(locked_until__lt=now) | Q(locked_until__isnull=True, updated_at__lt=now - STALLED_AFTER)
    )
    resumed = (
        IntegrationImportJob.objects.filter(pk=job.pk)
        .filter(Q(status=ImportStatus.FAILED) | stalled)
        .update(
            status=ImportStatus.QUEUED,
            attempts=0,
            last_error="",
            finished_at=None,
            locked_until=None,
            updated_at=now,
        )
    )
    if resumed:
        enqueue(job.pk)
    return bool(resumed)


# --- running ----------------------------------------------------------------------------------


def _claim(job_id) -> Optional[IntegrationImportJob]:
    now = timezone.now()
    claimed = (
        IntegrationImportJob.objects.filter(pk=job_id, status__in=ACTIVE)
        .filter(Q(locked_until__isnull=True) | Q(locked_until__lt=now))
        .update(status=ImportStatus.RUNNING, locked_until=now + LEASE, next_run_at=None, updated_at=now)
    )
    if not claimed:
        return None
    job = IntegrationImportJob.objects.select_related(
        "mapping__repository__installation__bot_user", "mapping__project"
    ).get(pk=job_id)
    if job.started_at is None:
        job.started_at = now
        IntegrationImportJob.objects.filter(pk=job.pk).update(started_at=now)
    return job


def _save_progress(job: IntegrationImportJob) -> bool:
    """Store the cursor and counts. False when the job stopped running (cancelled) meanwhile."""
    now = timezone.now()
    return bool(
        IntegrationImportJob.objects.filter(pk=job.pk, status=ImportStatus.RUNNING).update(
            page=job.page,
            index=job.index,
            current_entity=job.current_entity_id,
            imported_count=job.imported_count,
            skipped_count=job.skipped_count,
            failed_count=job.failed_count,
            attempts=job.attempts,
            last_error=job.last_error,
            locked_until=now + LEASE,
            updated_at=now,
        )
    )


def _release(job: IntegrationImportJob, **fields) -> None:
    IntegrationImportJob.objects.filter(pk=job.pk).update(locked_until=None, updated_at=timezone.now(), **fields)


def _finish(job: IntegrationImportJob, status: str, error: Optional[str] = None) -> None:
    fields = {"status": status, "finished_at": timezone.now(), "current_entity": None, "next_run_at": None}
    if error is not None:
        fields["last_error"] = error[:2000]
    IntegrationImportJob.objects.filter(pk=job.pk, status=ImportStatus.RUNNING).update(
        locked_until=None, updated_at=timezone.now(), **fields
    )


def import_comments(issue, entity, mapping, client) -> int:
    """Copy an issue's existing GitHub comments into Plane. Comments already copied are skipped."""
    repository = mapping.repository
    installation = repository.installation
    imported = 0
    for comment in client.paginate(f"/repos/{repository.full_name}/issues/{entity.number}/comments"):
        if not comment.get("id") or is_plane_comment(comment.get("body") or ""):
            continue
        if SyncRecord.objects.filter(entity=entity, external_comment_id=str(comment["id"])).exists():
            continue
        upsert_plane_comment(issue, entity, repository, installation, comment, client)
        imported += 1
    return imported


def _selected(job: IntegrationImportJob, gh_issue: Dict[str, Any]) -> bool:
    if gh_issue.get("pull_request"):
        return False  # the issues API lists pull requests too
    wanted = {name.lower() for name in job.filters.get("labels") or []}
    if not wanted:
        return True
    names = {label.get("name", "").lower() for label in gh_issue.get("labels") or [] if isinstance(label, dict)}
    return bool(names & wanted)


def _import_one(job: IntegrationImportJob, mapping, gh_issue: Dict[str, Any], client) -> Optional[str]:
    """Import one listed issue. Returns imported / skipped / failed, or None when it isn't selected."""
    if not _selected(job, gh_issue):
        return None
    entity = upsert_issue_entity(mapping.repository, gh_issue)
    link = WorkItemExternalLink.objects.filter(entity=entity, link_type=LinkType.SYNCED).select_related("issue").first()
    resuming = link is not None and job.current_entity_id == entity.id
    if link is not None and not resuming:
        return "skipped"
    try:
        if resuming:
            issue = link.issue
        else:
            issue = create_from_github(mapping, entity, gh_issue, client)
            # Its comments may not all make it in this run: remember the item, so a resumed run finishes it.
            job.current_entity = entity
            if not _save_progress(job):
                return "imported"
        if field_map(mapping)["comments"] and gh_issue.get("comments") != 0:
            import_comments(issue, entity, mapping, client)
    except GitHubRetryableError:
        raise
    except Exception as exc:  # noqa: BLE001 - one bad issue shouldn't stop the import
        logger.warning("Importing a GitHub issue failed", extra={"job": str(job.id)}, exc_info=True)
        job.last_error = f"#{gh_issue.get('number')}: {exc.__class__.__name__}: {exc}"[:2000]
        return "failed"
    return "imported"


def process_page(job: IntegrationImportJob, client) -> str:
    """Import the page at the job's cursor. Returns "next", "done" or "cancelled"."""
    mapping = job.mapping
    filters = job.filters or {}
    params: Dict[str, Any] = {
        "state": filters.get("state") or "open",
        "sort": "created",
        "direction": "asc",
        "per_page": PER_PAGE,
        "page": job.page,
    }
    if filters.get("since"):
        params["since"] = filters["since"]
    labels = filters.get("labels") or []
    if len(labels) == 1:
        params["labels"] = labels[0]  # GitHub ANDs several labels, so "any of" is filtered here instead
    items = client.get(f"/repos/{mapping.repository.full_name}/issues", params=params) or []

    for position in range(job.index, len(items)):
        outcome = _import_one(job, mapping, items[position], client)
        if outcome:
            setattr(job, f"{outcome}_count", getattr(job, f"{outcome}_count") + 1)
        job.index = position + 1
        job.current_entity = None
        job.attempts = 0
        if not _save_progress(job):
            return "cancelled"
    if len(items) < PER_PAGE:
        return "done"
    job.page += 1
    job.index = 0
    return "next" if _save_progress(job) else "cancelled"


def run_import(job_id) -> str:
    from plane.integrations.tasks import backoff_seconds

    job = _claim(job_id)
    if job is None:
        return "not-runnable"
    mapping = job.mapping
    repository = mapping.repository
    installation = repository.installation
    if mapping.issue_sync_direction not in INBOUND or repository.removed_at or installation.suspended_at:
        _finish(job, ImportStatus.FAILED, "The repository no longer brings issues into this project.")
        return "failed"

    try:
        client = GitHubClient.for_installation(installation.external_installation_id)
        outcome = process_page(job, client)
    except GitHubRateLimited as exc:
        delay = max(int(exc.retry_after or 60), 1)
        # next_run_at tells the UI it is waiting for GitHub; it isn't an error.
        _release(job, next_run_at=timezone.now() + timedelta(seconds=delay))
        enqueue(job.id, countdown=delay)
        return "rate-limited"
    except GitHubRetryableError as exc:
        attempts = job.attempts + 1
        if attempts >= MAX_ATTEMPTS:
            _finish(job, ImportStatus.FAILED, f"{exc.__class__.__name__}: {exc}")
            return "failed"
        delay = backoff_seconds(attempts, exc.retry_after)
        _release(
            job,
            attempts=attempts,
            next_run_at=timezone.now() + timedelta(seconds=delay),
            last_error=f"{exc.__class__.__name__}: {exc}"[:2000],
        )
        enqueue(job.id, countdown=delay)
        return "retrying"
    except Exception as exc:  # noqa: BLE001 - the job records it; resume continues from the cursor
        logger.warning("GitHub historical import failed", extra={"job": str(job.id)}, exc_info=True)
        _finish(job, ImportStatus.FAILED, f"{exc.__class__.__name__}: {exc}")
        return "failed"

    if outcome == "done":
        _finish(job, ImportStatus.COMPLETED)
        return "completed"
    _release(job)
    if outcome == "next":
        enqueue(job.id)
    return outcome


@shared_task(acks_late=True)
def run_import_job(job_id):
    from plane.integrations.conf import is_github_integration_enabled

    if not is_github_integration_enabled():
        return "disabled"
    return run_import(job_id)
