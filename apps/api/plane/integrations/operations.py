# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Operations for the GitHub integration: delivery health, retention, replay,
rate-limit budgets, workspace resync and reset (F1.8).

The HTTP layer is in api/operations.py; this module holds the logic so tasks
and views share it.
"""

import logging
import os
from datetime import timedelta
from typing import Any, Dict, Iterable, List, Optional

from django.db import transaction
from django.db.models import Count, Max, Min, Q
from django.utils import timezone

from plane.integrations.constants import DeliveryStatus, EntityKind
from plane.integrations.models import (
    ExternalEntity,
    IntegrationInstallation,
    IntegrationRepository,
    SyncRecord,
    WebhookDelivery,
    WorkItemExternalLink,
)

logger = logging.getLogger("plane.integrations")

RETENTION_KEY = "GITHUB_WEBHOOK_RETENTION_DAYS"
DEFAULT_RETENTION_DAYS = 14
MAX_RETENTION_DAYS = 365
PRUNE_LOCK_KEY = "integrations:github:deliveries:prune-lock"
PRUNE_INTERVAL = 60 * 60  # seconds between opportunistic prunes
PRUNE_BATCH = 1000
PRUNABLE = (DeliveryStatus.PROCESSED, DeliveryStatus.IGNORED)
REPLAYABLE = (DeliveryStatus.FAILED, DeliveryStatus.DEAD, DeliveryStatus.PROCESSED, DeliveryStatus.IGNORED)
BULK_REPLAY_LIMIT = 500
MAX_OPEN_PRS_PER_REPO = 300
MAX_STALE_PRS_PER_REPO = 100


def _redis():
    from plane.settings.redis import redis_instance

    return redis_instance()


def delivery_log_extra(delivery) -> Dict[str, Any]:
    """Structured fields for log lines about one delivery."""
    return {
        "delivery": str(delivery.id),
        "github_delivery": delivery.delivery_id,
        "event": delivery.event,
        "action": delivery.action,
        "installation": delivery.external_installation_id,
        "attempts": delivery.attempts,
    }


# --- retention ------------------------------------------------------------------


def retention_days() -> int:
    from plane.license.utils.instance_value import get_configuration_value

    (value,) = get_configuration_value(
        [{"key": RETENTION_KEY, "default": os.environ.get(RETENTION_KEY, str(DEFAULT_RETENTION_DAYS))}]
    )
    try:
        days = int(str(value).strip())
    except (TypeError, ValueError):
        return DEFAULT_RETENTION_DAYS
    return min(max(days, 1), MAX_RETENTION_DAYS)


def set_retention_days(days: int) -> int:
    from plane.integrations.github import app_setup

    days = min(max(int(days), 1), MAX_RETENTION_DAYS)
    app_setup.save_configuration({RETENTION_KEY: str(days)})
    return days


def prune_deliveries(days: Optional[int] = None, now=None) -> int:
    """Delete processed and ignored deliveries older than the retention window. Failed and dead rows stay."""
    days = days or retention_days()
    cutoff = (now or timezone.now()) - timedelta(days=days)
    deleted = 0
    while True:
        ids = list(
            WebhookDelivery.objects.filter(status__in=PRUNABLE, created_at__lt=cutoff).values_list("id", flat=True)[
                :PRUNE_BATCH
            ]
        )
        if not ids:
            break
        deleted += WebhookDelivery.objects.filter(id__in=ids).delete()[0]
    if deleted:
        logger.info("Pruned integration webhook deliveries", extra={"deleted": deleted, "retention_days": days})
    return deleted


def schedule_prune() -> bool:
    """Queue a prune at most once per PRUNE_INTERVAL (a Redis key is the lock), so no beat schedule is needed."""
    try:
        acquired = _redis().set(PRUNE_LOCK_KEY, timezone.now().isoformat(), nx=True, ex=PRUNE_INTERVAL)
    except Exception:  # noqa: BLE001 - pruning must never break webhook ingress
        logger.warning("Could not take the delivery prune lock", exc_info=True)
        return False
    if not acquired:
        return False
    from plane.integrations.tasks import prune_webhook_deliveries

    transaction.on_commit(lambda: prune_webhook_deliveries.delay())
    return True


# --- health summary and deliveries ---------------------------------------------


def health_summary(now=None) -> Dict[str, Any]:
    now = now or timezone.now()
    since = now - timedelta(hours=24)
    last_24h = {status: 0 for status in DeliveryStatus.values}
    for row in WebhookDelivery.objects.filter(created_at__gte=since).values("status").annotate(n=Count("id")):
        last_24h[row["status"]] = row["n"]
    totals = {status: 0 for status in DeliveryStatus.values}
    for row in WebhookDelivery.objects.values("status").annotate(n=Count("id")):
        totals[row["status"]] = row["n"]
    bounds = WebhookDelivery.objects.aggregate(last=Max("created_at"), oldest=Min("created_at"))
    last = WebhookDelivery.objects.order_by("-created_at").only("event", "action", "created_at").first()
    installations = IntegrationInstallation.objects.select_related("workspace").order_by("account_login", "created_at")
    grouped_installations: Dict[int, Dict[str, Any]] = {}
    for installation in installations:
        entry = grouped_installations.get(installation.external_installation_id)
        if entry is None:
            grouped_installations[installation.external_installation_id] = {
                "external_installation_id": installation.external_installation_id,
                "account_login": installation.account_login,
                "workspace": installation.workspace.slug,
                "workspaces": [installation.workspace.slug],
                "suspended": installation.suspended_at is not None,
            }
        elif installation.workspace.slug not in entry["workspaces"]:
            entry["workspaces"].append(installation.workspace.slug)
            entry["workspace"] = ", ".join(entry["workspaces"])
    return {
        "last_24h": last_24h,
        "totals": totals,
        "last_event_at": bounds["last"],
        "last_event": f"{last.event}.{last.action}".rstrip(".") if last else None,
        "oldest_delivery_at": bounds["oldest"],
        "retention_days": retention_days(),
        "events": sorted(WebhookDelivery.objects.order_by("event").values_list("event", flat=True).distinct()[:100]),
        "installations": list(grouped_installations.values()),
    }


def filter_deliveries(params) -> Any:
    queryset = WebhookDelivery.objects.all()
    statuses = [value for value in (params.get("status") or "").split(",") if value in DeliveryStatus.values]
    if statuses:
        queryset = queryset.filter(status__in=statuses)
    if params.get("event"):
        queryset = queryset.filter(event=params["event"])
    installation = str(params.get("installation") or "").strip()
    if installation.isdigit():
        queryset = queryset.filter(external_installation_id=int(installation))
    search = str(params.get("search") or "").strip()
    if search:
        queryset = queryset.filter(Q(delivery_id__icontains=search) | Q(last_error__icontains=search))
    return queryset.order_by("-created_at")


def installation_logins(external_ids: Iterable[Optional[int]]) -> Dict[int, str]:
    ids = {value for value in external_ids if value}
    rows = IntegrationInstallation.objects.filter(external_installation_id__in=ids).values_list(
        "external_installation_id", "account_login"
    )
    return dict(rows)


def payload_summary(delivery: WebhookDelivery) -> Dict[str, Any]:
    payload = delivery.payload or {}
    summary: Dict[str, Any] = {
        "repository": (payload.get("repository") or {}).get("full_name"),
        "sender": (payload.get("sender") or {}).get("login"),
        "installation": (payload.get("installation") or {}).get("id"),
        "keys": sorted(payload.keys())[:40],
    }
    for kind in ("pull_request", "issue"):
        item = payload.get(kind)
        if isinstance(item, dict):
            summary[kind] = {"number": item.get("number"), "title": item.get("title"), "url": item.get("html_url")}
    if payload.get("ref"):
        summary["ref"] = payload.get("ref")
    if isinstance(payload.get("commits"), list):
        summary["commits"] = len(payload["commits"])
    return {key: value for key, value in summary.items() if value not in (None, [], "")}


def can_replay(delivery: WebhookDelivery) -> bool:
    if delivery.status in REPLAYABLE or delivery.status == DeliveryStatus.RECEIVED:
        return True
    # A delivery stuck in processing (worker crash) can be replayed once it is stale.
    from plane.integrations.tasks import STALE_PROCESSING

    return delivery.updated_at < timezone.now() - STALE_PROCESSING


def bulk_replay(statuses: List[str], limit: int = BULK_REPLAY_LIMIT) -> int:
    from plane.integrations.tasks import replay_delivery

    statuses = [status for status in statuses if status in (DeliveryStatus.FAILED, DeliveryStatus.DEAD)]
    if not statuses:
        return 0
    deliveries = WebhookDelivery.objects.filter(status__in=statuses).order_by("created_at")[:limit]
    count = 0
    for delivery in deliveries:
        replay_delivery(delivery)
        count += 1
    logger.info("Bulk replay of integration deliveries", extra={"statuses": statuses, "count": count})
    return count


# --- GitHub-side webhook log and rate limits ----------------------------------------


def github_deliveries(client, per_page: int = 50, cursor: Optional[str] = None) -> Dict[str, Any]:
    """GitHub's own log of App webhook deliveries (GET /app/hook/deliveries), marked with what we stored."""
    params: Dict[str, Any] = {"per_page": min(max(per_page, 1), 100)}
    if cursor:
        params["cursor"] = cursor
    response = client.request("GET", "/app/hook/deliveries", params=params)
    rows = response.json() or []
    stored = set(
        WebhookDelivery.objects.filter(
            delivery_id__in=[row.get("guid") for row in rows if row.get("guid")]
        ).values_list("delivery_id", flat=True)
    )
    next_url = response.links.get("next", {}).get("url", "")
    next_cursor = None
    if "cursor=" in next_url:
        from urllib.parse import parse_qs, urlparse

        next_cursor = (parse_qs(urlparse(next_url).query).get("cursor") or [None])[0]
    return {
        "results": [
            {
                "id": row.get("id"),
                "guid": row.get("guid"),
                "delivered_at": row.get("delivered_at"),
                "redelivery": bool(row.get("redelivery")),
                "duration": row.get("duration"),
                "status": row.get("status"),
                "status_code": row.get("status_code"),
                "event": row.get("event"),
                "action": row.get("action"),
                "installation_id": row.get("installation_id"),
                "repository_id": row.get("repository_id"),
                "stored": row.get("guid") in stored,
            }
            for row in rows
        ],
        "next_cursor": next_cursor,
    }


