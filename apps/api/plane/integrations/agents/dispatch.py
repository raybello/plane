# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Deliver agent events to subscription targets (AGENT_PLAN C1, C3).

handle_event() subscribes to every agent event. For a work item in a project with agent triggers
enabled, it finds the matching subscriptions, asks the loop guards (agents.guards) once per event, and
writes one IntegrationAgentDispatch row per subscription: queued, or skipped with the guard's reason.
Queued rows are sent by the deliver_agent_dispatch Celery task, which builds the payload
(agents.payloads), retries failures with backoff and marks a row dead after MAX_ATTEMPTS. Workspace
admins see the rows under Agent triggers and in Operations, and can replay failed ones.

redispatch() is the manual "Re-run agent": it resets the loop guards and sends the work item's last
event (or work_item.assigned_to_agent) again, bypassing the cooldown and the cap.
"""

import hashlib
import hmac
import json
import logging
from datetime import timedelta
from typing import Any, Dict, List, Optional, Tuple

from celery import shared_task
from django.conf import settings as django_settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from plane.integrations.agents import events, guards
from plane.integrations.agents.payloads import PayloadError, build_payload, compact_payload, workflow_inputs
from plane.integrations.agents.subscriptions import event_agent, matching_subscriptions
from plane.integrations.constants import AgentDispatchStatus, AgentTargetType, EntityKind
from plane.integrations.crypto import SecretError, decrypt_secret
from plane.integrations.github.client import GitHubClient
from plane.integrations.github.errors import GitHubError
from plane.integrations.models import (
    ExternalEntity,
    IntegrationAgent,
    IntegrationAgentDispatch,
    IntegrationAgentSubscription,
    IntegrationAgentTriggerSettings,
    IntegrationRepository,
    WorkItemExternalLink,
)

logger = logging.getLogger("plane.integrations.agents")

MAX_ATTEMPTS = 5
STALE_SENDING_SECONDS = 15 * 60
SIGNATURE_HEADER = "X-Plane-Agent-Signature-256"
EVENT_HEADER = "X-Plane-Agent-Event"
DELIVERY_HEADER = "X-Plane-Agent-Delivery"
USER_AGENT = "Plane-Agent-Dispatch"
REPLAYABLE = (AgentDispatchStatus.FAILED, AgentDispatchStatus.DEAD, AgentDispatchStatus.DELIVERED)
OPEN_PR_STATES = ("open", "draft")


class DispatchError(Exception):
    def __init__(self, message: str, *, retryable: bool = False, status: Optional[int] = None, retry_after=None):
        super().__init__(message)
        self.retryable = retryable
        self.status = status
        self.retry_after = retry_after


class RedispatchError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


# --- event handling -------------------------------------------------------------------------


def enabled_settings(project_id) -> Optional[IntegrationAgentTriggerSettings]:
    return IntegrationAgentTriggerSettings.objects.filter(project_id=project_id, enabled=True).first()


def latest_open_pull_request(issue) -> Optional[ExternalEntity]:
    link = (
        WorkItemExternalLink.objects.filter(
            issue_id=issue.id,
            is_skipped=False,
            entity__kind=EntityKind.PULL_REQUEST,
            entity__state__in=OPEN_PR_STATES,
        )
        .select_related("entity__repository__installation")
        .order_by("-entity__external_updated_at", "-created_at")
        .first()
    )
    return link.entity if link else None


def _event_entity(event) -> Tuple[Optional[ExternalEntity], bool]:
    """(entity, about_pr): the PR the event is about, or the item's latest open PR for item events."""
    link = event.link
    if link is not None and getattr(link, "entity_id", None):
        return link.entity, True
    entity_id = (event.data or {}).get("entity_id")
    if entity_id:
        entity = ExternalEntity.objects.filter(pk=entity_id).select_related("repository__installation").first()
        if entity is not None:
            return entity, True
    return latest_open_pull_request(event.issue), False


def _queue(rows: List[IntegrationAgentDispatch]) -> None:
    ids = [str(row.id) for row in rows if row.status == AgentDispatchStatus.QUEUED]
    if not ids:
        return

    def send():
        for dispatch_id in ids:
            try:
                deliver_agent_dispatch.delay(dispatch_id)
            except Exception:  # noqa: BLE001 - a broker hiccup leaves the row queued; replay recovers it
                logger.warning("could not queue an agent dispatch", extra={"dispatch": dispatch_id}, exc_info=True)

    transaction.on_commit(send)


