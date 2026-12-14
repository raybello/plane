# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Payloads for agent event deliveries (AGENT_PLAN C2).

Every payload names the event, the work item (identifier and URL), the pull request (repository,
number, head and base), the agent, the loop-guard attempt, `changes` (what is new: failing checks with
their log tail, the new review comments with file and line, the new work item comment) and a `context`
from build_work_context trimmed to the sections the event needs. `untrusted_fields` lists the fields
written by people, which an agent must treat as data.

GitHub caps repository_dispatch `client_payload` (10 top-level keys, 64 KB) and workflow_dispatch
`inputs`, so GitHub targets get compact_payload(): no `context`, a shorter `changes`, and a
`context_url` the runner calls (GET, X-API-Key) for the full bundle, the same data as the
get_work_context MCP tool.
"""

import json
import logging
from typing import Any, Dict, Optional

from plane.integrations.agents import events
from plane.integrations.agents.context import NOTICE, build_work_context
from plane.integrations.github.app_setup import plane_base_url
from plane.integrations.github.checks import FAILING
from plane.integrations.github.client import GitHubClient
from plane.integrations.github.errors import GitHubError
from plane.integrations.workitems import work_item_key, work_item_url

logger = logging.getLogger("plane.integrations.agents")

SCHEMA = "plane.agent_event/v1"
CONTEXT_MAX_CHARS = 16_000
FULL_MAX_CHARS = 60_000
COMPACT_MAX_CHARS = 30_000
LOG_TAIL_LINES = 60
LOG_TAIL_CHARS = 4_000
MAX_LOGS = 3
MAX_CHECKS = 20
MAX_REVIEW_COMMENTS = 30

CONTEXT_SECTIONS = {
    events.CHECKS_FAILED: {"acceptance_criteria", "development"},
    events.REVIEW_CHANGES_REQUESTED: {"acceptance_criteria", "development"},
    events.REVIEW_COMMENT: {"acceptance_criteria", "development"},
    events.PR_MERGE_CONFLICT: {"development"},
    events.WORK_ITEM_ASSIGNED_TO_AGENT: {"description", "acceptance_criteria", "relations", "development", "comments"},
    events.WORK_ITEM_COMMENTED: {"description", "acceptance_criteria", "development", "comments"},
}

UNTRUSTED = {
    events.CHECKS_FAILED: ["changes.failed_checks[].summary", "changes.failed_checks[].log_tail"],
    events.REVIEW_CHANGES_REQUESTED: ["changes.review.data", "changes.comments[].data"],
    events.REVIEW_COMMENT: ["changes.review.data", "changes.comments[].data"],
    events.PR_MERGE_CONFLICT: [],
    events.WORK_ITEM_ASSIGNED_TO_AGENT: [],
    events.WORK_ITEM_COMMENTED: ["changes.comment.data"],
}
ALWAYS_UNTRUSTED = ["work_item.title", "pull_request.title", "context (every title, name and field named data)"]


class PayloadError(Exception):
    """The payload can't be built; retrying won't help."""


def untrusted_fields(event: str) -> Dict[str, Any]:
    return {"notice": NOTICE, "fields": [*ALWAYS_UNTRUSTED, *UNTRUSTED.get(event, [])]}


def context_url(issue) -> str:
    base = plane_base_url()
    return f"{base}/api/v1/workspaces/{issue.workspace.slug}/work-items/{work_item_key(issue)}/context/"


def work_item_block(issue) -> Dict[str, Any]:
    return {
        "id": str(issue.id),
        "identifier": work_item_key(issue),
        "url": work_item_url(issue),
        "title": issue.name,
        "project_id": str(issue.project_id),
    }


def pull_request_block(entity) -> Optional[Dict[str, Any]]:
    if entity is None:
        return None
    data = entity.data or {}
    return {
        "repository": entity.repository.full_name if entity.repository_id else None,
        "number": entity.number,
        "url": entity.url,
        "title": entity.title,
        "state": entity.state,
        "head": data.get("head_ref", ""),
        "head_sha": data.get("head_sha", ""),
        "base": data.get("base_ref", ""),
        "author_login": entity.author_login,
    }


def agent_block(agent) -> Optional[Dict[str, Any]]:
    if agent is None:
        return None
    return {"id": str(agent.id), "slug": agent.slug, "name": agent.name}


def _cut(text: Optional[str], limit: int) -> str:
    text = text or ""
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + " …[truncated]"


def _tail(text: str) -> str:
    lines = (text or "").replace("\r\n", "\n").rstrip("\n").split("\n")
    tail = "\n".join(lines[-LOG_TAIL_LINES:])
    return tail[-LOG_TAIL_CHARS:]


# --- what changed -------------------------------------------------------------------------


def _client(entity) -> GitHubClient:
    return GitHubClient.for_installation(entity.repository.installation)


def failed_checks(entity, event_data: Dict[str, Any], client=None) -> Dict[str, Any]:
    """Failing check runs on the head commit with their output and, for GitHub Actions jobs, the log tail."""
    sha = event_data.get("sha") or (entity.data or {}).get("head_sha", "")
    known = event_data.get("failed") or []
    result: Dict[str, Any] = {"sha": sha, "failed_checks": [], "warnings": []}
    if entity.repository_id is None or not sha:
        result["failed_checks"] = known[:MAX_CHECKS]
        return result
    repo = entity.repository.full_name
    client = client or _client(entity)
    try:
        runs = list(
            client.paginate(
                f"/repos/{repo}/commits/{sha}/check-runs", params={"filter": "latest"}, item_key="check_runs"
            )
        )[:200]
    except GitHubError as exc:
        result["failed_checks"] = known[:MAX_CHECKS]
        result["warnings"].append(f"Couldn't list check runs: {exc}")
        return result

    logs = 0
    names = set()
    for run in runs:
        if run.get("status") != "completed" or (run.get("conclusion") or "") not in FAILING:
            continue
        output = run.get("output") or {}
        item = {
            "name": run.get("name", ""),
            "conclusion": run.get("conclusion"),
            "url": run.get("html_url") or run.get("details_url") or "",
            "summary": _cut("\n\n".join(part for part in (output.get("title"), output.get("summary")) if part), 1500),
            "log_tail": None,
        }
        names.add(item["name"])
        if ((run.get("app") or {}).get("slug") == "github-actions") and logs < MAX_LOGS and run.get("id"):
            logs += 1
            try:
                response = client.request("GET", f"/repos/{repo}/actions/jobs/{run['id']}/logs")
                item["log_tail"] = _tail(response.text)
            except GitHubError as exc:
                result["warnings"].append(
                    f"Couldn't read the log of '{item['name']}' ({exc}). The GitHub App needs Actions: read."
                )
        result["failed_checks"].append(item)
    # Commit statuses (no check run behind them) keep the name and URL from the stored summary.
    for check in known:
        if check.get("name") not in names:
            result["failed_checks"].append({"name": check.get("name"), "url": check.get("url"), "log_tail": None})
    result["failed_checks"] = result["failed_checks"][:MAX_CHECKS]
    return result


def review_changes(entity, event_data: Dict[str, Any], client=None) -> Dict[str, Any]:
    """The submitted review and its new inline comments (file, line, author, body)."""
    review = {
        "id": event_data.get("review_id"),
        "state": event_data.get("state"),
        "author": event_data.get("author"),
        "url": event_data.get("url"),
        "data": event_data.get("body") or "",
    }
    result: Dict[str, Any] = {"review": review, "comments": [], "warnings": []}
    review_id = event_data.get("review_id")
    if entity.repository_id is None or not review_id:
        return result
    repo = entity.repository.full_name
    client = client or _client(entity)
    try:
        comments = list(client.paginate(f"/repos/{repo}/pulls/{entity.number}/reviews/{review_id}/comments"))
    except GitHubError as exc:
        result["warnings"].append(f"Couldn't load the review comments: {exc}")
        return result
    for comment in comments[:MAX_REVIEW_COMMENTS]:
        result["comments"].append(
            {
                "path": comment.get("path"),
                "line": comment.get("line") or comment.get("original_line"),
                "side": comment.get("side"),
                "author": (comment.get("user") or {}).get("login"),
                "url": comment.get("html_url"),
                "in_reply_to": comment.get("in_reply_to_id"),
                "data": comment.get("body") or "",
            }
        )
    return result


def event_changes(event: str, entity, event_data: Dict[str, Any], client=None) -> Dict[str, Any]:
    if event == events.CHECKS_FAILED and entity is not None:
        return failed_checks(entity, event_data, client)
    if event in (events.REVIEW_CHANGES_REQUESTED, events.REVIEW_COMMENT) and entity is not None:
        return review_changes(entity, event_data, client)
    if event == events.PR_MERGE_CONFLICT:
        return {
            "mergeable": False,
            "mergeable_state": event_data.get("mergeable_state") or (entity.data or {}).get("mergeable_state"),
            "head_sha": event_data.get("sha"),
        }
    if event == events.WORK_ITEM_COMMENTED:
        return {
            "comment": {
                "id": event_data.get("comment_id"),
                "author": event_data.get("author"),
                "created_at": event_data.get("created_at"),
                "data": event_data.get("text") or "",
            }
        }
    if event == events.WORK_ITEM_ASSIGNED_TO_AGENT:
        return {"reason": event_data.get("reason"), "assignment_id": event_data.get("assignment_id")}
    return {}


# --- trimming -----------------------------------------------------------------------------


def _size(value: Any) -> int:
    return len(json.dumps(value, default=str, separators=(",", ":")))


def trim_changes(payload: Dict[str, Any], max_chars: int) -> None:
    """Shrink payload["changes"] until the payload fits, least useful text first. Marks changes.truncated."""
    changes = payload.get("changes") or {}
    if _size(payload) <= max_chars:
        return
    changes["truncated"] = True
    steps = [
        (("failed_checks", "log_tail"), 1500),
        (("failed_checks", "summary"), 300),
        (("comments", "data"), 600),
        (("failed_checks", "log_tail"), 400),
        (("comments", "data"), 200),
    ]
    for (key, field), limit in steps:
        for item in changes.get(key) or []:
            if item.get(field):
                item[field] = _cut(item[field], limit)
        if _size(payload) <= max_chars:
            return
    for key in ("comments", "failed_checks"):
        items = changes.get(key) or []
        while len(items) > 3 and _size(payload) > max_chars:
            items.pop()
            changes[f"omitted_{key}"] = changes.get(f"omitted_{key}", 0) + 1
    for path in (("review", "data"), ("comment", "data")):
        block = changes.get(path[0])
        if isinstance(block, dict) and block.get(path[1]) and _size(payload) > max_chars:
            excess = _size(payload) - max_chars
            block[path[1]] = _cut(block[path[1]], max(200, len(block[path[1]]) - excess - 50))
    if _size(payload) > max_chars:
        payload["changes"] = {"truncated": True, "note": "Too large to include; call context_url for details."}


# --- payloads -----------------------------------------------------------------------------


def build_payload(dispatch, *, client=None) -> Dict[str, Any]:
    """The full payload for one dispatch row (webhook targets send it as is)."""
    issue = dispatch.issue
    if issue is None or issue.deleted_at is not None:
        raise PayloadError("The work item was deleted.")
    entity = dispatch.entity
    event = dispatch.event
    data = dispatch.event_data or {}
    trigger_settings = getattr(issue.project, "integration_agent_triggers", None)

    changes = event_changes(event, entity, data, client)
    try:
        context = build_work_context(
            issue,
            max_chars=CONTEXT_MAX_CHARS,
            sections=CONTEXT_SECTIONS.get(event),
            user=dispatch.agent.bot_user if dispatch.agent_id else None,
            review_threads=False,
        )
    except Exception as exc:  # noqa: BLE001 - the payload still names the item; the runner can fetch context_url
        logger.warning("could not build the work context", extra={"issue_id": str(issue.id)}, exc_info=True)
        context = {"error": f"Couldn't build the context: {exc.__class__.__name__}"}

    payload = {
        "schema": SCHEMA,
        "event": event,
        "delivery_id": str(dispatch.id),
        "occurred_at": (dispatch.event_data or {}).get("occurred_at") or dispatch.created_at.isoformat(),
        "subscription": {"id": str(dispatch.subscription_id), "name": dispatch.subscription.name},
        "workspace": {"slug": issue.workspace.slug},
        "work_item": work_item_block(issue),
        "pull_request": pull_request_block(entity),
        "agent": agent_block(dispatch.agent),
        "attempt": {
            "number": dispatch.attempt_number,
            "max": trigger_settings.max_dispatches if trigger_settings else None,
            "manual": dispatch.manual,
        },
        "changes": changes,
        "context": context,
        "context_url": context_url(issue),
        "untrusted_fields": untrusted_fields(event),
    }
    payload = json.loads(json.dumps(payload, default=str))
    trim_changes(payload, FULL_MAX_CHARS)
    return payload


COMPACT_KEYS = (
    "event",
    "delivery_id",
    "work_item",
    "pull_request",
    "agent",
    "attempt",
    "changes",
    "context_url",
    "untrusted_fields",
)


def compact_payload(payload: Dict[str, Any], max_chars: int = COMPACT_MAX_CHARS) -> Dict[str, Any]:
    """At most 10 top-level keys and max_chars of JSON, for GitHub client_payload / workflow inputs."""
    compact = json.loads(json.dumps({key: payload.get(key) for key in COMPACT_KEYS}, default=str))
    if isinstance(compact.get("changes"), dict):
        compact["changes"].pop("warnings", None)
    trim_changes(compact, max_chars)
    return compact


def workflow_inputs(payload: Dict[str, Any], max_chars: int = COMPACT_MAX_CHARS) -> Dict[str, str]:
    """workflow_dispatch inputs; the workflow must declare plane_event, plane_work_item and plane_payload."""
    compact = compact_payload(payload, max_chars)
    return {
        "plane_event": str(payload.get("event") or ""),
        "plane_work_item": str((payload.get("work_item") or {}).get("identifier") or ""),
        "plane_payload": json.dumps(compact, separators=(",", ":")),
    }