def redeliver(client, hook_delivery_id: int) -> None:
    """Ask GitHub to send a delivery again (POST /app/hook/deliveries/{id}/attempts)."""
    client.post(f"/app/hook/deliveries/{int(hook_delivery_id)}/attempts")


def send_test_delivery(client) -> Dict[str, Any]:
    """GitHub has no ping endpoint for App webhooks, so redeliver the latest delivery (a ping when there is one)
    and let the admin watch it arrive. A redelivery reuses the GUID, so the receiver dedupes it."""
    rows = client.get("/app/hook/deliveries", params={"per_page": 50}) or []
    if not rows:
        return {}
    target = next((row for row in rows if row.get("event") == "ping"), rows[0])
    redeliver(client, target["id"])
    return {"id": target["id"], "guid": target.get("guid"), "event": target.get("event")}


RATE_LIMIT_RESOURCES = ("core", "search", "graphql")


def rate_limit_for(installation: IntegrationInstallation, client=None) -> Dict[str, Any]:
    from plane.integrations.github.client import GitHubClient
    from plane.integrations.github.errors import GitHubError

    result: Dict[str, Any] = {
        "external_installation_id": installation.external_installation_id,
        "account_login": installation.account_login,
        "workspace": installation.workspace.slug,
        "suspended": installation.suspended_at is not None,
        "resources": {},
        "error": "",
    }
    if installation.suspended_at:
        return result
    try:
        client = client or GitHubClient.for_installation(
            installation.external_installation_id,
            host=installation.host,
            api_base_url=installation.resolved_api_base_url,
        )
        body = client.get("/rate_limit") or {}
    except GitHubError as exc:
        result["error"] = str(exc)[:300]
        return result
    resources = body.get("resources") or {}
    for name in RATE_LIMIT_RESOURCES:
        data = resources.get(name)
        if data:
            result["resources"][name] = {key: data.get(key) for key in ("limit", "remaining", "used", "reset")}
    return result


