# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Celery tasks that process stored webhook deliveries."""

import logging
import time
from datetime import timedelta

from celery import shared_task
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from plane.integrations.constants import DeliveryStatus
from plane.integrations.events.registry import EventContext, dispatch
from plane.integrations.models import IntegrationInstallation, WebhookDelivery
from plane.integrations.operations import delivery_log_extra

logger = logging.getLogger("plane.integrations")

MAX_ATTEMPTS = 8
MAX_BACKOFF = 60 * 60  # 1 hour
STALE_PROCESSING = timedelta(minutes=15)


def backoff_seconds(attempt: int, retry_after=None) -> int:
    """Exponential backoff (30s, 60s, 120s, ... capped at 1h); a provider-supplied delay wins if longer."""
    delay = min(30 * (2 ** max(attempt - 1, 0)), MAX_BACKOFF)
    if retry_after:
        delay = max(delay, int(retry_after))
    return min(delay, MAX_BACKOFF)


def _claim(delivery_id):
    """Mark a delivery as processing. Returns None when another worker has it or it is finished."""
    with transaction.atomic():
        delivery = (
            WebhookDelivery.objects.select_for_update(skip_locked=True)
            .filter(pk=delivery_id)
            .filter(
                Q(status__in=[DeliveryStatus.RECEIVED, DeliveryStatus.FAILED])
                # A worker that died mid-run leaves PROCESSING behind; acks_late redelivers the task.
                | Q(status=DeliveryStatus.PROCESSING, updated_at__lt=timezone.now() - STALE_PROCESSING)
            )
            .first()
        )
        if delivery is None:
            return None
        delivery.status = DeliveryStatus.PROCESSING
        delivery.attempts += 1
        delivery.save(update_fields=["status", "attempts", "updated_at"])
        return delivery


def _finish(delivery, status, error=""):
    delivery.status = status
    delivery.last_error = error[:5000]
    if status in (DeliveryStatus.PROCESSED, DeliveryStatus.IGNORED):
        delivery.processed_at = timezone.now()
    delivery.save(update_fields=["status", "last_error", "processed_at", "updated_at"])


def _resolve_installations(delivery):
    if not delivery.external_installation_id:
        return []
    return list(
        IntegrationInstallation.objects.filter(
            provider=delivery.provider,
            host=delivery.host,
            external_installation_id=delivery.external_installation_id,
        )
        .select_related("workspace", "provider_record")
        .order_by("created_at")
    )


@shared_task(bind=True, max_retries=MAX_ATTEMPTS, acks_late=True)
def process_webhook_delivery(self, delivery_id):
    delivery = _claim(delivery_id)
    if delivery is None:
        logger.debug("Integration delivery skipped (claimed elsewhere or finished)", extra={"delivery": delivery_id})
        return "skipped"
    started = time.monotonic()

    installations = _resolve_installations(delivery)
    targets = installations if installations else [None]
    try:
        handled = False
        for installation in targets:
            ctx = EventContext(
                delivery=delivery,
                provider=delivery.provider,
                host=delivery.host,
                event=delivery.event,
                action=delivery.action,
                payload=delivery.payload,
                installation=installation,
            )
            if dispatch(ctx):
                handled = True
    except Exception as exc:  # noqa: BLE001 - every failure is recorded on the delivery
        retryable = getattr(exc, "retryable", True)
        error = f"{exc.__class__.__name__}: {exc}"
        if not retryable or delivery.attempts >= MAX_ATTEMPTS:
            _finish(delivery, DeliveryStatus.DEAD, error)
            logger.exception(
                "Integration delivery failed permanently", extra={**delivery_log_extra(delivery), "error": error}
            )
            return "dead"
        _finish(delivery, DeliveryStatus.FAILED, error)
        countdown = backoff_seconds(delivery.attempts, getattr(exc, "retry_after", None))
        logger.warning(
            "Integration delivery failed; retrying",
            extra={**delivery_log_extra(delivery), "countdown": countdown, "error": error},
        )
        raise self.retry(exc=exc, countdown=countdown)

    outcome = DeliveryStatus.PROCESSED if handled else DeliveryStatus.IGNORED
    _finish(delivery, outcome)
    logger.info(
        "Integration delivery %s",
        outcome,
        extra={**delivery_log_extra(delivery), "duration_ms": int((time.monotonic() - started) * 1000)},
    )
    return "processed" if handled else "ignored"


