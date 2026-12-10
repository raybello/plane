# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Inbox notifications and outgoing webhook events for pull request activity.

Registered after linking, automation and the checks refresh, so the PR entity,
its links and its CI summary are current when these run.

Notifications are ordinary Plane `Notification` rows on a linked work item
(`entity_name="issue"`), so the web inbox lists, filters, snoozes and archives
them like any other. `data.issue_activity.field` is "github": the inbox renders
`new_value` as the action and `old_value` as the subject (see
`components/integrations/github/notifications.ts`). Each row carries a dedupe key
in `data.github.dedupe`, so redelivered or repeated events never notify twice.
"""

import logging
from typing import Iterable, List, Optional

from plane.db.models import IssueAssignee, IssueSubscriber, Notification, ProjectMember, User
from plane.integrations.constants import EntityKind, Provider
from plane.integrations.events.registry import EventContext, on
from plane.integrations.github.pull_requests import repository_for
from plane.integrations.linking.service import active_links
from plane.integrations.models import ExternalEntity
from plane.integrations.outgoing import emit_state_change
from plane.integrations.preferences import get_setting
from plane.integrations.users import find_plane_user

logger = logging.getLogger("plane.integrations")

SENDER = "in_app:integrations:github"

REVIEW_REQUESTED = "review_requested"
APPROVED = "approved"
CHANGES_REQUESTED = "changes_requested"
CHECKS_FAILED = "checks_failed"
MERGED = "merged"


def pr_label(entity: ExternalEntity) -> str:
    repo = entity.repository.full_name if entity.repository_id else ""
    return f"{repo}#{entity.number}" if repo else f"#{entity.number}"


def _plane_user(installation, account: Optional[dict]):
    account = account or {}
    if not account.get("login") and not account.get("id"):
        return None
    return find_plane_user(
        installation.workspace_id,
        provider=installation.provider,
        host=installation.host,
        external_user_id=account.get("id"),
        login=account.get("login"),
    )


def _member_project_ids(user, project_ids: Iterable) -> set:
    return set(
        ProjectMember.objects.filter(
            member=user, project_id__in=list(project_ids), is_active=True, deleted_at__isnull=True
        ).values_list("project_id", flat=True)
    )


def issue_for_user(entity: ExternalEntity, user):
    """The first linked work item the user can open (a member of its project)."""
    links = list(active_links(entity))
    allowed = _member_project_ids(user, {link.issue.project_id for link in links})
    for link in links:
        if link.issue.project_id in allowed:
            return link.issue
    return None


def _already_sent(user, workspace_id, dedupe: str) -> bool:
    return Notification.objects.filter(
        receiver=user, workspace_id=workspace_id, sender=SENDER, data__github__dedupe=dedupe
    ).exists()


def notify(
    entity: ExternalEntity,
    user,
    *,
    kind: str,
    action: str,
    dedupe: str,
    actor=None,
    actor_login: str = "",
    bot=None,
    issue=None,
) -> Optional[Notification]:
    """Create one inbox notification for `user` about `entity`, unless it was sent before.

    `action` reads after the sender's name ("approved your pull request"). When the GitHub
    actor has no Plane user, the notification comes from the GitHub bot and names them.
    """
    if user is None or user.is_bot or (actor is not None and actor.pk == user.pk):
        return None
    if not get_setting(entity.workspace_id, "pr_notifications"):
        return None
    issue = issue or issue_for_user(entity, user)
    if issue is None:
        return None
    if issue.project_id not in _member_project_ids(user, [issue.project_id]):
        return None
    if _already_sent(user, entity.workspace_id, dedupe):
        return None

    triggered_by = actor or bot
    if actor is None and actor_login:
        action = f"@{actor_login} {action}"
    subject = pr_label(entity)
    sender_name = (triggered_by.display_name or triggered_by.first_name) if triggered_by else "GitHub"
    title = f"{sender_name} {action} {subject}"
    return Notification.objects.create(
        workspace_id=entity.workspace_id,
        project_id=issue.project_id,
        receiver=user,
        triggered_by=triggered_by,
        sender=SENDER,
        entity_identifier=issue.id,
        entity_name="issue",
        title=title,
        message_stripped=f"{entity.title} ({entity.url})",
        data={
            "issue": {
                "id": str(issue.id),
                "name": issue.name,
                "identifier": issue.project.identifier,
                "sequence_id": issue.sequence_id,
                "state_name": issue.state.name if issue.state_id else "",
                "state_group": issue.state.group if issue.state_id else "",
            },
            "issue_activity": {
                "id": str(entity.id),
                "verb": "updated",
                "field": "github",
                "actor": str(triggered_by.id) if triggered_by else None,
                "new_value": action,
                "old_value": subject,
                "issue_comment": "",
                "old_identifier": None,
                "new_identifier": str(entity.id),
            },
            "github": {
                "kind": kind,
                "dedupe": dedupe,
                "pull_request": {
                    "id": str(entity.id),
                    "number": entity.number,
                    "title": entity.title,
                    "url": entity.url,
                    "repository": entity.repository.full_name if entity.repository_id else None,
                },
            },
        },
    )


def _fresh(entity: ExternalEntity) -> ExternalEntity:
    return ExternalEntity.objects.select_related("repository").get(pk=entity.pk)


def _author(ctx: EventContext, entity: ExternalEntity):
    author = entity.data.get("author") or {}
    return _plane_user(ctx.installation, {"login": author.get("login") or entity.author_login, "id": author.get("id")})


def notify_review_requested(ctx: EventContext, entity: ExternalEntity) -> int:
    reviewer = ctx.payload.get("requested_reviewer") or {}
    user = _plane_user(ctx.installation, reviewer)
    if user is None:
        return 0  # team requests and unmapped reviewers have no Plane inbox
    login = reviewer.get("login", "")
    # A re-request after the reviewer reviewed is a new request; a redelivery is not.
    last_review = (entity.data.get("reviews") or {}).get(login, {}).get("submitted_at") or ""
    sender = ctx.payload.get("sender") or {}
    created = notify(
        entity,
        user,
        kind=REVIEW_REQUESTED,
        action="requested your review on",
        dedupe=f"{REVIEW_REQUESTED}:{entity.id}:{login.lower()}:{last_review}",
        actor=_plane_user(ctx.installation, sender),
        actor_login=sender.get("login", ""),
        bot=ctx.installation.bot_user,
    )
    return int(created is not None)


def notify_merged(ctx: EventContext, entity: ExternalEntity) -> int:
    """Assignees and subscribers of every linked work item hear about the merge (once per item)."""
    links = list(active_links(entity))
    if not links:
        return 0
    sender = ctx.payload.get("sender") or {}
    merged_by = (ctx.payload.get("pull_request") or {}).get("merged_by") or sender
    actor = _plane_user(ctx.installation, merged_by)
    sent = 0
    for link in links:
        issue = link.issue
        receivers = set(
            IssueAssignee.objects.filter(issue=issue, deleted_at__isnull=True).values_list("assignee_id", flat=True)
        ) | set(
            IssueSubscriber.objects.filter(issue=issue, deleted_at__isnull=True).values_list("subscriber_id", flat=True)
        )
        if not receivers:
            continue
        for user in User.objects.filter(pk__in=receivers, is_active=True):
            created = notify(
                entity,
                user,
                kind=MERGED,
                action="merged pull request",
                dedupe=f"{MERGED}:{entity.id}:{issue.id}",
                actor=actor,
                actor_login=merged_by.get("login", ""),
                bot=ctx.installation.bot_user,
                issue=issue,
            )
            sent += int(created is not None)
    return sent


@on(Provider.GITHUB, "pull_request")
@on(Provider.GITHUB_ENTERPRISE, "pull_request")
def pull_request_activity(ctx: EventContext):
    entity = ctx.shared.get("pull_request")
    if entity is None or ctx.shared.get("stale"):
        return "skipped"
    entity = _fresh(entity)
    sender = _plane_user(ctx.installation, ctx.payload.get("sender")) or ctx.installation.bot_user
    result = {"webhooks": emit_state_change(entity, ctx.shared.get("previous_state"), actor=sender)}
    if ctx.action == "review_requested":
        result["notified"] = notify_review_requested(ctx, entity)
    elif ctx.action == "closed" and entity.state == "merged":
        result["notified"] = notify_merged(ctx, entity)
    return result


@on(Provider.GITHUB, "pull_request_review", "submitted")
@on(Provider.GITHUB_ENTERPRISE, "pull_request_review", "submitted")
def review_submitted(ctx: EventContext):
    if ctx.installation is None or ctx.installation.suspended_at:
        return "unlinked"
    review = ctx.payload.get("review") or {}
    state = (review.get("state") or "").upper()
    if state not in ("APPROVED", "CHANGES_REQUESTED"):
        return "ignored"
    repository = repository_for(ctx)
    pr = ctx.payload.get("pull_request") or {}
    if repository is None or not pr:
        return "no-repository"
    # The review automation handler stored the PR already.
    entity = (
        ExternalEntity.objects.filter(repository=repository, kind=EntityKind.PULL_REQUEST, number=pr.get("number"))
        .select_related("repository")
        .first()
    )
    if entity is None:
        return "unknown-pr"
    reviewer = review.get("user") or {}
    kind = APPROVED if state == "APPROVED" else CHANGES_REQUESTED
    review_key = review.get("id") or review.get("submitted_at")
    created = notify(
        entity,
        _author(ctx, entity),
        kind=kind,
        action="approved your pull request" if kind == APPROVED else "requested changes on your pull request",
        dedupe=f"{kind}:{entity.id}:{(reviewer.get('login') or '').lower()}:{review_key}",
        actor=_plane_user(ctx.installation, reviewer),
        actor_login=reviewer.get("login", ""),
        bot=ctx.installation.bot_user,
    )
    return {"notified": int(created is not None)}


def notify_failing_checks(ctx: EventContext, sha: str) -> int:
    repository = repository_for(ctx)
    if repository is None or not sha:
        return 0
    entities: List[ExternalEntity] = list(
        ExternalEntity.objects.filter(
            repository=repository, kind=EntityKind.PULL_REQUEST, data__head_sha=sha, data__checks__state="failure"
        )
        .exclude(state__in=["merged", "closed"])
        .select_related("repository")
    )
    sent = 0
    for entity in entities:
        created = notify(
            entity,
            _author(ctx, entity),
            kind=CHECKS_FAILED,
            action="reports failing checks on your pull request",
            dedupe=f"{CHECKS_FAILED}:{entity.id}:{sha}",
            bot=ctx.installation.bot_user,
        )
        sent += int(created is not None)
    return sent


@on(Provider.GITHUB, "check_run")
@on(Provider.GITHUB_ENTERPRISE, "check_run")
def check_run_failed(ctx: EventContext):
    if ctx.installation is None:
        return "unlinked"
    return {"notified": notify_failing_checks(ctx, (ctx.payload.get("check_run") or {}).get("head_sha", ""))}


@on(Provider.GITHUB, "check_suite")
@on(Provider.GITHUB_ENTERPRISE, "check_suite")
def check_suite_failed(ctx: EventContext):
    if ctx.installation is None:
        return "unlinked"
    return {"notified": notify_failing_checks(ctx, (ctx.payload.get("check_suite") or {}).get("head_sha", ""))}


@on(Provider.GITHUB, "status")
@on(Provider.GITHUB_ENTERPRISE, "status")
def status_failed(ctx: EventContext):
    if ctx.installation is None:
        return "unlinked"
    return {"notified": notify_failing_checks(ctx, ctx.payload.get("sha", ""))}