# --- workspace operations ------------------------------------------------------


def set_resync_status(installation: IntegrationInstallation, **values) -> None:
    config = dict(installation.config or {})
    config["last_resync"] = {**(config.get("last_resync") or {}), **values}
    installation.config = config
    IntegrationInstallation.objects.filter(pk=installation.pk).update(config=config, updated_at=timezone.now())


def resync_pull_requests(installation: IntegrationInstallation, client=None) -> Dict[str, int]:
    """Re-fetch open PRs of every active repo: refresh entities, links and checks.

    PRs we still think are open but GitHub no longer lists (a missed close or merge) are fetched one by one.
    PR automation is not run: a resync should not move work items on its own.
    """
    from plane.integrations.constants import Provider
    from plane.integrations.events.registry import EventContext
    from plane.integrations.github.checks import refresh_checks
    from plane.integrations.github.client import GitHubClient
    from plane.integrations.github.errors import GitHubError, GitHubNotFound
    from plane.integrations.github.pull_requests import link_pull_request, upsert_pull_request

    client = client or GitHubClient.for_installation(
        installation.external_installation_id,
        host=installation.host,
        api_base_url=installation.resolved_api_base_url,
    )
    stats = {"repositories": 0, "pull_requests": 0, "closed": 0, "errors": 0}
    repositories = IntegrationRepository.objects.filter(
        installation=installation, removed_at__isnull=True, is_archived=False
    ).order_by("full_name")
    for repository in repositories:
        stats["repositories"] += 1
        repository.installation = installation
        ctx = EventContext(
            delivery=None,
            provider=installation.provider or Provider.GITHUB,
            host=installation.host,
            event="resync",
            action="",
            payload={},
            installation=installation,
        )
        seen = set()
        try:
            for index, pr in enumerate(
                client.paginate(f"/repos/{repository.full_name}/pulls", params={"state": "open", "sort": "updated"})
            ):
                if index >= MAX_OPEN_PRS_PER_REPO:
                    break
                entity, _ = upsert_pull_request(repository, pr)
                seen.add(pr["number"])
                link_pull_request(ctx, entity, pr)
                try:
                    refresh_checks(client, entity)
                except GitHubError:
                    logger.warning("Could not refresh checks during resync", extra={"entity": str(entity.id)})
                stats["pull_requests"] += 1
        except GitHubError:
            stats["errors"] += 1
            logger.warning(
                "Resync of open pull requests failed", extra={"repository": repository.full_name}, exc_info=True
            )
            continue

        stale = (
            ExternalEntity.objects.filter(
                repository=repository, kind=EntityKind.PULL_REQUEST, state__in=["open", "draft"]
            )
            .exclude(number__in=seen)
            .order_by("-updated_at")[:MAX_STALE_PRS_PER_REPO]
        )
        for entity in stale:
            try:
                pr = client.get(f"/repos/{repository.full_name}/pulls/{entity.number}")
            except GitHubNotFound:
                continue
            except GitHubError:
                stats["errors"] += 1
                continue
            upsert_pull_request(repository, pr)
            stats["closed"] += 1
    return stats


