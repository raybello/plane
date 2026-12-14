# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Pull request and branch webhooks: keep entities current and links in step with the PR text."""

import logging
from typing import Any, Dict, Optional, Tuple

from django.utils.dateparse import parse_datetime

from plane.integrations.agents.attribution import attribute_entity, with_attribution
from plane.integrations.constants import EntityKind, Provider
from plane.integrations.events.registry import EventContext, on
from plane.integrations.github.client import GitHubClient
from plane.integrations.github.hosts import branch_url_for, pr_url_for
from plane.integrations.github.installations import upsert_repository
from plane.integrations.linking.service import LinkChanges, parser_for, reconcile_links
from plane.integrations.models import ExternalEntity, IntegrationRepository
from plane.integrations.users import find_plane_user

logger = logging.getLogger("plane.integrations")

PR_LINK_SOURCES = ("branch", "title", "body")


def pr_state(pr: Dict[str, Any]) -> str:
    if pr.get("merged") or pr.get("merged_at"):
        return "merged"
    if pr.get("state") == "closed":
        return "closed"
    if pr.get("draft"):
        return "draft"
    return "open"


def _pr_data(pr: Dict[str, Any], previous: Dict[str, Any]) -> Dict[str, Any]:
    user = pr.get("user") or {}
    data = {
        **previous,
        "head_ref": (pr.get("head") or {}).get("ref", ""),
        "head_sha": (pr.get("head") or {}).get("sha", ""),
        "base_ref": (pr.get("base") or {}).get("ref", ""),
        "draft": bool(pr.get("draft")),
        "merged": bool(pr.get("merged") or pr.get("merged_at")),
        "merged_at": pr.get("merged_at"),
        "closed_at": pr.get("closed_at"),
        "created_at": pr.get("created_at"),
        "author": {"login": user.get("login", ""), "id": user.get("id"), "avatar_url": user.get("avatar_url", "")},
        "labels": [label.get("name") for label in pr.get("labels") or []],
        "requested_reviewers": [r.get("login") for r in pr.get("requested_reviewers") or []],
        "requested_teams": [t.get("slug") for t in pr.get("requested_teams") or []],
    }
    # A new head commit makes the previous CI results and merge state stale.
    if previous.get("head_sha") and previous.get("head_sha") != data["head_sha"]:
        data.pop("checks", None)
        data.pop("mergeable_state", None)
    # Counts are only present on full PR payloads; keep the last known values otherwise.
    for key in ("additions", "deletions", "changed_files", "commits", "mergeable_state", "mergeable"):
        if key in pr:
            data[key] = pr[key]
    return data


def repository_for(ctx: EventContext) -> Optional[IntegrationRepository]:
    repo = ctx.payload.get("repository") or {}
    if ctx.installation is None or not repo.get("id"):
        return None
    repository = IntegrationRepository.objects.filter(
        installation=ctx.installation, external_repo_id=repo["id"]
    ).first()
    if repository is None or repository.removed_at is not None:
        repository = upsert_repository(ctx.installation, repo)
    return repository


def _attributed(repository: IntegrationRepository, pr: Dict[str, Any], data: Dict[str, Any]) -> Dict[str, Any]:
    """D2: which agent opened the PR (author login, Plane-Agent or Co-authored-by trailer in the body)."""
    login = (pr.get("user") or {}).get("login", "")
    return with_attribution(data, repository.workspace_id, login=login, texts=[pr.get("body") or ""])


def upsert_pull_request(repository: IntegrationRepository, pr: Dict[str, Any]) -> Tuple[ExternalEntity, bool]:
    """Store the PR. Returns (entity, is_current); is_current is False for an event older than what we have."""
    provider = repository.installation.provider
    entity = ExternalEntity.objects.filter(
        provider=provider,
        repository=repository,
        kind=EntityKind.PULL_REQUEST,
        external_id=str(pr.get("node_id") or pr["id"]),
    ).first()
    updated_at = parse_datetime(pr["updated_at"]) if pr.get("updated_at") else None
    if entity is not None and entity.external_updated_at and updated_at and updated_at < entity.external_updated_at:
        return entity, False  # an older event arrived late
    fields = {
        "workspace_id": repository.workspace_id,
        "number": pr["number"],
        "title": pr.get("title") or "",
        "url": pr.get("html_url")
        or pr_url_for(
            repository.installation.host,
            repository.full_name,
            pr["number"],
            web_base_url=repository.installation.resolved_web_base_url,
        ),
        "state": pr_state(pr),
        "author_login": (pr.get("user") or {}).get("login", ""),
        "external_updated_at": updated_at,
    }
    if entity is None:
        entity = ExternalEntity.objects.create(
            provider=provider,
            repository=repository,
            kind=EntityKind.PULL_REQUEST,
            external_id=str(pr.get("node_id") or pr["id"]),
            data=_attributed(repository, pr, _pr_data(pr, {})),
            **fields,
        )
        return entity, True
    previous_state = entity.state
    for key, value in fields.items():
        setattr(entity, key, value)
    entity.data = _attributed(repository, pr, _pr_data(pr, entity.data))
    entity.save()
    entity.previous_state = previous_state  # read by the outgoing webhook events
    return entity, True


