# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Turn GitHub PR, review and check events into automation events.

Registered after the linking handler, so `ctx.shared["pull_request"]` holds
the up-to-date entity and its links are current.
"""

import logging
import re
from typing import List, Optional

from plane.integrations.agents.attribution import actor_for
from plane.integrations.automation.engine import STAGE, apply_event
from plane.integrations.constants import EntityKind, PREvent, Provider
from plane.integrations.events.registry import EventContext, on
from plane.integrations.github.client import GitHubClient
from plane.integrations.github.errors import GitHubError
from plane.integrations.github.linkback import sync_linkback
from plane.integrations.github.pull_requests import repository_for, upsert_pull_request
from plane.integrations.models import ExternalEntity
from plane.integrations.preferences import get_settings

logger = logging.getLogger("plane.integrations")

READY_STATES = {"clean", "has_hooks"}

PR_ACTION_EVENTS = {
    "reopened": PREvent.REOPENED,
    "ready_for_review": PREvent.READY_FOR_REVIEW,
    "converted_to_draft": PREvent.DRAFT_OPENED,
    "review_requested": PREvent.REVIEW_REQUESTED,
}


def event_for_state(entity: ExternalEntity) -> str:
    """The event matching where a PR is now (used when a link is added to an existing PR)."""
    if entity.state == "merged":
        return PREvent.MERGED
    if entity.state == "closed":
        return PREvent.CLOSED
    if entity.state == "draft":
        return PREvent.DRAFT_OPENED
    return entity.data.get("last_event") or PREvent.OPENED


def _bot(ctx: EventContext, entity: Optional[ExternalEntity] = None):
    """The actor for automation: an agent's PR moves items as the agent's bot user (D2), others as GitHub."""
    return actor_for(entity, ctx.installation.bot_user)


def check_ready_to_merge(ctx: EventContext, entity: ExternalEntity, client: Optional[GitHubClient] = None) -> bool:
    """Fetch the PR (mergeable_state isn't reliable in webhooks) and apply READY_TO_MERGE when it's clean."""
    if entity.state not in ("open",) or (entity.data.get("stage") or 0) >= STAGE[PREvent.READY_TO_MERGE]:
        return False
    client = client or GitHubClient.for_installation(ctx.installation)
    try:
        pr = client.get(f"/repos/{entity.repository.full_name}/pulls/{entity.number}")
    except GitHubError:
        logger.warning("Could not fetch PR for ready-to-merge check", exc_info=True)
        return False
    entity, _ = upsert_pull_request(entity.repository, pr)
    if pr.get("mergeable_state") in READY_STATES and not pr.get("draft"):
        if apply_event(entity, PREvent.READY_TO_MERGE, _bot(ctx, entity)):
            entity.refresh_from_db()
            sync_linkback(entity, client)
        return True
    return False


def externally_merged(ctx: EventContext, pr) -> bool:
    """A PR closed by an external merge queue counts as merged when it carries the configured label."""
    label = (get_settings(ctx.installation.workspace_id)["externally_merged_label"] or "").lower()
    names = {(item.get("name") or "").lower() for item in pr.get("labels") or []}
    return bool(label) and label in names


@on(Provider.GITHUB, "pull_request")
@on(Provider.GITHUB_ENTERPRISE, "pull_request")
def automate_pull_request(ctx: EventContext):
    entity = ctx.shared.get("pull_request")
    if entity is None or ctx.shared.get("stale"):
        return "skipped"
    action = ctx.action
    pr = ctx.payload.get("pull_request") or {}
    moved: List = []

    if action == "opened":
        moved += apply_event(entity, PREvent.DRAFT_OPENED if pr.get("draft") else PREvent.OPENED, _bot(ctx, entity))
    elif action == "closed":
        merged = bool(pr.get("merged")) or externally_merged(ctx, pr)
        if merged and entity.state != "merged":
            entity.state = "merged"
            entity.save(update_fields=["state", "updated_at"])
        moved += apply_event(entity, PREvent.MERGED if merged else PREvent.CLOSED, _bot(ctx, entity))
    elif action in PR_ACTION_EVENTS:
        moved += apply_event(entity, PR_ACTION_EVENTS[action], _bot(ctx, entity))

    # Links added by this event (e.g. an edited description) catch up with the PR's current stage.
    changes = ctx.shared.get("link_changes")
    if changes and changes.created and action not in ("opened", "closed"):
        moved += apply_event(entity, event_for_state(entity), _bot(ctx, entity), links=changes.created)
    return {"moved": moved}


@on(Provider.GITHUB, "pull_request")
@on(Provider.GITHUB_ENTERPRISE, "pull_request")
def finish_pull_request(ctx: EventContext):
    """Runs after linking and automation: refresh the linkback comment."""
    entity = ctx.shared.get("pull_request")
    if entity is None or ctx.shared.get("stale"):
        return "skipped"
    sync_linkback(entity, GitHubClient.for_installation(ctx.installation))
    return "linkback"


@on(Provider.GITHUB, "pull_request_review")
@on(Provider.GITHUB_ENTERPRISE, "pull_request_review")
def automate_review(ctx: EventContext):
    if ctx.installation is None or ctx.installation.suspended_at:
        return "unlinked"
    repository = repository_for(ctx)
    pr = ctx.payload.get("pull_request") or {}
    review = ctx.payload.get("review") or {}
    if repository is None or not pr:
        return "no-repository"
    entity, _ = upsert_pull_request(repository, pr)

    reviewer = review.get("user") or {}
    state = (review.get("state") or "").upper()
    if reviewer.get("login") and state:
        reviews = dict(entity.data.get("reviews") or {})
        if ctx.action == "dismissed":
            state = "DISMISSED"
        # A plain comment doesn't replace an earlier approval or change request.
        previous = reviews.get(reviewer["login"], {}).get("state")
        if not (state == "COMMENTED" and previous in ("APPROVED", "CHANGES_REQUESTED")):
            reviews[reviewer["login"]] = {
                "state": state,
                "avatar_url": reviewer.get("avatar_url", ""),
                "submitted_at": review.get("submitted_at"),
            }
        entity.data = {**entity.data, "reviews": reviews}
        ExternalEntity.objects.filter(pk=entity.pk).update(data=entity.data)

    if ctx.action != "submitted":
        return "recorded"
    moved = []
    if state == "APPROVED":
        moved += apply_event(entity, PREvent.APPROVED, _bot(ctx, entity))
        check_ready_to_merge(ctx, entity)
    elif state == "CHANGES_REQUESTED":
        moved += apply_event(entity, PREvent.CHANGES_REQUESTED, _bot(ctx, entity))
    if moved:
        entity.refresh_from_db()
        sync_linkback(entity, GitHubClient.for_installation(ctx.installation))
    return {"moved": moved}


def _entities_for_numbers(repository, numbers) -> List[ExternalEntity]:
    return list(ExternalEntity.objects.filter(repository=repository, kind=EntityKind.PULL_REQUEST, number__in=numbers))


@on(Provider.GITHUB, "check_suite", "completed")
@on(Provider.GITHUB_ENTERPRISE, "check_suite", "completed")
def automate_check_suite(ctx: EventContext):
    if ctx.installation is None:
        return "unlinked"
    repository = repository_for(ctx)
    suite = ctx.payload.get("check_suite") or {}
    numbers = [pr.get("number") for pr in suite.get("pull_requests") or [] if pr.get("number")]
    if repository is None or not numbers:
        return "no-prs"
    ready = [check_ready_to_merge(ctx, entity) for entity in _entities_for_numbers(repository, numbers)]
    return {"ready": sum(ready)}


@on(Provider.GITHUB, "status")
@on(Provider.GITHUB_ENTERPRISE, "status")
def automate_status(ctx: EventContext):
    if ctx.installation is None or ctx.payload.get("state") != "success":
        return "ignored"
    repository = repository_for(ctx)
    sha = ctx.payload.get("sha")
    if repository is None or not sha:
        return "no-repository"
    entities = ExternalEntity.objects.filter(
        repository=repository, kind=EntityKind.PULL_REQUEST, state="open", data__head_sha=sha
    )
    ready = [check_ready_to_merge(ctx, entity) for entity in entities]
    return {"ready": sum(ready)}


MERGE_QUEUE_REF = re.compile(r"/pr-(\d+)-[0-9a-f]+$")


@on(Provider.GITHUB, "merge_group")
@on(Provider.GITHUB_ENTERPRISE, "merge_group")
def automate_merge_group(ctx: EventContext):
    """GitHub merge queue: a queued PR is ready to merge; leaving the queue unmerged clears the flag.
    (The merge itself arrives as pull_request.closed with merged=true.)"""
    if ctx.installation is None:
        return "unlinked"
    repository = repository_for(ctx)
    group = ctx.payload.get("merge_group") or {}
    match = MERGE_QUEUE_REF.search(group.get("head_ref") or "")
    if repository is None or not match:
        return "ignored"
    entity = ExternalEntity.objects.filter(
        repository=repository, kind=EntityKind.PULL_REQUEST, number=int(match.group(1))
    ).first()
    if entity is None:
        return "unknown-pr"
    queued = ctx.action == "checks_requested"
    entity.data = {**entity.data, "in_merge_queue": queued}
    ExternalEntity.objects.filter(pk=entity.pk).update(data=entity.data)
    moved = apply_event(entity, PREvent.READY_TO_MERGE, _bot(ctx, entity)) if queued else []
    return {"queued": queued, "moved": moved}
