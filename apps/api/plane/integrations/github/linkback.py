# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""The single comment Plane keeps on a PR (or GitHub issue) listing its linked work items.

It is created once and edited in place; its id lives in entity.data. The
body is fenced with HTML comment markers so the reference parser ignores it.
"""

import hashlib
import logging

from plane.integrations.constants import EntityKind
from plane.integrations.github.client import GitHubClient
from plane.integrations.github.errors import GitHubNotFound
from plane.integrations.linking.service import active_links
from plane.integrations.models import ExternalEntity
from plane.integrations.preferences import get_settings
from plane.integrations.workitems import work_item_key, work_item_url

logger = logging.getLogger("plane.integrations")

MAX_ITEMS = 50
MARK_OPEN = "<!-- plane-linkback -->"
MARK_CLOSE = "<!-- /plane-linkback -->"
TYPE_LABEL = {"closes": "closes", "contributes": "contributes to", "relates": "related", "synced": "synced"}


def _escape(text: str) -> str:
    return text.replace("|", "\\|").replace("<", "&lt;").replace(">", "&gt;").replace("\n", " ").strip()


def render_linkback(entity: ExternalEntity) -> str:
    links = list(active_links(entity)[: MAX_ITEMS + 1])
    lines = [MARK_OPEN]
    if not links:
        lines.append("**Plane** · No linked work items.")
    else:
        lines.append("**Plane** · Linked work items")
        lines.append("")
        for link in links[:MAX_ITEMS]:
            issue = link.issue
            # Secret projects (network 0) don't reveal titles on GitHub.
            title = "" if issue.project.network == 0 else f" {_escape(issue.name)[:120]}"
            state = f" · {issue.state.name}" if issue.state_id else ""
            kind = TYPE_LABEL.get(link.link_type, link.link_type)
            lines.append(f"- [{work_item_key(issue)}]({work_item_url(issue)}){title}{state} · {kind}")
        if len(links) > MAX_ITEMS:
            lines.append("- …")
    lines.append(MARK_CLOSE)
    return "\n".join(lines)


def sync_linkback(entity: ExternalEntity, client: GitHubClient) -> None:
    """Create or update the linkback comment. Only touches GitHub when the text changed."""
    is_commit = entity.kind == EntityKind.COMMIT
    if entity.repository is None or (not entity.number and not is_commit):
        return
    settings = get_settings(entity.workspace_id)
    comment_id = entity.data.get("linkback_comment_id")
    if not settings["linkback_enabled"]:
        return
    if comment_id is None and not active_links(entity).exists():
        return  # never post an empty comment

    body = render_linkback(entity)
    digest = hashlib.sha256(body.encode()).hexdigest()
    if comment_id and entity.data.get("linkback_hash") == digest:
        return

    repo = entity.repository.full_name
    # PRs and issues share the issue-comments API; commits have their own.
    edit_path = f"/repos/{repo}/comments/{{}}" if is_commit else f"/repos/{repo}/issues/comments/{{}}"
    create_path = (
        f"/repos/{repo}/commits/{entity.external_id}/comments"
        if is_commit
        else f"/repos/{repo}/issues/{entity.number}/comments"
    )
    if comment_id:
        try:
            client.patch(edit_path.format(comment_id), json={"body": body})
        except GitHubNotFound:
            comment_id = None  # deleted on GitHub: post a new one
    if not comment_id:
        comment_id = client.post(create_path, json={"body": body})["id"]

    ExternalEntity.objects.filter(pk=entity.pk).update(
        data={**entity.data, "linkback_comment_id": comment_id, "linkback_hash": digest}
    )
    entity.data = {**entity.data, "linkback_comment_id": comment_id, "linkback_hash": digest}