def _create_rows(subs, *, issue, entity, agent, event_name, event_data, status, reason="", attempt=0, **extra):
    return [
        IntegrationAgentDispatch.objects.create(
            workspace_id=issue.workspace_id,
            project_id=issue.project_id,
            subscription=sub,
            issue=issue,
            entity=entity,
            agent=agent,
            event=event_name,
            event_data=event_data,
            status=status,
            reason=reason[:255],
            attempt_number=attempt,
            **extra,
        )
        for sub in subs
    ]


def handle_event(event) -> List[IntegrationAgentDispatch]:
    """Agent event bus subscriber: write and queue dispatch rows for the matching subscriptions."""
    issue = event.issue
    if issue is None:
        return []
    trigger_settings = enabled_settings(issue.project_id)
    if trigger_settings is None:
        return []
    entity, about_pr = _event_entity(event)
    agent = event_agent(issue, entity, event.agent)
    subs = matching_subscriptions(issue.project_id, event.name, issue, entity, agent)
    if not subs:
        return []

    event_data = json.loads(json.dumps(event.data or {}, default=str))
    event_data["occurred_at"] = event.occurred_at.isoformat()
    if event.name == events.WORK_ITEM_ASSIGNED_TO_AGENT:
        guards.reset_counters(issue)  # someone (re)assigned the work: a fresh start
    decision = guards.check_and_count(trigger_settings, issue, entity if about_pr else None, event.name)
    if decision.allowed:
        rows = _create_rows(
            subs,
            issue=issue,
            entity=entity,
            agent=agent,
            event_name=event.name,
            event_data=event_data,
            status=AgentDispatchStatus.QUEUED,
            attempt=decision.attempt,
        )
        _queue(rows)
    else:
        rows = _create_rows(
            subs,
            issue=issue,
            entity=entity,
            agent=agent,
            event_name=event.name,
            event_data=event_data,
            status=AgentDispatchStatus.SKIPPED,
            reason=decision.reason,
        )
        if decision.capped_now:
            guards.apply_cap(trigger_settings, issue, entity if about_pr else None, event.name)
    logger.info(
        "agent event dispatched",
        extra={
            "event": event.name,
            "issue_id": str(issue.id),
            "subscriptions": len(subs),
            "allowed": decision.allowed,
            "reason": decision.reason,
        },
    )
    return rows


def register() -> None:
    for name in events.EVENTS:
        events.subscribe(name, handle_event)


register()


# --- delivery -------------------------------------------------------------------------------


def sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _send_webhook(dispatch, payload) -> int:
    from plane.utils.url_security import pinned_fetch

    sub = dispatch.subscription
    url = (sub.target or {}).get("url")
    if not url:
        raise DispatchError("The subscription has no target URL.")
    try:
        secret = decrypt_secret(sub.secret)
    except SecretError as exc:
        raise DispatchError(f"{exc}. Rotate the webhook secret.")
    body = json.dumps(payload, separators=(",", ":"), default=str).encode()
    headers = {
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
        EVENT_HEADER: dispatch.event,
        DELIVERY_HEADER: str(dispatch.id),
        SIGNATURE_HEADER: sign(secret, body),
    }
    try:
        response = pinned_fetch(
            "POST",
            url,
            allowed_ips=getattr(django_settings, "WEBHOOK_ALLOWED_IPS", None),
            allowed_hosts=getattr(django_settings, "WEBHOOK_ALLOWED_HOSTS", None),
            headers=headers,
            data=body,
            timeout=15,
        )
    except ValueError as exc:
        raise DispatchError(f"The target URL isn't allowed: {exc}")
    except Exception as exc:  # noqa: BLE001 - network errors are worth a retry
        raise DispatchError(f"Network error: {exc.__class__.__name__}: {exc}", retryable=True)
    code = response.status_code
    if 200 <= code < 300:
        return code
    retryable = code >= 500 or code in (408, 429)
    retry_after = response.headers.get("Retry-After") if hasattr(response, "headers") else None
    raise DispatchError(
        f"The webhook answered HTTP {code}.",
        retryable=retryable,
        status=code,
        retry_after=int(retry_after) if str(retry_after or "").isdigit() else None,
    )


