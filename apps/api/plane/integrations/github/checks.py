# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Combined CI status for pull requests: check runs (GitHub Actions and other apps) plus
classic commit statuses, rolled up into one state for the Development panel."""

import logging
from typing import Any, Dict, List

from plane.integrations.constants import EntityKind, Provider
from plane.integrations.events.registry import EventContext, on
from plane.integrations.github.client import GitHubClient
from plane.integrations.github.errors import GitHubError
from plane.integrations.github.pull_requests import repository_for
from plane.integrations.models import ExternalEntity

logger = logging.getLogger("plane.integrations")

MAX_ITEMS = 50
FAILING = {"failure", "timed_out", "cancelled", "action_required", "startup_failure", "error"}
NEUTRAL = {"neutral", "skipped", "stale"}


def _run_state(run: Dict[str, Any]) -> str:
    if run.get("status") != "completed":
        return "pending"
    conclusion = run.get("conclusion") or ""
    if conclusion in FAILING:
        return "failure"
    if conclusion in NEUTRAL:
        return "neutral"
    return "success"


def _status_state(status: Dict[str, Any]) -> str:
    return {"success": "success", "pending": "pending"}.get(status.get("state"), "failure")


def summarize(check_runs: List[Dict[str, Any]], statuses: List[Dict[str, Any]], sha: str) -> Dict[str, Any]:
    items = [
        {
            "name": run.get("name", ""),
            "state": _run_state(run),
            "url": run.get("html_url") or run.get("details_url") or "",
        }
        for run in check_runs
    ]
    # Commit statuses repeat per context; the API returns the latest first.
    seen = set()
    for status in statuses:
        context = status.get("context", "")
        if context in seen:
            continue
        seen.add(context)
        items.append({"name": context, "state": _status_state(status), "url": status.get("target_url") or ""})

    failed = sum(1 for item in items if item["state"] == "failure")
    pending = sum(1 for item in items if item["state"] == "pending")
    if not items:
        state = "neutral"
    elif failed:
        state = "failure"
    elif pending:
        state = "pending"
    elif all(item["state"] == "neutral" for item in items):
        state = "neutral"
    else:
        state = "success"
    order = {"failure": 0, "pending": 1, "success": 2, "neutral": 3}
    items.sort(key=lambda item: (order[item["state"]], item["name"].lower()))
    return {
        "state": state,
        "total": len(items),
        "failed": failed,
        "pending": pending,
        "sha": sha,
        "items": items[:MAX_ITEMS],
    }


def refresh_checks(client: GitHubClient, entity: ExternalEntity) -> Dict[str, Any]:
    sha = entity.data.get("head_sha")
    if not sha or entity.repository is None:
        return {}
    repo = entity.repository.full_name
    runs = list(client.paginate(f"/repos/{repo}/commits/{sha}/check-runs", item_key="check_runs"))[:200]
    combined = client.get(f"/repos/{repo}/commits/{sha}/status") or {}
    summary = summarize(runs, combined.get("statuses") or [], sha)
    entity.data = {**entity.data, "checks": summary}
    ExternalEntity.objects.filter(pk=entity.pk).update(data=entity.data)
    return summary


def _refresh_for_sha(ctx: EventContext, sha: str) -> int:
    repository = repository_for(ctx)
    if repository is None or not sha:
        return 0
    entities = ExternalEntity.objects.filter(
        repository=repository, kind=EntityKind.PULL_REQUEST, data__head_sha=sha
    ).exclude(state__in=["merged", "closed"])
    if not entities:
        return 0
    client = GitHubClient.for_installation(ctx.installation.external_installation_id)
    refreshed = 0
    for entity in entities:
        try:
            refresh_checks(client, entity)
            refreshed += 1
        except GitHubError:
            logger.warning("Could not refresh checks", exc_info=True)
    return refreshed


@on(Provider.GITHUB, "check_run")
@on(Provider.GITHUB_ENTERPRISE, "check_run")
def handle_check_run(ctx: EventContext):
    if ctx.installation is None:
        return "unlinked"
    return {"refreshed": _refresh_for_sha(ctx, (ctx.payload.get("check_run") or {}).get("head_sha", ""))}


@on(Provider.GITHUB, "check_suite")
@on(Provider.GITHUB_ENTERPRISE, "check_suite")
def handle_check_suite(ctx: EventContext):
    if ctx.installation is None:
        return "unlinked"
    return {"refreshed": _refresh_for_sha(ctx, (ctx.payload.get("check_suite") or {}).get("head_sha", ""))}


@on(Provider.GITHUB, "status")
@on(Provider.GITHUB_ENTERPRISE, "status")
def handle_status(ctx: EventContext):
    if ctx.installation is None:
        return "unlinked"
    return {"refreshed": _refresh_for_sha(ctx, ctx.payload.get("sha", ""))}
