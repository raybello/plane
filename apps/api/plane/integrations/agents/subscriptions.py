# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Agent subscriptions (AGENT_PLAN C1): per-project (events, filters, target) rows, their settings and matching.

A subscription delivers agent events (agents.events) of one project to a target:

- webhook: a signed HTTPS POST. The HMAC-SHA256 secret is stored encrypted (crypto.encrypt_secret).
- repository_dispatch: POST /repos/{repo}/dispatches through the GitHub App installation.
- workflow_dispatch: POST /repos/{repo}/actions/workflows/{workflow}/dispatches through the installation.

Nothing is delivered until a workspace admin enables agent triggers for the project
(IntegrationAgentTriggerSettings.enabled). Filters narrow which events a subscription receives; the
repository and base branch filters only constrain events that concern a pull request.
"""

import re
import secrets
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from django.conf import settings as django_settings

from plane.db.models import IssueAssignee, IssueLabel
from plane.integrations.agents import events
from plane.integrations.agents.identity import get_agent_for_login
from plane.integrations.constants import AgentTargetType
from plane.integrations.crypto import encrypt_secret
from plane.integrations.models import (
    IntegrationAgent,
    IntegrationAgentSubscription,
    IntegrationAgentTriggerSettings,
    IntegrationRepository,
)

SUBSCRIBABLE_EVENTS = list(events.EVENTS)
FILTER_KEYS = ("repositories", "base_branches", "agent_only", "agent_ids", "labels")
MAX_LIST = 50
MAX_DISPATCHES_LIMIT = 50
MAX_COOLDOWN_SECONDS = 7 * 24 * 60 * 60
DEFAULT_EVENT_TYPE = "plane-agent"
WORKFLOW_RE = re.compile(r"^(\d+|[\w.\-]+\.ya?ml)$")
REPO_RE = re.compile(r"^[\w.\-]+/[\w.\-]+$")
EVENT_TYPE_RE = re.compile(r"^[\w.:\-]{1,100}$")
# A git ref name: no spaces, "..", "~", "^", ":", "?", "*", "[" or "\\".
REF_RE = re.compile(r"^(?!.*\.\.)[^\s~^:?*\[\\]{1,255}$")


class SubscriptionError(ValueError):
    pass


# --- project settings -----------------------------------------------------------


def trigger_settings(project) -> IntegrationAgentTriggerSettings:
    """The project's settings, unsaved defaults when none exist yet."""
    row = IntegrationAgentTriggerSettings.objects.filter(project_id=project.id).first()
    return row or IntegrationAgentTriggerSettings(project=project, workspace_id=project.workspace_id)


def serialize_settings(row: IntegrationAgentTriggerSettings) -> Dict[str, Any]:
    return {
        "project_id": str(row.project_id),
        "enabled": row.enabled,
        "max_dispatches": row.max_dispatches,
        "cooldown_seconds": row.cooldown_seconds,
        "needs_human_label": row.needs_human_label,
        "updated_at": row.updated_at,
    }


def _int_in(value, name: str, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise SubscriptionError(f"{name} must be a whole number between {low} and {high}.")
    if not low <= number <= high:
        raise SubscriptionError(f"{name} must be between {low} and {high}.")
    return number


def update_settings(project, data: Dict[str, Any], user=None) -> IntegrationAgentTriggerSettings:
    row = trigger_settings(project)
    if "enabled" in data:
        row.enabled = bool(data["enabled"])
    if "max_dispatches" in data:
        row.max_dispatches = _int_in(data["max_dispatches"], "max_dispatches", 1, MAX_DISPATCHES_LIMIT)
    if "cooldown_seconds" in data:
        row.cooldown_seconds = _int_in(data["cooldown_seconds"], "cooldown_seconds", 0, MAX_COOLDOWN_SECONDS)
    if "needs_human_label" in data:
        label = str(data["needs_human_label"] or "").strip()
        if not label:
            raise SubscriptionError("needs_human_label can't be empty; it marks items that need a person.")
        row.needs_human_label = label[:255]
    row.updated_by = user if getattr(user, "is_authenticated", False) else None
    row.save()
    return row


# --- validation -----------------------------------------------------------------


def _string_list(value, name: str, *, lower: bool = False) -> List[str]:
    if value in (None, ""):
        return []
    if isinstance(value, str):
        value = [part for part in value.split(",")]
    if not isinstance(value, (list, tuple)):
        raise SubscriptionError(f"filters.{name} must be a list of strings.")
    items = []
    for item in value:
        text = str(item or "").strip()
        if lower:
            text = text.lower()
        if text and text not in items:
            items.append(text)
    if len(items) > MAX_LIST:
        raise SubscriptionError(f"filters.{name} takes at most {MAX_LIST} values.")
    return items


def clean_events(value) -> List[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)) or not value:
        raise SubscriptionError(f"events must be a non-empty list of: {', '.join(SUBSCRIBABLE_EVENTS)}.")
    unknown = [item for item in value if item not in SUBSCRIBABLE_EVENTS]
    if unknown:
        raise SubscriptionError(f"Unknown event '{unknown[0]}'. Use any of: {', '.join(SUBSCRIBABLE_EVENTS)}.")
    return [event for event in SUBSCRIBABLE_EVENTS if event in value]