def _repository_for(dispatch) -> IntegrationRepository:
    target = dispatch.subscription.target or {}
    name = target.get("repository") or (
        dispatch.entity.repository.full_name if dispatch.entity is not None and dispatch.entity.repository_id else ""
    )
    if not name:
        raise DispatchError(
            "No repository to dispatch to: set the subscription's repository, or use it for events with a PR."
        )
    repository = (
        IntegrationRepository.objects.filter(
            workspace_id=dispatch.workspace_id, full_name__iexact=name, removed_at__isnull=True
        )
        .select_related("installation")
        .first()
    )
    if repository is None or repository.installation is None:
        raise DispatchError(f"Repository {name} isn't connected to this workspace any more.")
    return repository


GITHUB_HINTS = {
    AgentTargetType.REPOSITORY_DISPATCH: "repository_dispatch needs the GitHub App permission Contents: write.",
    AgentTargetType.WORKFLOW_DISPATCH: (
        "workflow_dispatch needs the GitHub App permission Actions: write, a workflow with an on.workflow_dispatch "
        "trigger and the inputs plane_event, plane_work_item and plane_payload."
    ),
}


def _send_github(dispatch, payload, client=None) -> int:
    sub = dispatch.subscription
    repository = _repository_for(dispatch)
    repo = repository.full_name
    client = client or GitHubClient.for_installation(repository.installation)
    target = sub.target or {}
    try:
        if sub.target_type == AgentTargetType.REPOSITORY_DISPATCH:
            client.request(
                "POST",
                f"/repos/{repo}/dispatches",
                json={
                    "event_type": target.get("event_type") or "plane-agent",
                    "client_payload": compact_payload(payload),
                },
            )
        else:
            ref = target.get("ref") or ""
            entity = dispatch.entity
            if not ref and entity is not None and entity.repository_id == repository.id:
                ref = (entity.data or {}).get("head_ref", "")
            ref = ref or repository.default_branch or "main"
            client.request(
                "POST",
                f"/repos/{repo}/actions/workflows/{target.get('workflow')}/dispatches",
                json={"ref": ref, "inputs": workflow_inputs(payload)},
            )
    except GitHubError as exc:
        hint = GITHUB_HINTS.get(sub.target_type, "") if exc.status in (403, 404, 422) else ""
        raise DispatchError(
            f"GitHub refused the dispatch: {exc}. {hint}".strip(),
            retryable=exc.retryable,
            status=exc.status,
            retry_after=exc.retry_after,
        )
    return 204


def send(dispatch, payload, *, client=None) -> int:
    if dispatch.subscription.target_type == AgentTargetType.WEBHOOK:
        return _send_webhook(dispatch, payload)
    return _send_github(dispatch, payload, client=client)


def backoff_seconds(attempt: int, retry_after=None) -> int:
    from plane.integrations.tasks import backoff_seconds as base

    return base(attempt, retry_after)


def _claim(dispatch_id) -> Optional[IntegrationAgentDispatch]:
    stale = timezone.now() - timedelta(seconds=STALE_SENDING_SECONDS)
    with transaction.atomic():
        dispatch = (
            IntegrationAgentDispatch.objects.select_for_update(skip_locked=True)
            .filter(pk=dispatch_id)
            .filter(
                Q(status__in=[AgentDispatchStatus.QUEUED, AgentDispatchStatus.FAILED])
                | Q(status=AgentDispatchStatus.SENDING, updated_at__lt=stale)
            )
            .first()
        )
        if dispatch is None:
            return None
        dispatch.status = AgentDispatchStatus.SENDING
        dispatch.attempts += 1
        dispatch.save(update_fields=["status", "attempts", "updated_at"])
    return (
        IntegrationAgentDispatch.objects.select_related(
            "subscription", "issue__project", "issue__workspace", "entity__repository__installation", "agent__bot_user"
        )
        .filter(pk=dispatch.pk)
        .first()
    )


def _finish(dispatch, status, *, error="", code=None) -> None:
    dispatch.status = status
    dispatch.last_error = error[:5000]
    dispatch.response_status = code
    fields = ["status", "last_error", "response_status", "updated_at"]
    if status == AgentDispatchStatus.DELIVERED:
        dispatch.delivered_at = timezone.now()
        fields.append("delivered_at")
    dispatch.save(update_fields=fields)


