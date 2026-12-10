# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Celery tasks that process stored webhook deliveries."""

import logging
from datetime import timedelta

from celery import shared_task
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from plane.integrations.constants import DeliveryStatus
from plane.integrations.events.registry import EventContext, dispatch
from plane.integrations.models import IntegrationInstallation, WebhookDelivery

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


def _resolve_installation(delivery):
    if not delivery.external_installation_id:
        return None
    return IntegrationInstallation.objects.filter(
        provider=delivery.provider,
        host=delivery.host,
        external_installation_id=delivery.external_installation_id,
    ).first()


@shared_task(bind=True, max_retries=MAX_ATTEMPTS, acks_late=True)
def process_webhook_delivery(self, delivery_id):
    delivery = _claim(delivery_id)
    if delivery is None:
        return "skipped"

    ctx = EventContext(
        delivery=delivery,
        provider=delivery.provider,
        host=delivery.host,
        event=delivery.event,
        action=delivery.action,
        payload=delivery.payload,
        installation=_resolve_installation(delivery),
    )
    try:
        handled = dispatch(ctx)
    except Exception as exc:  # noqa: BLE001 - every failure is recorded on the delivery
        retryable = getattr(exc, "retryable", True)
        error = f"{exc.__class__.__name__}: {exc}"
        if not retryable or delivery.attempts >= MAX_ATTEMPTS:
            _finish(delivery, DeliveryStatus.DEAD, error)
            logger.exception("Integration delivery failed permanently", extra={"delivery": str(delivery.id)})
            return "dead"
        _finish(delivery, DeliveryStatus.FAILED, error)
        countdown = backoff_seconds(delivery.attempts, getattr(exc, "retry_after", None))
        logger.warning(
            "Integration delivery failed; retrying",
            extra={"delivery": str(delivery.id), "countdown": countdown, "error": error},
        )
        raise self.retry(exc=exc, countdown=countdown)

    _finish(delivery, DeliveryStatus.PROCESSED if handled else DeliveryStatus.IGNORED)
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