def upsert_branch(repository: IntegrationRepository, ref: str, *, author_login: str = "") -> ExternalEntity:
    installation = repository.installation
    defaults = {
        "workspace_id": repository.workspace_id,
        "title": ref,
        "url": f"{repository.html_url}/tree/{ref}"
        if repository.html_url
        else branch_url_for(
            installation.host,
            repository.full_name,
            ref,
            web_base_url=installation.resolved_web_base_url,
        ),
        "state": "active",
    }
    if author_login:
        defaults["author_login"] = author_login
    entity, _ = ExternalEntity.objects.update_or_create(
        provider=installation.provider,
        repository=repository,
        kind=EntityKind.BRANCH,
        external_id=ref,
        defaults=defaults,
    )
    if author_login:
        attribute_entity(entity, login=author_login)
    return entity


def link_pull_request(ctx: EventContext, entity: ExternalEntity, pr: Dict[str, Any]) -> LinkChanges:
    installation = ctx.installation
    parser = parser_for(installation.workspace)
    result = parser.parse_pull_request(
        branch=(pr.get("head") or {}).get("ref", ""), title=pr.get("title") or "", body=pr.get("body") or ""
    )
    user = pr.get("user") or {}
    author = find_plane_user(
        installation.workspace_id,
        provider=installation.provider,
        host=installation.host,
        external_user_id=user.get("id"),
        login=user.get("login"),
    )
    changes = reconcile_links(entity, result, sources=PR_LINK_SOURCES, actor=installation.bot_user, author=author)
    # Remember unresolved "KEY-NEW" requests for the AI/auto-create step.
    if result.new_items:
        entity.data = {**entity.data, "new_item_requests": result.new_items}
        ExternalEntity.objects.filter(pk=entity.pk).update(data=entity.data)
    return changes


def installation_client(ctx: EventContext) -> GitHubClient:
    return GitHubClient.for_installation(ctx.installation)


@on(Provider.GITHUB, "pull_request")
@on(Provider.GITHUB_ENTERPRISE, "pull_request")
def handle_pull_request(ctx: EventContext):
    if ctx.installation is None or ctx.installation.suspended_at:
        return "unlinked"
    repository = repository_for(ctx)
    pr = ctx.payload.get("pull_request") or {}
    if repository is None or not pr:
        return "no-repository"
    entity, is_current = upsert_pull_request(repository, pr)
    ctx.shared["pull_request"] = entity  # later handlers (automation) read it
    ctx.shared["previous_state"] = getattr(entity, "previous_state", None)
    if not is_current:
        ctx.shared["stale"] = True
        return {"entity": str(entity.id), "stale": True}
    changes = link_pull_request(ctx, entity, pr)
    ctx.shared["link_changes"] = changes
    # The linkback comment is written last (see pr_automation.finish_pull_request) so it shows post-automation state.
    return {"entity": str(entity.id), "linked": len(changes.created), "unlinked": len(changes.removed)}


@on(Provider.GITHUB, "create")
@on(Provider.GITHUB_ENTERPRISE, "create")
def handle_branch_created(ctx: EventContext):
    if ctx.payload.get("ref_type") != "branch" or ctx.installation is None:
        return "ignored"
    repository = repository_for(ctx)
    if repository is None:
        return "no-repository"
    ref = ctx.payload.get("ref") or ""
    sender = ctx.payload.get("sender") or {}
    entity = upsert_branch(repository, ref, author_login=sender.get("login", ""))
    parser = parser_for(ctx.installation.workspace)
    result = parser.parse_pull_request(branch=ref)
    author = find_plane_user(
        repository.workspace_id,
        provider=ctx.installation.provider,
        host=ctx.installation.host,
        external_user_id=sender.get("id"),
        login=sender.get("login"),
    )
    changes = reconcile_links(entity, result, sources=("branch",), actor=ctx.installation.bot_user, author=author)
    return {"entity": str(entity.id), "linked": len(changes.created)}


@on(Provider.GITHUB, "delete")
@on(Provider.GITHUB_ENTERPRISE, "delete")
def handle_branch_deleted(ctx: EventContext):
    if ctx.payload.get("ref_type") != "branch" or ctx.installation is None:
        return "ignored"
    repository = repository_for(ctx)
    if repository is None:
        return "no-repository"
    updated = ExternalEntity.objects.filter(
        repository=repository, kind=EntityKind.BRANCH, external_id=ctx.payload.get("ref") or ""
    ).update(state="deleted")
    return {"deleted": updated}
