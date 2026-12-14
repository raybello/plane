# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""In-process event bus for agent-facing events (plan C1).

emit() never runs handlers inline: they run after the surrounding database transaction commits
(immediately when there is none), so a rolled-back change never notifies anyone. A failing
handler is logged and never breaks the caller or the other handlers.

Handlers receive one AgentEvent. Subscribe to "*" to receive every event. Built-in subscribers log
each event and deliver it to the project's agent subscriptions (agents/dispatch.py).
"""

import logging
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from django.db import transaction
from django.utils import timezone

logger = logging.getLogger("plane.integrations.agents")

CHECKS_FAILED = "checks.failed"
REVIEW_CHANGES_REQUESTED = "review.changes_requested"
REVIEW_COMMENT = "review.comment"
PR_MERGE_CONFLICT = "pr.merge_conflict"
WORK_ITEM_ASSIGNED_TO_AGENT = "work_item.assigned_to_agent"
WORK_ITEM_COMMENTED = "work_item.commented"

EVENTS = (
    CHECKS_FAILED,
    REVIEW_CHANGES_REQUESTED,
    REVIEW_COMMENT,
    PR_MERGE_CONFLICT,
    WORK_ITEM_ASSIGNED_TO_AGENT,
    WORK_ITEM_COMMENTED,
)
ALL = "*"


@dataclass
class AgentEvent:
    name: str
    workspace_id: Any
    issue: Any = None  # plane.db.models.Issue
    link: Any = None  # WorkItemExternalLink
    agent: Any = None  # IntegrationAgent
    data: Dict[str, Any] = field(default_factory=dict)
    occurred_at: datetime = field(default_factory=timezone.now)


Handler = Callable[[AgentEvent], Any]

_SUBSCRIBERS: Dict[str, List[Handler]] = defaultdict(list)


def subscribe(event: str, handler: Handler) -> Handler:
    """Register handler for event (or "*" for all). Registering the same handler twice is a no-op."""
    handlers = _SUBSCRIBERS[event]
    if handler not in handlers:
        handlers.append(handler)
    return handler


def unsubscribe(event: str, handler: Handler) -> None:
    handlers = _SUBSCRIBERS.get(event, [])
    if handler in handlers:
        handlers.remove(handler)


def _run(event: AgentEvent) -> None:
    for handler in [*_SUBSCRIBERS.get(event.name, []), *_SUBSCRIBERS.get(ALL, [])]:
        try:
            handler(event)
        except Exception:
            logger.exception("agent event handler failed", extra={"event": event.name})


def emit(
    event: str,
    *,
    workspace_id,
    issue=None,
    link=None,
    agent=None,
    data: Optional[Dict[str, Any]] = None,
) -> AgentEvent:
    """Queue event for its subscribers; they run once the current transaction commits."""
    if event not in EVENTS:
        logger.warning("unknown agent event %s", event)
    payload = AgentEvent(name=event, workspace_id=workspace_id, issue=issue, link=link, agent=agent, data=data or {})
    transaction.on_commit(lambda: _run(payload))
    return payload


def log_event(event: AgentEvent) -> None:
    logger.info(
        "agent event %s",
        event.name,
        extra={
            "event": event.name,
            "workspace_id": str(event.workspace_id),
            "issue_id": str(event.issue.id) if event.issue is not None else None,
            "agent": event.agent.slug if event.agent is not None else None,
        },
    )


subscribe(ALL, log_event)


def _clear_subscribers_for_tests() -> Dict[str, List[Handler]]:
    snapshot = {key: list(value) for key, value in _SUBSCRIBERS.items()}
    _SUBSCRIBERS.clear()
    return snapshot


def _restore_subscribers_for_tests(snapshot: Dict[str, List[Handler]]) -> None:
    _SUBSCRIBERS.clear()
    _SUBSCRIBERS.update(snapshot)
