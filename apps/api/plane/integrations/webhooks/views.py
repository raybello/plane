# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Inbound GitHub webhook endpoint.

Verifies the HMAC signature, stores the delivery (deduplicated on the
X-GitHub-Delivery id) and returns 202 straight away; a Celery task does the
work. GitHub gives up on a delivery after 10 seconds, so nothing slow runs here.
"""

import json
import logging
from urllib.parse import parse_qs

from django.db import IntegrityError, transaction
from django.http import HttpRequest, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from plane.integrations.conf import get_github_app_credentials, is_github_integration_enabled
from plane.integrations.constants import GITHUB_DOT_COM
from plane.integrations.github.hosts import normalize_host, provider_for_host
from plane.integrations.github.signature import verify_signature
from plane.integrations.models import WebhookDelivery
from plane.integrations.operations import schedule_prune
from plane.integrations.tasks import enqueue_delivery

logger = logging.getLogger("plane.integrations")

MAX_BODY_BYTES = 25 * 1024 * 1024  # GitHub caps payloads at 25 MB


def _error(status: int, message: str) -> JsonResponse:
    return JsonResponse({"error": message}, status=status)


def _parse_payload(request: HttpRequest, body: bytes):
    content_type = (request.content_type or "").lower()
    if content_type == "application/x-www-form-urlencoded":
        payload = parse_qs(body.decode()).get("payload", ["{}"])[0]
        return json.loads(payload)
    return json.loads(body.decode() or "{}")


@csrf_exempt
@require_POST
def github_webhook(request: HttpRequest) -> JsonResponse:
    if not is_github_integration_enabled():
        return _error(404, "Not found")

    try:
        length = int(request.META.get("CONTENT_LENGTH") or 0)
    except ValueError:
        length = 0
    if length > MAX_BODY_BYTES:
        return _error(413, "Payload too large")

    credentials = get_github_app_credentials()
    if not credentials.webhook_secret:
        return _error(503, "GitHub App is not configured")

    body = request.body
    if not verify_signature(credentials.webhook_secret, body, request.headers.get("X-Hub-Signature-256", "")):
        return _error(401, "Invalid signature")

    event = request.headers.get("X-GitHub-Event", "").strip()
    delivery_id = request.headers.get("X-GitHub-Delivery", "").strip()
    if not event or not delivery_id:
        return _error(400, "Missing X-GitHub-Event or X-GitHub-Delivery header")

    try:
        payload = _parse_payload(request, body)
    except (ValueError, UnicodeDecodeError):
        return _error(400, "Invalid JSON payload")
    if not isinstance(payload, dict):
        return _error(400, "Invalid JSON payload")

    raw_host = request.headers.get("X-GitHub-Enterprise-Host") or credentials.host or GITHUB_DOT_COM
    try:
        host = normalize_host(raw_host, allow_http=True)
    except ValueError:
        host = raw_host.strip().lower() or GITHUB_DOT_COM
    provider = provider_for_host(host)
    installation_id = (payload.get("installation") or {}).get("id")

    try:
        with transaction.atomic():
            delivery = WebhookDelivery.objects.create(
                provider=provider,
                host=host,
                delivery_id=delivery_id[:64],
                event=event[:64],
                action=str(payload.get("action") or "")[:64],
                external_installation_id=installation_id if isinstance(installation_id, int) else None,
                payload=payload,
            )
            enqueue_delivery(delivery.id)
    except IntegrityError:
        # GitHub redelivery (or a retry after our 202 was lost): already stored.
        logger.info(
            "Duplicate GitHub delivery ignored",
            extra={"github_delivery": delivery_id[:64], "event": event, "installation": installation_id},
        )
        return JsonResponse({"status": "duplicate"}, status=200)

    logger.debug(
        "GitHub delivery stored",
        extra={"delivery": str(delivery.id), "github_delivery": delivery.delivery_id, "event": event},
    )
    # Retention runs opportunistically here (at most hourly), so no beat schedule is needed.
    schedule_prune()
    return JsonResponse({"status": "accepted", "id": str(delivery.id)}, status=202)
