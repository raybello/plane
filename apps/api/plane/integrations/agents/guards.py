# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Loop guards for automatic agent dispatches (AGENT_PLAN C3).

Each pull request of a work item (or the work item itself, for events without a PR) has an
IntegrationAgentLoopCounter. An automatic dispatch is allowed when the counter is below the project's
max_dispatches and the cooldown since the last dispatch has passed. The first event over the cap
adds the needs-human label to the work item (creating the label if the project lacks it) and posts
one comment; later events are skipped quietly.

A person resets the counters by removing the label (noticed on the next event), re-running the agent
by hand (redispatch) or assigning the item to an agent again.
"""

import logging
from dataclasses import dataclass
from typing import Optional

from django.db import IntegrityError, transaction
from django.utils import timezone

from plane.db.models import IssueComment, IssueLabel, Label
from plane.integrations.bot import ensure_bot_project_member, get_or_create_github_bot
from plane.integrations.models import IntegrationAgentLoopCounter

logger = logging.getLogger("plane.integrations.agents")

ITEM_SCOPE = "item"
COMMENT_SOURCE = "plane_agent_guard"


def scope_key(entity) -> str:
    return f"pr:{entity.id}" if entity is not None else ITEM_SCOPE


@dataclass
class Decision:
    allowed: bool
    attempt: int = 0
    reason: str = ""
    capped_now: bool = False


def has_label(issue, name: str) -> bool:
    if not name:
        return False
    return IssueLabel.objects.filter(
        issue_id=issue.id, label__name__iexact=name, label__deleted_at__isnull=True
    ).exists()


def _counter(issue, entity) -> IntegrationAgentLoopCounter:
    key = scope_key(entity)
    counter = IntegrationAgentLoopCounter.objects.filter(issue_id=issue.id, scope_key=key).first()
    if counter is None:
        try:
            with transaction.atomic():
                counter = IntegrationAgentLoopCounter.objects.create(
                    workspace_id=issue.workspace_id,
                    project_id=issue.project_id,
                    issue_id=issue.id,
                    entity=entity,
                    scope_key=key,
                )
        except IntegrityError:
            counter = IntegrationAgentLoopCounter.objects.get(issue_id=issue.id, scope_key=key)
    return counter


def reset_counters(issue, *, entity=None) -> int:
    """Start counting again for the work item (every scope), or only for one PR when entity is given."""
    rows = IntegrationAgentLoopCounter.objects.filter(issue_id=issue.id)
    if entity is not None:
        rows = rows.filter(scope_key=scope_key(entity))
    return rows.update(attempts=0, capped_at=None, last_dispatched_at=None, reset_at=timezone.now())


def check_and_count(trigger_settings, issue, entity, event_name: str, *, now=None) -> Decision:
    """Decide whether an automatic dispatch may go out now, and count it when it may."""
    now = now or timezone.now()
    counter = _counter(issue, entity)
    label = trigger_settings.needs_human_label
    with transaction.atomic():
        counter = IntegrationAgentLoopCounter.objects.select_for_update().get(pk=counter.pk)
        if counter.capped_at is not None and not has_label(issue, label):
            # A person removed the needs-human label: that is the signal to try again.
            counter.attempts = 0
            counter.capped_at = None
            counter.last_dispatched_at = None
            counter.reset_at = now
        limit = trigger_settings.max_dispatches
        if counter.attempts >= limit:
            capped_now = counter.capped_at is None
            if capped_now:
                counter.capped_at = now
            counter.save()
            return Decision(
                allowed=False,
                attempt=counter.attempts,
                capped_now=capped_now,
                reason=(
                    f"Loop guard: {limit} automatic dispatch(es) already sent. Remove the '{label}' label "
                    "or re-run the agent to continue."
                ),
            )
        cooldown = trigger_settings.cooldown_seconds
        if cooldown and counter.last_dispatched_at is not None:
            elapsed = (now - counter.last_dispatched_at).total_seconds()
            if elapsed < cooldown:
                counter.save()
                return Decision(
                    allowed=False,
                    attempt=counter.attempts,
                    reason=f"Cooldown: the last dispatch was {int(elapsed)}s ago (cooldown {cooldown}s).",
                )
        counter.attempts += 1
        counter.last_dispatched_at = now
        counter.last_event = event_name
        counter.save()
        return Decision(allowed=True, attempt=counter.attempts)


def _pr_label(entity) -> str:
    if entity is None:
        return "this work item"
    repo = entity.repository.full_name if entity.repository_id else ""
    return f"{repo}#{entity.number}" if repo else f"#{entity.number}"


def add_label(issue, name: str) -> bool:
    """Add label `name` to the work item, creating it in the project if needed. True when added."""
    label = Label.objects.filter(project_id=issue.project_id, name__iexact=name, deleted_at__isnull=True).first()
    if label is None:
        label = Label.objects.create(
            project_id=issue.project_id, workspace_id=issue.workspace_id, name=name, color="#e5484d"
        )
    if IssueLabel.objects.filter(issue_id=issue.id, label=label, deleted_at__isnull=True).exists():
        return False
    IssueLabel.objects.create(
        issue_id=issue.id, label=label, project_id=issue.project_id, workspace_id=issue.workspace_id
    )
    return True


def remove_label(issue, name: str) -> int:
    if not name:
        return 0
    rows = IssueLabel.objects.filter(issue_id=issue.id, label__name__iexact=name, deleted_at__isnull=True)
    count = rows.count()
    if count:
        rows.delete()  # Plane's soft-delete queryset; returns an int rather than Django's tuple
    return count


def apply_cap(trigger_settings, issue, entity, event_name: str) -> Optional[IssueComment]:
    """The cap was just reached: label the work item and post one comment as the GitHub bot."""
    label = trigger_settings.needs_human_label
    try:
        add_label(issue, label)
    except Exception:  # noqa: BLE001 - the comment still tells people what happened
        logger.exception("could not add the needs-human label", extra={"issue_id": str(issue.id)})
    bot = get_or_create_github_bot(issue.workspace)
    ensure_bot_project_member(issue.project, bot)
    limit = trigger_settings.max_dispatches
    html = (
        f"<p>Agent dispatches are paused for {_pr_label(entity)}: {limit} automatic run(s) already went out "
        f"(last event: <code>{event_name}</code>), so this needs a person. "
        f"Remove the <strong>{label}</strong> label or use <em>Re-run agent</em> to start again.</p>"
    )
    comment = IssueComment(
        issue_id=issue.id,
        project_id=issue.project_id,
        workspace_id=issue.workspace_id,
        comment_html=html,
        actor=bot,
        external_source=COMMENT_SOURCE,
        external_id=f"{scope_key(entity)}:{timezone.now().isoformat()}",
    )
    comment.save(created_by_id=bot.id)
    return comment