def enqueue_delivery(delivery_id) -> None:
    transaction.on_commit(lambda: process_webhook_delivery.delay(str(delivery_id)))


def replay_delivery(delivery: WebhookDelivery) -> None:
    """Run a stored delivery again (used by the health page and for manual recovery)."""
    delivery.status = DeliveryStatus.RECEIVED
    delivery.last_error = ""
    delivery.attempts = 0
    delivery.save(update_fields=["status", "last_error", "attempts", "updated_at"])
    enqueue_delivery(delivery.id)
    logger.info("Integration delivery queued for replay", extra=delivery_log_extra(delivery))


@shared_task
def prune_webhook_deliveries():
    """Retention: drop processed and ignored deliveries past the configured age (queued at most hourly)."""
    from plane.integrations.operations import prune_deliveries

    return prune_deliveries()


@shared_task(bind=True, max_retries=3, acks_late=True)
def resync_installation_pull_requests(self, installation_id):
    """Workspace "Resync": re-fetch open pull requests to refresh links and checks."""
    from plane.integrations.models import IntegrationInstallation
    from plane.integrations.operations import resync_pull_requests, set_resync_status

    installation = IntegrationInstallation.objects.select_related("workspace").filter(pk=installation_id).first()
    if installation is None:
        return "missing"
    extra = {"installation": installation.external_installation_id, "workspace": str(installation.workspace_id)}
    try:
        stats = resync_pull_requests(installation)
    except Exception as exc:  # noqa: BLE001 - the outcome is shown on the workspace page
        set_resync_status(installation, status="failed", finished_at=timezone.now().isoformat(), error=str(exc)[:500])
        logger.warning("GitHub installation resync failed", extra=extra, exc_info=True)
        return "failed"
    set_resync_status(
        installation, status="done", finished_at=timezone.now().isoformat(), error="", pull_requests=stats
    )
    logger.info("GitHub installation resynced", extra={**extra, **stats})
    return stats


@shared_task(bind=True, max_retries=5, acks_late=True)
def sync_issue_to_github(self, issue_id):
    """Plane -> GitHub for one work item (debounced by plane.integrations.signals)."""
    from plane.db.models import Issue
    from plane.integrations.conf import is_github_integration_enabled
    from plane.integrations.github.issue_sync import record_error, sync_outbound

    if not is_github_integration_enabled():
        return "disabled"
    issue = Issue.issue_objects.filter(pk=issue_id).select_related("project", "state", "workspace").first()
    if issue is None:
        return "missing"
    try:
        return sync_outbound(issue)
    except Exception as exc:  # noqa: BLE001 - recorded on the sync record and retried
        record_error(issue_id, f"{exc.__class__.__name__}: {exc}")
        if getattr(exc, "retryable", False) and self.request.retries < self.max_retries:
            raise self.retry(
                exc=exc, countdown=backoff_seconds(self.request.retries + 1, getattr(exc, "retry_after", None))
            )
        logger.warning("Outbound GitHub sync failed", extra={"issue": issue_id}, exc_info=True)
        return "failed"


@shared_task(bind=True, max_retries=5, acks_late=True)
def sync_comment_to_github(self, comment_id):
    """Plane -> GitHub for one comment (create, edit or delete)."""
    from plane.integrations.conf import is_github_integration_enabled
    from plane.integrations.github.comment_sync import sync_comment_outbound

    if not is_github_integration_enabled():
        return "disabled"
    try:
        return sync_comment_outbound(comment_id)
    except Exception as exc:  # noqa: BLE001
        if getattr(exc, "retryable", False) and self.request.retries < self.max_retries:
            raise self.retry(
                exc=exc, countdown=backoff_seconds(self.request.retries + 1, getattr(exc, "retry_after", None))
            )
        logger.warning("Outbound GitHub comment sync failed", extra={"comment": comment_id}, exc_info=True)
        return "failed"