def clean_filters(value, workspace) -> Dict[str, Any]:
    value = value or {}
    if not isinstance(value, dict):
        raise SubscriptionError("filters must be an object.")
    unknown = sorted(set(value) - set(FILTER_KEYS))
    if unknown:
        raise SubscriptionError(f"Unknown filter '{unknown[0]}'. Use any of: {', '.join(FILTER_KEYS)}.")
    repositories = _string_list(value.get("repositories"), "repositories", lower=True)
    for repo in repositories:
        if not REPO_RE.match(repo):
            raise SubscriptionError(f"filters.repositories: '{repo}' isn't an owner/name repository.")
    agent_ids = _string_list(value.get("agent_ids"), "agent_ids")
    if agent_ids:
        known = {
            str(pk)
            for pk in IntegrationAgent.objects.filter(workspace=workspace, pk__in=_uuids(agent_ids)).values_list(
                "pk", flat=True
            )
        }
        missing = [agent_id for agent_id in agent_ids if agent_id not in known]
        if missing:
            raise SubscriptionError(f"filters.agent_ids: no agent {missing[0]} in this workspace.")
    return {
        "repositories": repositories,
        "base_branches": _string_list(value.get("base_branches"), "base_branches"),
        "agent_only": bool(value.get("agent_only")) or bool(agent_ids),
        "agent_ids": agent_ids,
        "labels": _string_list(value.get("labels"), "labels", lower=True),
    }


def _uuids(values) -> List[str]:
    import uuid

    result = []
    for value in values:
        try:
            result.append(str(uuid.UUID(str(value))))
        except (TypeError, ValueError):
            continue
    return result


def validate_webhook_url(url: str) -> str:
    url = str(url or "").strip()
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise SubscriptionError("target.url must be an https:// URL.")
    if len(url) > 1000:
        raise SubscriptionError("target.url is too long (1000 characters at most).")
    from plane.utils.ip_address import validate_url

    try:
        validate_url(
            url,
            allowed_ips=getattr(django_settings, "WEBHOOK_ALLOWED_IPS", None),
            allowed_hosts=getattr(django_settings, "WEBHOOK_ALLOWED_HOSTS", None),
        )
    except ValueError:
        raise SubscriptionError(
            "target.url points at a private or unreachable address. Use a public HTTPS endpoint, or ask the "
            "instance admin to allow the host in WEBHOOK_ALLOWED_HOSTS."
        )
    return url


def _repository(workspace, name) -> str:
    name = str(name or "").strip()
    if not name:
        return ""
    if not REPO_RE.match(name):
        raise SubscriptionError("target.repository must look like owner/name, or be empty for the PR's repository.")
    exists = IntegrationRepository.objects.filter(
        workspace=workspace, full_name__iexact=name, removed_at__isnull=True
    ).exists()
    if not exists:
        raise SubscriptionError(
            f"Repository {name} isn't connected to this workspace. Install the GitHub App on it first."
        )
    return name


def clean_target(target_type: str, value, workspace) -> Dict[str, Any]:
    value = value or {}
    if not isinstance(value, dict):
        raise SubscriptionError("target must be an object.")
    if target_type == AgentTargetType.WEBHOOK:
        return {"url": validate_webhook_url(value.get("url"))}
    if target_type == AgentTargetType.REPOSITORY_DISPATCH:
        event_type = str(value.get("event_type") or DEFAULT_EVENT_TYPE).strip()
        if not EVENT_TYPE_RE.match(event_type):
            raise SubscriptionError("target.event_type: up to 100 letters, digits, '.', ':', '_' or '-'.")
        return {"repository": _repository(workspace, value.get("repository")), "event_type": event_type}
    if target_type == AgentTargetType.WORKFLOW_DISPATCH:
        workflow = str(value.get("workflow") or "").strip()
        if workflow.startswith(".github/workflows/"):
            workflow = workflow[len(".github/workflows/") :]
        if not WORKFLOW_RE.match(workflow):
            raise SubscriptionError(
                "target.workflow must be the workflow file name (for example agent.yml) or its numeric id."
            )
        ref = str(value.get("ref") or "").strip()
        if ref and not REF_RE.match(ref):
            raise SubscriptionError("target.ref isn't a valid branch or tag name.")
        return {"repository": _repository(workspace, value.get("repository")), "workflow": workflow, "ref": ref}
    raise SubscriptionError(f"target_type must be one of: {', '.join(AgentTargetType.values)}.")


