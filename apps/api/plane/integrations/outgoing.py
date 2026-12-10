# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Outgoing Plane webhooks for pull request events on work items.

Plane's own webhook table has one boolean per event family and a fixed list of
events. Rather than adding columns to that upstream table, these events go to
every active workspace webhook that subscribes to work item ("issue") events,
through Plane's own delivery task (same payload envelope, signature, retries and
delivery log). Receivers tell them apart by the `X-Plane-Event` header and the
`event` field:

- `work_item.pr_linked`: a pull request was linked to a work item
- `work_item.pr_unlinked`: a pull request was unlinked
- `work_item.pr_state_changed`: a linked pull request moved between open, draft, merged and closed

Workspace admins can turn them off with the `pr_webhook_events` integration setting.
"""

import logging
from typing import Any, Dict, Optional

from django.conf import settings
from django.db import transaction

from plane.integrations.constants import EntityKind
from plane.integrations.preferences import get_setting

logger = logging.getLogger("plane.integrations")

PR_LINKED = "work_item.pr_linked"
PR_UNLINKED = "work_item.pr_unlinked"
PR_STATE_CHANGED = "work_item.pr_state_changed"

ACTIONS = {PR_LINKED: "linked", PR_UNLINKED: "unlinked", PR_STATE_CHANGED: "updated"}


def pull_request_payload(entity) -> Dict[str, Any]:
    data = entity.data or {}
    return {
        "id": str(entity.id),
        "number": entity.number,
        "title": entity.title,
        "url": entity.url,
        "state": entity.state,
        "repository": entity.repository.full_name if entity.repository_id else None,
        "author_login": entity.author_login,
        "head_ref": data.get("head_ref", ""),
        "base_ref": data.get("base_ref", ""),
        "merged_at": data.get("merged_at"),
        "checks": (data.get("checks") or {}).get("state"),
    }


def work_item_payload(issue) -> Dict[str, Any]:
    return {
        "id": str(issue.id),
        "project_id": str(issue.project_id),
        "identifier": f"{issue.project.identifier}-{issue.sequence_id}",
        "name": issue.name,
    }


def _actor(actor) -> Optional[Dict[str, Any]]:
    if actor is None:
        return None
    return {"id": str(actor.id), "display_name": actor.display_name, "is_bot": bool(actor.is_bot)}


def emit_pull_request_event(
    event: str, entity, issue, *, actor=None, link=None, old_value: Any = None, new_value: Any = None
) -> int:
    """Queue `event` for every active work item webhook of the workspace. Returns the number queued."""
    if entity.kind != EntityKind.PULL_REQUEST:
        return 0
    from plane.db.models import Webhook

    if not get_setting(entity.workspace_id, "pr_webhook_events"):
        return 0
    webhooks = list(
        Webhook.objects.filter(workspace_id=entity.workspace_id, is_active=True, issue=True).values_list(
            "id", "workspace__slug"
        )
    )
    if not webhooks:
        return 0

    event_data = {
        "work_item": work_item_payload(issue),
        "pull_request": pull_request_payload(entity),
        "link": {"id": str(link.id) if link.pk else None, "link_type": link.link_type, "source": link.source}
        if link
        else None,
    }
    activity = {
        "field": "pull_request",
        "old_value": old_value,
        "new_value": new_value,
        "actor": _actor(actor),
        "old_identifier": None,
        "new_identifier": str(entity.id),
    }
    current_site = (settings.WEB_URL or settings.APP_BASE_URL or "").rstrip("/")

    def send():
        from plane.bgtasks.webhook_task import webhook_send_task

        for webhook_id, slug in webhooks:
            try:
                webhook_send_task.delay(
                    webhook_id=str(webhook_id),
                    slug=slug,
                    event=event,
                    event_data=event_data,
                    action=ACTIONS[event],
                    current_site=current_site,
                    activity=activity,
                )
            except Exception:  # a broker hiccup must not fail the GitHub delivery
                logger.warning("Could not queue outgoing webhook", exc_info=True)

    transaction.on_commit(send)
    return len(webhooks)


def emit_state_change(entity, previous_state: Optional[str], actor=None) -> int:
    """A linked PR changed state: one event per linked work item."""
    if not previous_state or previous_state == entity.state:
        return 0
    from plane.integrations.linking.service import active_links

    sent = 0
    for link in active_links(entity):
        sent += emit_pull_request_event(
            PR_STATE_CHANGED,
            entity,
            link.issue,
            actor=actor,
            link=link,
            old_value=previous_state,
            new_value=entity.state,
        )
    return sent
