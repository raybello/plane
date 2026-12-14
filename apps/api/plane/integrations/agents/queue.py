# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Agent work queue (D4).

A work item is queued for an agent when it is assigned to the agent's bot user, or when it carries
the agent-ready label (setting agent_ready_label, "agent:ready" by default). Each new assignment
emits work_item.assigned_to_agent exactly once; IntegrationAgentAssignment rows remember what was
already announced.

Plane saves assignees and labels with bulk_create (no signals), but always saves the work item
around them, so any save of a work item, assignee or label schedules one debounced reconcile()
for that work item. reconcile() compares the current assignees and labels with the open rows.
"""

import logging
from typing import Iterable, List, Optional

from celery import shared_task
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils import timezone

from plane.db.models import Issue, IssueAssignee, IssueLabel
from plane.integrations.agents import events
from plane.integrations.constants import AgentAssignmentReason, EntityKind
from plane.integrations.models import IntegrationAgent, IntegrationAgentAssignment, WorkItemExternalLink
from plane.integrations.preferences import get_settings

logger = logging.getLogger("plane.integrations.agents")

DEBOUNCE_SECONDS = 3
CLOSED_STATE_GROUPS = ("completed", "cancelled")


def _agent_ready_label(workspace_id) -> str:
    values = get_settings(workspace_id)
    if not values.get("agent_ready_label_enabled", True):
        return ""
    return str(values.get("agent_ready_label") or "").strip()


def desired_assignments(issue) -> dict:
    """{agent_id or None: reason} for what the work item should be queued for right now."""
    assignee_ids = IssueAssignee.objects.filter(issue_id=issue.id).values_list("assignee_id", flat=True)
    agents = IntegrationAgent.objects.filter(
        workspace_id=issue.workspace_id, is_active=True, bot_user_id__in=assignee_ids
    ).values_list("id", flat=True)
    desired = {agent_id: AgentAssignmentReason.ASSIGNEE for agent_id in agents}
    if not desired:
        label = _agent_ready_label(issue.workspace_id)
        if (
            label
            and IssueLabel.objects.filter(
                issue_id=issue.id, label__name__iexact=label, label__deleted_at__isnull=True
            ).exists()
        ):
            desired[None] = AgentAssignmentReason.LABEL
    return desired


def reconcile(issue_id) -> List[IntegrationAgentAssignment]:
    """Open rows for new assignments (emitting the event) and release rows that no longer apply.

    Returns the newly opened rows."""
    issue = Issue.objects.filter(pk=issue_id).select_related("project").first()
    open_rows = IntegrationAgentAssignment.objects.filter(issue_id=issue_id, released_at__isnull=True)
    if issue is None:
        open_rows.update(released_at=timezone.now())
        return []

    desired = desired_assignments(issue)
    created = []
    with transaction.atomic():
        current = {row.agent_id: row for row in open_rows.select_for_update()}
        stale = [row.pk for agent_id, row in current.items() if agent_id not in desired]
        if stale:
            IntegrationAgentAssignment.objects.filter(pk__in=stale).update(released_at=timezone.now())
        for agent_id, reason in desired.items():
            if agent_id in current:
                continue
            try:
                with transaction.atomic():
                    row = IntegrationAgentAssignment.objects.create(
                        workspace_id=issue.workspace_id,
                        project_id=issue.project_id,
                        issue=issue,
                        agent_id=agent_id,
                        reason=reason,
                    )
            except IntegrityError:
                # Another worker opened the same assignment first; it emits the event.
                continue
            created.append(row)
            agent = row.agent
            events.emit(
                events.WORK_ITEM_ASSIGNED_TO_AGENT,
                workspace_id=issue.workspace_id,
                issue=issue,
                agent=agent,
                data={
                    "assignment_id": str(row.id),
                    "reason": reason,
                    "agent": agent.slug if agent else None,
                    "work_item": f"{issue.project.identifier}-{issue.sequence_id}",
                    "project_id": str(issue.project_id),
                },
            )
    return created


@shared_task
def reconcile_agent_assignments(issue_id):
    reconcile(issue_id)


def _redis():
    from plane.settings.redis import redis_instance

    return redis_instance()


def schedule_reconcile(issue_id, workspace_id) -> None:
    """Queue a debounced reconcile() once the current transaction commits.

    Skipped for workspaces without active agents, unless the item is already queued (so removing
    the last agent or label still releases it)."""
    if not (
        IntegrationAgent.objects.filter(workspace_id=workspace_id, is_active=True).exists()
        or IntegrationAgentAssignment.objects.filter(issue_id=issue_id, released_at__isnull=True).exists()
    ):
        return

    def enqueue():
        try:
            if _redis().set(f"integrations:agent-queue:{issue_id}", "1", nx=True, ex=DEBOUNCE_SECONDS - 1):
                reconcile_agent_assignments.apply_async(args=[str(issue_id)], countdown=DEBOUNCE_SECONDS)
        except Exception:
            logger.exception("could not schedule the agent queue check", extra={"issue_id": str(issue_id)})

    transaction.on_commit(enqueue)


@receiver(post_save, sender=Issue, dispatch_uid="integrations_agent_queue_issue")
def _issue_saved(sender, instance, raw=False, **kwargs):
    if raw:
        return
    schedule_reconcile(instance.id, instance.workspace_id)


@receiver(post_save, sender=IssueAssignee, dispatch_uid="integrations_agent_queue_assignee")
@receiver(post_save, sender=IssueLabel, dispatch_uid="integrations_agent_queue_label")
def _issue_relation_saved(sender, instance, raw=False, **kwargs):
    if raw:
        return
    schedule_reconcile(instance.issue_id, instance.workspace_id)


# --- queue view -----------------------------------------------------------------


def _serialize_pull_request(link) -> dict:
    entity = link.entity
    data = entity.data or {}
    return {
        "link_id": str(link.id),
        "link_type": link.link_type,
        "repository": entity.repository.full_name if entity.repository_id else None,
        "number": entity.number,
        "title": entity.title,
        "url": entity.url,
        "state": entity.state,
        "draft": bool(data.get("draft", False)),
        "merged_at": data.get("merged_at"),
        "author_login": entity.author_login,
        "agent": data.get("agent") if isinstance(data.get("agent"), dict) else None,
        "checks": data.get("checks"),
        "reviews": data.get("reviews") or {},
        "updated_at": entity.external_updated_at or entity.updated_at,
    }


def serialize_agent_brief(agent) -> Optional[dict]:
    if agent is None:
        return None
    return {"id": str(agent.id), "name": agent.name, "slug": agent.slug, "bot_user_id": str(agent.bot_user_id)}


def build_queue(
    workspace_id,
    *,
    project_ids: Optional[Iterable] = None,
    agent_ids: Optional[Iterable] = None,
    include_unassigned: bool = True,
    include_closed: bool = False,
) -> List[dict]:
    """Open queue entries with their linked pull requests, newest first.

    project_ids limits the projects (None = all); agent_ids limits the agents (None = all), and
    include_unassigned adds items queued by label with no agent assignee."""
    rows = (
        IntegrationAgentAssignment.objects.filter(
            workspace_id=workspace_id,
            released_at__isnull=True,
            issue__in=Issue.issue_objects.filter(workspace_id=workspace_id),
        )
        .select_related("agent", "issue__state", "issue__project")
        .order_by("-created_at")
    )
    if project_ids is not None:
        rows = rows.filter(project_id__in=list(project_ids))
    agent_filter = Q(agent__isnull=False, agent__is_active=True)
    if agent_ids is not None:
        agent_filter &= Q(agent_id__in=list(agent_ids))
    rows = rows.filter(agent_filter | Q(agent__isnull=True) if include_unassigned else agent_filter)
    if not include_closed:
        rows = rows.exclude(issue__state__group__in=CLOSED_STATE_GROUPS)
    rows = list(rows)

    links = {}
    for link in (
        WorkItemExternalLink.objects.filter(
            issue_id__in=[row.issue_id for row in rows], is_skipped=False, entity__kind=EntityKind.PULL_REQUEST
        )
        .select_related("entity__repository")
        .order_by("created_at")
    ):
        links.setdefault(link.issue_id, []).append(_serialize_pull_request(link))

    queue = []
    for row in rows:
        issue = row.issue
        state = issue.state
        queue.append(
            {
                "assignment_id": str(row.id),
                "agent": serialize_agent_brief(row.agent),
                "reason": row.reason,
                "assigned_at": row.created_at,
                "work_item": {
                    "id": str(issue.id),
                    "identifier": f"{issue.project.identifier}-{issue.sequence_id}",
                    "name": issue.name,
                    "project_id": str(issue.project_id),
                    "priority": issue.priority,
                    "state": {"id": str(state.id), "name": state.name, "group": state.group} if state else None,
                },
                "pull_requests": links.get(issue.id, []),
            }
        )
    return queue