def reset_workspace(workspace) -> Dict[str, int]:
    """Forget every link, tracked GitHub object and sync record of the workspace. Installations, repositories,
    repo-project mappings, rules and settings stay, so new events start linking again straight away."""
    with transaction.atomic():
        links = WorkItemExternalLink.objects.filter(workspace=workspace).delete()[0]
        records = SyncRecord.objects.filter(workspace=workspace).delete()[0]
        entities = ExternalEntity.objects.filter(workspace=workspace).delete()[0]
    logger.warning(
        "GitHub integration reset for workspace",
        extra={"workspace": str(workspace.id), "links": links, "sync_records": records, "entities": entities},
    )
    return {"links": links, "sync_records": records, "entities": entities}


def sync_errors(workspace, limit: int = 200) -> List[SyncRecord]:
    return list(
        SyncRecord.objects.filter(workspace=workspace)
        .exclude(last_error="")
        .select_related("entity__repository", "issue__project")
        .order_by("-updated_at")[:limit]
    )


def retry_sync_record(record: SyncRecord) -> str:
    """Clear the error and queue the outbound sync again."""
    from plane.integrations.tasks import sync_comment_to_github, sync_issue_to_github

    SyncRecord.objects.filter(pk=record.pk).update(last_error="", updated_at=timezone.now())
    if record.comment_id:
        comment_id = str(record.comment_id)
        transaction.on_commit(lambda: sync_comment_to_github.delay(comment_id))
        return "comment"
    if record.issue_id:
        issue_id = str(record.issue_id)
        transaction.on_commit(lambda: sync_issue_to_github.delay(issue_id))
        return "issue"
    return "none"
