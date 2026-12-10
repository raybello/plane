# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""GitHub `issues` and `sub_issues` webhooks -> issue sync."""

import logging

from plane.integrations.activity import record_integration_activity
from plane.integrations.constants import EntityKind, LinkType, Provider
from plane.integrations.events.registry import EventContext, on
from plane.integrations.github.client import GitHubClient
from plane.integrations.github.issue_sync import INBOUND, mapping_for, record_for, sync_inbound, upsert_issue_entity
from plane.integrations.github.linkback import sync_linkback
from plane.integrations.github.pull_requests import repository_for
from plane.integrations.models import ExternalEntity, WorkItemExternalLink

logger = logging.getLogger("plane.integrations")


def _client(ctx: EventContext) -> GitHubClient:
    return GitHubClient.for_installation(ctx.installation.external_installation_id)


@on(Provider.GITHUB, "issues")
@on(Provider.GITHUB_ENTERPRISE, "issues")
def handle_issue(ctx: EventContext):
    if ctx.installation is None or ctx.installation.suspended_at:
        return "unlinked"
    gh_issue = ctx.payload.get("issue") or {}
    repository = repository_for(ctx)
    if repository is None or not gh_issue or gh_issue.get("pull_request"):
        return "ignored"

    if ctx.action == "deleted":
        entity = ExternalEntity.objects.filter(
            repository=repository, kind=EntityKind.ISSUE, external_id=str(gh_issue.get("node_id") or gh_issue["id"])
        ).first()
        if entity:
            # The work item stays; it just stops syncing.
            WorkItemExternalLink.objects.filter(entity=entity).delete()
            entity.state = "deleted"
            entity.save(update_fields=["state", "updated_at"])
        return "unlinked"

    if ctx.action == "transferred":
        return handle_transfer(ctx, repository, gh_issue)

    mapping = mapping_for(repository, directions=INBOUND)
    entity = upsert_issue_entity(repository, gh_issue)
    if mapping is None:
        return "no-mapping"
    client = _client(ctx)
    issue, changes = sync_inbound(mapping, entity, gh_issue, client)
    if issue is not None and changes.get("created"):
        sync_linkback(entity, client)
    return {"issue": str(issue.id) if issue else None, "changed": sorted(k for k in changes if k != "created")}


def _linked_issue(repository, gh_issue):
    if not gh_issue:
        return None, None
    entity = ExternalEntity.objects.filter(
        repository__installation=repository.installation,
        kind=EntityKind.ISSUE,
        external_id=str(gh_issue.get("node_id") or gh_issue.get("id")),
    ).first()
    if entity is None:
        return None, None
    link = (
        WorkItemExternalLink.objects.filter(entity=entity, link_type=LinkType.SYNCED, is_skipped=False)
        .select_related("issue")
        .first()
    )
    return (link.issue if link else None), entity


@on(Provider.GITHUB, "sub_issues")
@on(Provider.GITHUB_ENTERPRISE, "sub_issues")
def handle_sub_issues(ctx: EventContext):
    """sub_issue_added / sub_issue_removed (and the parent_issue_* mirror events) -> Plane parent."""
    if ctx.installation is None:
        return "unlinked"
    repository = repository_for(ctx)
    if repository is None:
        return "no-repository"
    child, child_entity = _linked_issue(repository, ctx.payload.get("sub_issue"))
    parent, _ = _linked_issue(repository, ctx.payload.get("parent_issue"))
    if child is None or parent is None or child.project_id != parent.project_id:
        return "not-synced"
    action = ctx.action
    if action in ("sub_issue_added", "parent_issue_added"):
        new_parent = parent.id
    elif action in ("sub_issue_removed", "parent_issue_removed") and child.parent_id == parent.id:
        new_parent = None
    else:
        return "ignored"
    if child.parent_id != new_parent:
        child.parent_id = new_parent
        child.save(update_fields=["parent", "updated_at"])
    record = record_for(child_entity, child)
    record.snapshot = {**(record.snapshot or {}), "parent": str(new_parent) if new_parent else None}
    record.save(update_fields=["snapshot", "updated_at"])
    return {"parent": str(new_parent) if new_parent else None}


def handle_transfer(ctx: EventContext, repository, gh_issue):
    """The issue moved to another repository: the link follows it when Plane knows that repository."""
    changes = ctx.payload.get("changes") or {}
    new_issue = changes.get("new_issue") or {}
    new_repo = changes.get("new_repository") or {}
    entity = ExternalEntity.objects.filter(
        repository=repository, kind=EntityKind.ISSUE, external_id=str(gh_issue.get("node_id") or gh_issue["id"])
    ).first()
    if entity is None:
        return "unknown-issue"
    target = (
        repository.installation.repositories.filter(
            external_repo_id=new_repo.get("id"), removed_at__isnull=True
        ).first()
        if new_repo.get("id")
        else None
    )
    links = WorkItemExternalLink.objects.filter(entity=entity).select_related("issue")
    if target is None or not new_issue:
        # Moved somewhere Plane can't see: stop syncing, keep the work item.
        for link in links:
            record_integration_activity(
                link.issue,
                verb="unlinked",
                comment=f"GitHub issue moved to {new_repo.get('full_name', 'another repository')}; syncing stopped",
                actor=ctx.installation.bot_user,
                old_value=entity.url,
            )
        links.delete()
        entity.state = "transferred"
        entity.save(update_fields=["state", "updated_at"])
        return "unlinked"
    moved = upsert_issue_entity(target, new_issue)
    for link in links:
        WorkItemExternalLink.objects.filter(pk=link.pk).update(entity=moved)
        record_integration_activity(
            link.issue,
            verb="updated",
            comment=f"GitHub issue moved to {target.full_name} #{moved.number}",
            actor=ctx.installation.bot_user,
            new_value=moved.url,
        )
    from plane.integrations.models import SyncRecord

    SyncRecord.objects.filter(entity=entity).update(entity=moved)
    entity.state = "transferred"
    entity.save(update_fields=["state", "updated_at"])
    return {"moved_to": target.full_name}
