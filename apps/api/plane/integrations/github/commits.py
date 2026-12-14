# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Commit linking from push events.

A commit message with a magic word ("Fixes SBX-1", "Refs SBX-2") links the
commit. Pushing it moves the work item to its started state; once it lands
on the repository's default branch (direct push, merge or squash merge) a
closing commit completes the item. Commits never move an item backwards.
"""

import logging
from typing import Any, Dict

from django.utils.dateparse import parse_datetime

from plane.integrations.agents.attribution import actor_for, with_attribution
from plane.integrations.automation.engine import apply_commit_event
from plane.integrations.constants import EntityKind, Provider
from plane.integrations.events.registry import EventContext, on
from plane.integrations.github.client import GitHubClient
from plane.integrations.github.errors import GitHubError
from plane.integrations.github.hosts import commit_url_for
from plane.integrations.github.linkback import sync_linkback
from plane.integrations.github.pull_requests import repository_for
from plane.integrations.linking.service import parser_for, reconcile_links
from plane.integrations.models import ExternalEntity
from plane.integrations.users import find_plane_user

logger = logging.getLogger("plane.integrations")

MAX_COMMITS = 250  # per push; GitHub sends at most 2048


def upsert_commit(repository, commit: Dict[str, Any], branch: str, on_default_branch: bool) -> ExternalEntity:
    sha = commit["id"]
    message = commit.get("message") or ""
    author = commit.get("author") or {}
    entity = ExternalEntity.objects.filter(
        provider=repository.installation.provider, repository=repository, kind=EntityKind.COMMIT, external_id=sha
    ).first()
    data = {
        **(entity.data if entity else {}),
        "message": message[:4000],
        "branch": (entity.data.get("branch") if entity and entity.data.get("branch") else branch),
        "author": {"name": author.get("name", ""), "login": author.get("username", "")},
        "timestamp": commit.get("timestamp"),
    }
    if on_default_branch:
        data["on_default_branch"] = True
    data = with_attribution(data, repository.workspace_id, login=author.get("username", ""), texts=[message])
    fields = {
        "workspace_id": repository.workspace_id,
        "title": message.split("\n", 1)[0][:500],
        "url": commit.get("url")
        or commit_url_for(
            repository.installation.host,
            repository.full_name,
            sha,
            web_base_url=repository.installation.resolved_web_base_url,
        ),
        "state": "default" if data.get("on_default_branch") else "pushed",
        "author_login": author.get("username", ""),
        "external_updated_at": parse_datetime(commit["timestamp"]) if commit.get("timestamp") else None,
        "data": data,
    }
    if entity is None:
        return ExternalEntity.objects.create(
            provider=repository.installation.provider,
            repository=repository,
            kind=EntityKind.COMMIT,
            external_id=sha,
            **fields,
        )
    for key, value in fields.items():
        setattr(entity, key, value)
    entity.save()
    return entity


@on(Provider.GITHUB, "push")
@on(Provider.GITHUB_ENTERPRISE, "push")
def handle_push(ctx: EventContext):
    installation = ctx.installation
    if installation is None or installation.suspended_at:
        return "unlinked"
    payload = ctx.payload
    ref = payload.get("ref") or ""
    if not ref.startswith("refs/heads/") or payload.get("deleted"):
        return "ignored"
    repository = repository_for(ctx)
    if repository is None:
        return "no-repository"
    branch = ref[len("refs/heads/") :]
    default_branch = (payload.get("repository") or {}).get("default_branch") or repository.default_branch
    on_default = branch == default_branch

    parser = parser_for(installation.workspace)
    client = None
    linked = moved = 0
    for commit in (payload.get("commits") or [])[:MAX_COMMITS]:
        # On other branches only new commits count; on the default branch, every commit that arrives
        # there (including ones first pushed elsewhere) completes its work items.
        if not commit.get("distinct", True) and not on_default:
            continue
        result = parser.parse_commit(commit.get("message") or "")
        known = ExternalEntity.objects.filter(
            repository=repository, kind=EntityKind.COMMIT, external_id=commit.get("id", "")
        ).exists()
        if not result.by_key() and not result.skipped and not known:
            continue  # nothing to link: don't store every commit
        entity = upsert_commit(repository, commit, branch, on_default)
        author = commit.get("author") or {}
        plane_author = find_plane_user(
            installation.workspace_id,
            provider=installation.provider,
            host=installation.host,
            login=author.get("username") or None,
        )
        changes = reconcile_links(entity, result, sources=("commit",), actor=installation.bot_user, author=plane_author)
        linked += len(changes.created)
        actor = actor_for(entity, installation.bot_user)
        moved += len(apply_commit_event(entity, on_default_branch=on_default, actor=actor))
        if changes.created:
            client = client or GitHubClient.for_installation(installation)
            try:
                sync_linkback(entity, client)
            except GitHubError:
                logger.warning("Commit linkback failed", exc_info=True)
    return {"linked": linked, "moved": moved, "default_branch": on_default}
