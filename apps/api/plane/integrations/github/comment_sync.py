# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Comment sync on synced GitHub issues.

GitHub -> Plane: a comment is posted as the mapped Plane user, or as the
GitHub bot with an "@login on GitHub" byline. Plane -> GitHub: posted with
the author's connected GitHub account when they have one, otherwise by the
App with the author's name. Each pair has a SyncRecord (external comment id
plus the last synced markdown and HTML hash), which also stops echoes.
"""

import logging
from typing import Any, Dict, Optional

from django.utils import timezone

from plane.db.models import IssueComment
from plane.integrations.constants import EntityKind, LinkType, Provider, SyncOrigin
from plane.integrations.events.registry import EventContext, on
from plane.integrations.github.client import GitHubClient
from plane.integrations.github.errors import GitHubError, GitHubNotFound
from plane.integrations.github.issue_sync import (
    INBOUND,
    OUTBOUND,
    field_map,
    login_resolver,
    mapping_for,
    user_resolver,
)
from plane.integrations.github.markup import html_hash, html_to_markdown, markdown_to_html
from plane.integrations.github.pull_requests import repository_for
from plane.integrations.models import ExternalEntity, IntegrationUserAccount, SyncRecord, WorkItemExternalLink
from plane.integrations.users import find_plane_user

logger = logging.getLogger("plane.integrations")

LINKBACK_MARK = "<!-- plane-linkback -->"
PLANE_MARK = "<!-- plane-comment -->"


def _synced_issue_for(entity: ExternalEntity):
    link = (
        WorkItemExternalLink.objects.filter(entity=entity, link_type=LinkType.SYNCED, is_skipped=False)
        .select_related("issue__project", "issue__workspace")
        .first()
    )
    return link.issue if link and link.issue.deleted_at is None else None


# --- GitHub -> Plane -------------------------------------------------------------------------


def upsert_plane_comment(issue, entity, repository, installation, comment: Dict[str, Any], client, record=None):
    """Create or update the Plane copy of a GitHub comment and its SyncRecord.

    The record stores the GitHub markdown and the hash of the Plane HTML, so the outbound
    sync sees nothing to send for it: the copy is never echoed back to GitHub."""
    body = comment.get("body") or ""
    author = comment.get("user") or {}
    plane_user = find_plane_user(
        issue.workspace_id,
        provider=installation.provider,
        host=installation.host,
        external_user_id=author.get("id"),
        login=author.get("login"),
    )
    html = markdown_to_html(
        client, body, repository.full_name, resolve_login=login_resolver(issue.workspace_id, installation)
    )
    if plane_user is None:
        html = f"<p><em>@{author.get('login', 'someone')} on GitHub</em></p>{html}"

    if record is None or record.comment_id is None:
        plane_comment = IssueComment(
            issue=issue,
            project_id=issue.project_id,
            workspace_id=issue.workspace_id,
            comment_html=html,
            actor=plane_user or installation.bot_user,
            external_source="github",
            external_id=str(comment["id"]),
        )
        plane_comment.save(created_by_id=(plane_user or installation.bot_user).id)
        record = SyncRecord.objects.create(
            workspace_id=issue.workspace_id,
            entity=entity,
            issue=issue,
            comment=plane_comment,
            external_comment_id=str(comment["id"]),
        )
    else:
        plane_comment = record.comment
        plane_comment.comment_html = html
        plane_comment.edited_at = timezone.now()
        plane_comment.save(update_fields=["comment_html", "comment_stripped", "edited_at", "updated_at"])
    record.snapshot = {"md": body, "html_hash": html_hash(plane_comment.comment_html)}
    record.last_synced_at = timezone.now()
    record.last_origin = SyncOrigin.EXTERNAL
    record.save(update_fields=["snapshot", "last_synced_at", "last_origin", "updated_at"])
    return plane_comment


def is_plane_comment(body: str) -> bool:
    """Comments Plane itself wrote on GitHub (linkbacks and comments sent from Plane)."""
    return LINKBACK_MARK in body or PLANE_MARK in body


def apply_github_comment(ctx: EventContext) -> str:
    gh_issue = ctx.payload.get("issue") or {}
    comment = ctx.payload.get("comment") or {}
    if gh_issue.get("pull_request") or not comment.get("id"):
        return "not-an-issue-comment"
    body = comment.get("body") or ""
    if LINKBACK_MARK in body:
        return "own-linkback"
    repository = repository_for(ctx)
    if repository is None:
        return "no-repository"
    entity = ExternalEntity.objects.filter(
        repository=repository, kind=EntityKind.ISSUE, external_id=str(gh_issue.get("node_id") or gh_issue.get("id"))
    ).first()
    issue = _synced_issue_for(entity) if entity else None
    if issue is None:
        return "not-synced"
    mapping = mapping_for(repository, issue.project_id, directions=INBOUND)
    if mapping is None or not field_map(mapping)["comments"]:
        return "comments-off"

    record = (
        SyncRecord.objects.filter(entity=entity, external_comment_id=str(comment["id"]))
        .select_related("comment")
        .first()
    )
    if ctx.action == "deleted":
        if record and record.comment_id:
            IssueComment.objects.filter(pk=record.comment_id).delete()
            record.delete()
        return "deleted"
    if record is not None and (record.snapshot or {}).get("md") == body:
        return "unchanged"  # includes the echo of a comment Plane posted
    if record is None and PLANE_MARK in body:
        return "own-comment"  # posted by Plane; its record is written right after the API call

    client = GitHubClient.for_installation(ctx.installation.external_installation_id)
    upsert_plane_comment(issue, entity, repository, ctx.installation, comment, client, record=record)
    return "synced"


@on(Provider.GITHUB, "issue_comment")
@on(Provider.GITHUB_ENTERPRISE, "issue_comment")
def handle_issue_comment(ctx: EventContext):
    if ctx.installation is None or ctx.installation.suspended_at:
        return "unlinked"
    return apply_github_comment(ctx)


# --- Plane -> GitHub ---------------------------------------------------------------------------


def _client_for_author(comment: IssueComment, host: str, installation_client: GitHubClient) -> GitHubClient:
    """Post as the author when their GitHub account is connected; otherwise as the App."""
    from plane.integrations.github.oauth import user_client

    account = IntegrationUserAccount.objects.filter(user_id=comment.actor_id, host=host).first()
    if account is None:
        return installation_client
    try:
        return user_client(account)
    except GitHubError:
        return installation_client


def sync_comment_outbound(comment_id, client: Optional[GitHubClient] = None) -> Dict[str, Any]:
    comment = IssueComment.all_objects.filter(pk=comment_id).select_related("issue__project").first()
    if comment is None or (
        comment.external_source == "github"
        and comment.deleted_at is None
        and not SyncRecord.objects.filter(comment=comment).exists()
    ):
        return {}
    link = (
        WorkItemExternalLink.objects.filter(
            issue_id=comment.issue_id, link_type=LinkType.SYNCED, is_skipped=False, entity__kind=EntityKind.ISSUE
        )
        .select_related("entity__repository__installation")
        .first()
    )
    if link is None:
        return {}
    entity = link.entity
    mapping = mapping_for(entity.repository, comment.issue.project_id, directions=OUTBOUND)
    if mapping is None or not field_map(mapping)["comments"]:
        return {}
    installation = entity.repository.installation
    repo = entity.repository.full_name
    client = client or GitHubClient.for_installation(installation.external_installation_id)
    record = SyncRecord.objects.filter(entity=entity, comment=comment).first()

    if comment.deleted_at is not None:
        if record and record.external_comment_id:
            try:
                client.delete(f"/repos/{repo}/issues/comments/{record.external_comment_id}")
            except GitHubNotFound:
                pass
            record.delete()
            return {"deleted": True}
        return {}

    current_hash = html_hash(comment.comment_html)
    if record is not None and (record.snapshot or {}).get("html_hash") == current_hash:
        return {}

    markdown = html_to_markdown(comment.comment_html, user_resolver(comment.workspace_id, installation.host))
    poster = _client_for_author(comment, installation.host, client)
    if poster is client:
        name = comment.actor.display_name if comment.actor_id else "Someone"
        markdown = f"**{name}** (via Plane):\n\n{markdown}"
    body = f"{markdown}\n\n{PLANE_MARK}"

    if record is None:
        created = poster.post(f"/repos/{repo}/issues/{entity.number}/comments", json={"body": body})
        record = SyncRecord.objects.create(
            workspace_id=comment.workspace_id,
            entity=entity,
            issue_id=comment.issue_id,
            comment=comment,
            external_comment_id=str(created["id"]),
        )
        result = {"created": True}
    else:
        try:
            poster.patch(f"/repos/{repo}/issues/comments/{record.external_comment_id}", json={"body": body})
        except GitHubNotFound:
            created = poster.post(f"/repos/{repo}/issues/{entity.number}/comments", json={"body": body})
            record.external_comment_id = str(created["id"])
        result = {"updated": True}
    record.snapshot = {"md": body, "html_hash": current_hash}
    record.last_synced_at = timezone.now()
    record.last_origin = SyncOrigin.PLANE
    record.save(update_fields=["snapshot", "last_synced_at", "last_origin", "external_comment_id", "updated_at"])
    return result