def save_subscription(
    project, data: Dict[str, Any], *, instance: Optional[IntegrationAgentSubscription] = None, user=None
):
    """Create or update a subscription from request data. Returns (subscription, new_secret or None).

    A webhook gets a generated secret when none is given; the plain secret is returned only here."""
    workspace = project.workspace
    sub = instance or IntegrationAgentSubscription(project=project, workspace_id=project.workspace_id)
    creating = instance is None

    if creating or "name" in data:
        name = str(data.get("name") or "").strip()
        if not name:
            raise SubscriptionError("name is required, for example 'Claude on failing checks'.")
        sub.name = name[:255]
    if creating or "events" in data:
        sub.events = clean_events(data.get("events"))
    if creating or "filters" in data:
        sub.filters = clean_filters(data.get("filters"), workspace)
    target_type = data.get("target_type", sub.target_type if not creating else None)
    if target_type not in AgentTargetType.values:
        raise SubscriptionError(f"target_type must be one of: {', '.join(AgentTargetType.values)}.")
    if creating or "target" in data or target_type != sub.target_type:
        sub.target = clean_target(target_type, data.get("target", sub.target), workspace)
    type_changed = target_type != sub.target_type
    sub.target_type = target_type
    if "enabled" in data:
        sub.enabled = bool(data["enabled"])

    new_secret = None
    if target_type == AgentTargetType.WEBHOOK:
        given = str(data.get("secret") or "").strip()
        if given:
            if len(given) < 16:
                raise SubscriptionError("secret must be at least 16 characters, or leave it empty to generate one.")
            new_secret = given
        elif creating or type_changed or data.get("rotate_secret") or not sub.secret:
            new_secret = secrets.token_hex(32)
        if new_secret:
            sub.secret = encrypt_secret(new_secret)
    else:
        sub.secret = ""
    if creating:
        sub.created_by = user if getattr(user, "is_authenticated", False) else None
    sub.save()
    return sub, new_secret


def serialize_subscription(sub: IntegrationAgentSubscription, *, secret: Optional[str] = None) -> Dict[str, Any]:
    data = {
        "id": str(sub.id),
        "project_id": str(sub.project_id),
        "name": sub.name,
        "events": list(sub.events or []),
        "filters": {key: (sub.filters or {}).get(key) for key in FILTER_KEYS},
        "target_type": sub.target_type,
        "target": dict(sub.target or {}),
        "has_secret": bool(sub.secret),
        "enabled": sub.enabled,
        "created_at": sub.created_at,
        "updated_at": sub.updated_at,
    }
    if secret:
        data["secret"] = secret
    return data


# --- matching ---------------------------------------------------------------------


def event_agent(issue, entity, agent=None):
    """The agent an event concerns: the event's own, the PR author's, or an agent assigned to the item."""
    if agent is not None:
        return agent
    if issue is None:
        return None
    if entity is not None:
        found = get_agent_for_login(issue.workspace_id, entity.author_login)
        if found is None:
            slug = (entity.data or {}).get("agent")
            if isinstance(slug, dict):
                slug = slug.get("slug")
            if slug:
                found = IntegrationAgent.objects.filter(
                    workspace_id=issue.workspace_id, slug=str(slug), is_active=True
                ).first()
        if found is not None:
            return found
    assignees = IssueAssignee.objects.filter(issue_id=issue.id).values_list("assignee_id", flat=True)
    return IntegrationAgent.objects.filter(
        workspace_id=issue.workspace_id, is_active=True, bot_user_id__in=assignees
    ).first()


def _labels(issue, entity) -> set:
    names = {
        name.lower()
        for name in IssueLabel.objects.filter(issue_id=issue.id, label__deleted_at__isnull=True).values_list(
            "label__name", flat=True
        )
        if name
    }
    if entity is not None:
        names |= {str(name).lower() for name in (entity.data or {}).get("labels") or [] if name}
    return names


def matches(sub: IntegrationAgentSubscription, event_name: str, issue, entity, agent) -> bool:
    if not sub.enabled or event_name not in (sub.events or []):
        return False
    filters = sub.filters or {}
    if entity is not None:
        repositories = filters.get("repositories") or []
        repo = (entity.repository.full_name if entity.repository_id else "").lower()
        if repositories and repo not in repositories:
            return False
        branches = filters.get("base_branches") or []
        if branches and (entity.data or {}).get("base_ref", "") not in branches:
            return False
    if filters.get("agent_only") or filters.get("agent_ids"):
        if agent is None:
            return False
        if filters.get("agent_ids") and str(agent.id) not in filters["agent_ids"]:
            return False
    labels = filters.get("labels") or []
    if labels and issue is not None and not (_labels(issue, entity) & set(labels)):
        return False
    return True


def matching_subscriptions(project_id, event_name: str, issue, entity, agent) -> List[IntegrationAgentSubscription]:
    subs = IntegrationAgentSubscription.objects.filter(project_id=project_id, enabled=True).order_by("created_at")
    return [sub for sub in subs if matches(sub, event_name, issue, entity, agent)]
