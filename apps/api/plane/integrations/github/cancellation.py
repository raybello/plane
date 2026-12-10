# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Cancelling a work item (or marking it a duplicate) closes the pull requests that were only for it."""

import logging

from celery import shared_task

from plane.db.models import Issue
from plane.integrations.constants import EntityKind, LinkType
from plane.integrations.github.client import GitHubClient
from plane.integrations.github.errors import GitHubError
from plane.integrations.models import ExternalEntity, WorkItemExternalLink
from plane.integrations.preferences import get_settings
from plane.integrations.workitems import work_item_key

logger = logging.getLogger("plane.integrations")

ACTIVE_LINKS = (LinkType.CLOSES, LinkType.CONTRIBUTES)
FINISHED_GROUPS = ("completed", "cancelled")


def _still_needed(entity: ExternalEntity, issue) -> bool:
    """Another open work item still depends on this PR."""
    return (
        WorkItemExternalLink.objects.filter(entity=entity, is_skipped=False, link_type__in=ACTIVE_LINKS)
        .exclude(issue=issue)
        .exclude(issue__state__group__in=FINISHED_GROUPS)
        .filter(issue__deleted_at__isnull=True)
        .exists()
    )


def close_pull_requests_for(issue, reason: str) -> list:
    if not get_settings(issue.workspace_id)["close_prs_on_cancel"]:
        return []
    links = WorkItemExternalLink.objects.filter(
        issue=issue,
        is_skipped=False,
        link_type__in=ACTIVE_LINKS,
        entity__kind=EntityKind.PULL_REQUEST,
        entity__state__in=["open", "draft"],
    ).select_related("entity__repository__installation")
    closed = []
    for link in links:
        entity = link.entity
        if entity.repository is None or _still_needed(entity, issue):
            continue
        client = GitHubClient.for_installation(entity.repository.installation.external_installation_id)
        repo = entity.repository.full_name
        try:
            client.post(
                f"/repos/{repo}/issues/{entity.number}/comments",
                json={"body": f"Closing: {work_item_key(issue)} was {reason} in Plane."},
            )
            client.patch(f"/repos/{repo}/pulls/{entity.number}", json={"state": "closed"})
        except GitHubError:
            logger.warning("Could not close PR #%s in %s", entity.number, repo, exc_info=True)
            continue
        ExternalEntity.objects.filter(pk=entity.pk).update(state="closed")
        closed.append(entity.number)
    return closed


@shared_task
def close_pull_requests_task(issue_id, reason):
    issue = Issue.issue_objects.filter(pk=issue_id).select_related("project", "workspace", "state").first()
    if issue is None:
        return []
    return close_pull_requests_for(issue, reason)
