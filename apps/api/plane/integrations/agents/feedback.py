# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Emit the feedback events agents subscribe to (AGENT_PLAN C1) from the GitHub handlers.

- checks.failed: a PR's combined checks turn to failure (once per head commit; a re-run that passes and
  fails again counts as a new failure). Registered after the checks refresh in github/checks.py.
- review.changes_requested / review.comment: a review is submitted with that state. Reviews by the PR's
  author and by registered agents don't count, so an agent answering a thread doesn't wake itself.
- pr.merge_conflict: GitHub reports mergeable=false for an open PR (once per head commit), whichever
  code path stored the PR.
- work_item.commented: a person (not a bot or agent) comments on a work item in a project with agent
  triggers enabled.

Each PR event is emitted once per work item linked to the PR. Markers in ExternalEntity.data
["agent_events"] remember what was already announced, so redelivered webhooks don't fire twice.
"""

import logging
from typing import Any, Dict, List

from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from plane.db.models import IssueComment
from plane.integrations.agents import events
from plane.integrations.agents.identity import get_agent_for_login
from plane.integrations.constants import EntityKind, Provider
from plane.integrations.events.registry import EventContext, on
from plane.integrations.github.markup import html_to_markdown
from plane.integrations.github.pull_requests import repository_for, upsert_pull_request
from plane.integrations.linking.service import active_links
from plane.integrations.models import ExternalEntity, IntegrationAgentTriggerSettings

logger = logging.getLogger("plane.integrations.agents")

MARKERS = "agent_events"
MAX_REVIEW_IDS = 50
OPEN_STATES = ("open", "draft")


def _pr_info(entity) -> Dict[str, Any]:
    data = entity.data or {}
    return {
        "entity_id": str(entity.id),
        "repository": entity.repository.full_name if entity.repository_id else None,
        "number": entity.number,
        "head_ref": data.get("head_ref", ""),
        "base_ref": data.get("base_ref", ""),
    }


def emit_for_links(name: str, entity, data: Dict[str, Any]) -> int:
    """One event per work item linked to the PR."""
    sent = 0
    for link in active_links(entity):
        events.emit(name, workspace_id=link.issue.workspace_id, issue=link.issue, link=link, data=dict(data))
        sent += 1
    return sent


def _update_markers(entity_id, update) -> Any:
    """Lock the entity, let update(markers) change the markers dict, and save it. Returns update's result."""
    with transaction.atomic():
        entity = ExternalEntity.objects.select_for_update().filter(pk=entity_id).first()
        if entity is None:
            return None
        data = dict(entity.data or {})
        markers = dict(data.get(MARKERS) or {})
        result = update(markers)
        data[MARKERS] = markers
        ExternalEntity.objects.filter(pk=entity_id).update(data=data)
    return result


# --- checks.failed --------------------------------------------------------------------------


def check_transition(entity) -> int:
    """Emit checks.failed when the stored checks of the PR just turned to failure."""
    checks = (entity.data or {}).get("checks") or {}
    sha = checks.get("sha") or (entity.data or {}).get("head_sha", "")
    failing = checks.get("state") == "failure"

    def update(markers):
        if failing:
            if markers.get("checks_failed_sha") == sha:
                return False
            markers["checks_failed_sha"] = sha
            return True
        markers.pop("checks_failed_sha", None)
        return False

    if not failing and not ((entity.data or {}).get(MARKERS) or {}).get("checks_failed_sha"):
        return 0
    if not _update_markers(entity.id, update):
        return 0
    failed = [
        {"name": item.get("name"), "url": item.get("url")}
        for item in checks.get("items") or []
        if item.get("state") == "failure"
    ]
    return emit_for_links(events.CHECKS_FAILED, entity, {**_pr_info(entity), "sha": sha, "failed": failed})


def _check_transitions(ctx: EventContext, sha: str) -> int:
    repository = repository_for(ctx)
    if repository is None or not sha:
        return 0
    entities = (
        ExternalEntity.objects.filter(repository=repository, kind=EntityKind.PULL_REQUEST, data__head_sha=sha)
        .exclude(state__in=["merged", "closed"])
        .select_related("repository")
    )
    return sum(check_transition(entity) for entity in entities)


@on(Provider.GITHUB, "check_run")
@on(Provider.GITHUB_ENTERPRISE, "check_run")
def agent_check_run(ctx: EventContext):
    if ctx.installation is None:
        return "unlinked"
    return {"agent_events": _check_transitions(ctx, (ctx.payload.get("check_run") or {}).get("head_sha", ""))}


@on(Provider.GITHUB, "check_suite")
@on(Provider.GITHUB_ENTERPRISE, "check_suite")
def agent_check_suite(ctx: EventContext):
    if ctx.installation is None:
        return "unlinked"
    return {"agent_events": _check_transitions(ctx, (ctx.payload.get("check_suite") or {}).get("head_sha", ""))}


@on(Provider.GITHUB, "status")
@on(Provider.GITHUB_ENTERPRISE, "status")
def agent_status(ctx: EventContext):
    if ctx.installation is None:
        return "unlinked"
    return {"agent_events": _check_transitions(ctx, ctx.payload.get("sha", ""))}