def process_dispatch(dispatch_id, *, client=None) -> Tuple[str, Optional[int]]:
    """Send one dispatch. Returns (outcome, retry countdown or None)."""
    dispatch = _claim(dispatch_id)
    if dispatch is None:
        return "skipped", None
    try:
        if not dispatch.payload:
            dispatch.payload = build_payload(dispatch, client=client)
            dispatch.save(update_fields=["payload", "updated_at"])
        code = send(dispatch, dispatch.payload, client=client)
    except (DispatchError, PayloadError) as exc:
        retryable = getattr(exc, "retryable", False)
        code = getattr(exc, "status", None)
        if not retryable or dispatch.attempts >= MAX_ATTEMPTS:
            _finish(dispatch, AgentDispatchStatus.DEAD, error=str(exc), code=code)
            logger.warning("agent dispatch failed permanently", extra={"dispatch": str(dispatch.id), "error": str(exc)})
            return AgentDispatchStatus.DEAD, None
        _finish(dispatch, AgentDispatchStatus.FAILED, error=str(exc), code=code)
        return AgentDispatchStatus.FAILED, backoff_seconds(dispatch.attempts, getattr(exc, "retry_after", None))
    except Exception as exc:  # noqa: BLE001 - unexpected errors are retried, then dead-lettered
        error = f"{exc.__class__.__name__}: {exc}"
        logger.exception("agent dispatch crashed", extra={"dispatch": str(dispatch.id)})
        if dispatch.attempts >= MAX_ATTEMPTS:
            _finish(dispatch, AgentDispatchStatus.DEAD, error=error)
            return AgentDispatchStatus.DEAD, None
        _finish(dispatch, AgentDispatchStatus.FAILED, error=error)
        return AgentDispatchStatus.FAILED, backoff_seconds(dispatch.attempts)
    _finish(dispatch, AgentDispatchStatus.DELIVERED, code=code)
    return AgentDispatchStatus.DELIVERED, None


@shared_task(bind=True, max_retries=MAX_ATTEMPTS, acks_late=True)
def deliver_agent_dispatch(self, dispatch_id):
    outcome, countdown = process_dispatch(dispatch_id)
    if outcome == AgentDispatchStatus.FAILED and countdown is not None:
        raise self.retry(countdown=countdown)
    return outcome


def can_replay(dispatch) -> bool:
    if dispatch.status in REPLAYABLE:
        return True
    stale = timezone.now() - timedelta(seconds=STALE_SENDING_SECONDS)
    return dispatch.status in (AgentDispatchStatus.QUEUED, AgentDispatchStatus.SENDING) and dispatch.updated_at < stale


def replay_dispatch(dispatch, *, rebuild: bool = False) -> IntegrationAgentDispatch:
    """Send a stored dispatch again (same payload unless rebuild). Loop guards don't apply: it's the same run."""
    dispatch.status = AgentDispatchStatus.QUEUED
    dispatch.last_error = ""
    dispatch.response_status = None
    dispatch.attempts = 0
    fields = ["status", "last_error", "response_status", "attempts", "updated_at"]
    if rebuild:
        dispatch.payload = {}
        fields.append("payload")
    dispatch.save(update_fields=fields)
    _queue([dispatch])
    return dispatch


# --- manual re-run --------------------------------------------------------------------------


def redispatch(issue, user, *, event: Optional[str] = None, subscription_id=None) -> List[IntegrationAgentDispatch]:
    """Re-run the agent for a work item by hand: reset the guards, remove the needs-human label, send again."""
    trigger_settings = enabled_settings(issue.project_id)
    if trigger_settings is None:
        raise RedispatchError(
            f"Agent triggers are off for project {issue.project.identifier}. A workspace admin can turn them on "
            "under Settings → Integrations → GitHub → Agent triggers.",
            status=409,
        )
    if event is not None and event not in events.EVENTS:
        raise RedispatchError(f"Unknown event '{event}'. Use any of: {', '.join(events.EVENTS)}.")

    previous = IntegrationAgentDispatch.objects.filter(issue_id=issue.id).select_related("entity", "agent")
    if event:
        previous = previous.filter(event=event)
    if subscription_id:
        previous = previous.filter(subscription_id=subscription_id)
    last = previous.order_by("-created_at").first()

    if last is not None:
        event_name, event_data, entity, agent = last.event, dict(last.event_data or {}), last.entity, last.agent
    else:
        event_name = event or events.WORK_ITEM_ASSIGNED_TO_AGENT
        event_data, entity, agent = {"reason": "manual"}, latest_open_pull_request(issue), None
    agent = agent or event_agent(issue, entity, None)
    event_data["occurred_at"] = timezone.now().isoformat()
    event_data["manual"] = True

    if subscription_id:
        subs = list(
            IntegrationAgentSubscription.objects.filter(project_id=issue.project_id, pk=subscription_id, enabled=True)
        )
        if not subs:
            raise RedispatchError("That subscription doesn't exist in this project or is turned off.", status=404)
    else:
        subs = [
            sub
            for sub in IntegrationAgentSubscription.objects.filter(project_id=issue.project_id, enabled=True)
            if event_name in (sub.events or [])
        ]
        if not subs:
            raise RedispatchError(
                f"No enabled agent subscription in {issue.project.identifier} receives {event_name}. "
                "Add one under Agent triggers, or pass event or subscription_id.",
                status=404,
            )

    guards.reset_counters(issue)
    guards.remove_label(issue, trigger_settings.needs_human_label)
    rows = _create_rows(
        subs,
        issue=issue,
        entity=entity,
        agent=agent,
        event_name=event_name,
        event_data=event_data,
        status=AgentDispatchStatus.QUEUED,
        manual=True,
        triggered_by=user if getattr(user, "is_authenticated", False) else None,
    )
    _queue(rows)
    return rows