# --- reviews --------------------------------------------------------------------------------

REVIEW_EVENTS = {"CHANGES_REQUESTED": events.REVIEW_CHANGES_REQUESTED, "COMMENTED": events.REVIEW_COMMENT}


@on(Provider.GITHUB, "pull_request_review", "submitted")
@on(Provider.GITHUB_ENTERPRISE, "pull_request_review", "submitted")
def agent_review_submitted(ctx: EventContext):
    if ctx.installation is None or ctx.installation.suspended_at:
        return "unlinked"
    review = ctx.payload.get("review") or {}
    name = REVIEW_EVENTS.get((review.get("state") or "").upper())
    if name is None:
        return "ignored"
    pr = ctx.payload.get("pull_request") or {}
    repository = repository_for(ctx)
    if repository is None or not pr:
        return "no-repository"
    login = ((review.get("user") or {}).get("login") or "").lower()
    author = ((pr.get("user") or {}).get("login") or "").lower()
    if login and (login == author or get_agent_for_login(ctx.installation.workspace_id, login) is not None):
        return "own-review"
    entity = (
        ExternalEntity.objects.filter(repository=repository, kind=EntityKind.PULL_REQUEST, number=pr.get("number"))
        .select_related("repository")
        .first()
    )
    if entity is None:
        entity, _ = upsert_pull_request(repository, pr)
    review_id = review.get("id")

    def update(markers):
        seen: List = list(markers.get("review_ids") or [])
        if review_id in seen:
            return False
        markers["review_ids"] = [*seen, review_id][-MAX_REVIEW_IDS:]
        return True

    if review_id is not None and not _update_markers(entity.id, update):
        return "duplicate"
    data = {
        **_pr_info(entity),
        "review_id": review_id,
        "state": (review.get("state") or "").upper(),
        "author": (review.get("user") or {}).get("login"),
        "url": review.get("html_url"),
        "body": review.get("body") or "",
    }
    return {"agent_events": emit_for_links(name, entity, data)}


# --- pr.merge_conflict ----------------------------------------------------------------------


def conflict_transition(entity) -> int:
    data = entity.data or {}
    mergeable = data.get("mergeable")
    sha = data.get("head_sha", "")
    conflicting = mergeable is False and entity.state in OPEN_STATES
    marker = (data.get(MARKERS) or {}).get("conflict_sha")
    if conflicting and marker == sha:
        return 0
    if not conflicting and (mergeable is not True or not marker):
        return 0

    def update(markers):
        if conflicting:
            if markers.get("conflict_sha") == sha:
                return False
            markers["conflict_sha"] = sha
            return True
        markers.pop("conflict_sha", None)
        return False

    changed = _update_markers(entity.id, update)
    # Keep the caller's copy in step so a later save of entity.data doesn't drop the marker.
    markers = dict(data.get(MARKERS) or {})
    if conflicting:
        markers["conflict_sha"] = sha
    else:
        markers.pop("conflict_sha", None)
    data[MARKERS] = markers
    entity.data = data
    if not changed:
        return 0
    return emit_for_links(
        events.PR_MERGE_CONFLICT,
        entity,
        {**_pr_info(entity), "sha": sha, "mergeable_state": data.get("mergeable_state")},
    )


@receiver(post_save, sender=ExternalEntity, dispatch_uid="integrations_agent_merge_conflict")
def _entity_saved(sender, instance, created=False, raw=False, **kwargs):
    if raw or instance.kind != EntityKind.PULL_REQUEST:
        return
    try:
        conflict_transition(instance)
    except Exception:  # noqa: BLE001 - never break storing a PR
        logger.exception("could not check the merge state", extra={"entity": str(instance.id)})


# --- work_item.commented --------------------------------------------------------------------


@receiver(post_save, sender=IssueComment, dispatch_uid="integrations_agent_work_item_commented")
def _comment_saved(sender, instance, created=False, raw=False, **kwargs):
    if raw or not created or instance.deleted_at is not None:
        return
    try:
        emit_comment(instance)
    except Exception:  # noqa: BLE001 - never break saving a comment
        logger.exception("could not emit work_item.commented", extra={"comment": str(instance.id)})


def emit_comment(comment) -> bool:
    if not IntegrationAgentTriggerSettings.objects.filter(project_id=comment.project_id, enabled=True).exists():
        return False
    actor = comment.actor
    if actor is None or getattr(actor, "is_bot", False):
        return False  # bots and agents (including the guard's own comment) don't wake agents
    issue = comment.issue
    if issue is None or issue.deleted_at is not None:
        return False
    text = html_to_markdown(comment.comment_html or "") or (comment.comment_stripped or "")
    events.emit(
        events.WORK_ITEM_COMMENTED,
        workspace_id=issue.workspace_id,
        issue=issue,
        data={
            "comment_id": str(comment.id),
            "author": actor.display_name,
            "created_at": comment.created_at.isoformat() if comment.created_at else None,
            "text": text,
        },
    )
    return True