# --- serialization --------------------------------------------------------------------------


def serialize_dispatch(dispatch, *, detail: bool = False) -> Dict[str, Any]:
    issue = dispatch.issue
    entity = dispatch.entity
    data = {
        "id": str(dispatch.id),
        "project_id": str(dispatch.project_id),
        "subscription": {
            "id": str(dispatch.subscription_id),
            "name": dispatch.subscription.name,
            "target_type": dispatch.subscription.target_type,
        },
        "event": dispatch.event,
        "status": dispatch.status,
        "reason": dispatch.reason,
        "manual": dispatch.manual,
        "attempt_number": dispatch.attempt_number,
        "attempts": dispatch.attempts,
        "response_status": dispatch.response_status,
        "last_error": dispatch.last_error if detail else dispatch.last_error[:300],
        "work_item": (
            {"id": str(issue.id), "identifier": f"{issue.project.identifier}-{issue.sequence_id}", "name": issue.name}
            if issue is not None
            else None
        ),
        "pull_request": (
            {
                "repository": entity.repository.full_name if entity.repository_id else None,
                "number": entity.number,
                "url": entity.url,
            }
            if entity is not None
            else None
        ),
        "agent": {"id": str(dispatch.agent_id), "name": dispatch.agent.name} if dispatch.agent_id else None,
        "created_at": dispatch.created_at,
        "updated_at": dispatch.updated_at,
        "delivered_at": dispatch.delivered_at,
        "can_replay": can_replay(dispatch),
    }
    if detail:
        data["payload"] = dispatch.payload
        data["event_data"] = dispatch.event_data
    return data


def dispatch_queryset():
    return IntegrationAgentDispatch.objects.select_related(
        "subscription", "issue__project", "entity__repository", "agent"
    ).order_by("-created_at")


def loop_state(issue) -> Dict[str, Any]:
    """Loop-guard counters and recent dispatches of a work item (for the Development panel, F3)."""
    from plane.integrations.agents.subscriptions import serialize_settings, trigger_settings

    row = trigger_settings(issue.project)
    counters = issue.integration_agent_loop_counters.select_related("entity__repository").order_by("scope_key")
    recent = dispatch_queryset().filter(issue_id=issue.id)[:10]
    return {
        "settings": serialize_settings(row),
        "needs_human": guards.has_label(issue, row.needs_human_label),
        "counters": [
            {
                "scope": counter.scope_key,
                "pull_request": (
                    {
                        "repository": counter.entity.repository.full_name if counter.entity.repository_id else None,
                        "number": counter.entity.number,
                    }
                    if counter.entity_id
                    else None
                ),
                "attempts": counter.attempts,
                "max": row.max_dispatches,
                "last_event": counter.last_event,
                "last_dispatched_at": counter.last_dispatched_at,
                "capped_at": counter.capped_at,
            }
            for counter in counters
        ],
        "recent_dispatches": [serialize_dispatch(dispatch) for dispatch in recent],
    }


def agents_for(workspace) -> List[Dict[str, Any]]:
    return [
        {"id": str(agent.id), "name": agent.name, "slug": agent.slug}
        for agent in IntegrationAgent.objects.filter(workspace=workspace, is_active=True)
    ]
