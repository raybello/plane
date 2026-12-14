# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Changes integrations make to work items, routed through Plane's own
activity task so they show up (and notify) like any user change."""

import json
import time
from typing import Dict, Iterable, List, Optional, Tuple

from django.conf import settings
from django.db.models import Q

from plane.db.models import Issue, IssueAssignee, ProjectMember


def work_item_url(issue) -> str:
    base = (settings.WEB_URL or settings.APP_BASE_URL or "").rstrip("/")
    return f"{base}/{issue.workspace.slug}/browse/{issue.project.identifier}-{issue.sequence_id}/"


def work_item_key(issue) -> str:
    return f"{issue.project.identifier}-{issue.sequence_id}"


def resolve_work_items(workspace_id, keys: Iterable[str]) -> Dict[str, Issue]:
    """Map "KEY-12" strings to live (not deleted, not archived) work items in the workspace."""
    pairs: List[Tuple[str, int]] = []
    for key in keys:
        identifier, _, number = key.rpartition("-")
        if identifier and number.isdigit():
            pairs.append((identifier.upper(), int(number)))
    if not pairs:
        return {}
    condition = Q()
    for identifier, number in pairs:
        condition |= Q(project__identifier=identifier, sequence_id=number)
    issues = (
        Issue.issue_objects.filter(workspace_id=workspace_id)
        .filter(condition)
        .select_related("project", "workspace", "state")
    )
    return {f"{issue.project.identifier}-{issue.sequence_id}": issue for issue in issues}


def _emit_update(issue, actor, requested: Dict, current: Dict) -> None:
    from plane.bgtasks.issue_activities_task import issue_activity

    issue_activity.delay(
        type="issue.activity.updated",
        requested_data=json.dumps(requested),
        current_instance=json.dumps(current),
        issue_id=str(issue.id),
        actor_id=str(actor.id),
        project_id=str(issue.project_id),
        epoch=int(time.time()),
        notification=True,
        origin="github",
    )


def assign_if_unassigned(issue, user, actor) -> bool:
    """Assign `user` when the work item has nobody assigned and they can be assigned in the project."""
    if user is None or IssueAssignee.objects.filter(issue=issue).exists():
        return False
    if not ProjectMember.objects.filter(
        project_id=issue.project_id, member=user, is_active=True, role__gte=15
    ).exists():
        return False
    IssueAssignee.objects.create(
        issue=issue, assignee=user, project_id=issue.project_id, workspace_id=issue.workspace_id
    )
    _emit_update(issue, actor, {"assignee_ids": [str(user.id)]}, {"assignee_ids": []})
    return True


def add_assignees(issue, users, actor, *, current=None) -> None:
    """Add `users` as assignees (one activity entry for all of them). Callers check project membership."""
    if current is None:
        current = [row.assignee for row in IssueAssignee.objects.filter(issue=issue).select_related("assignee")]
    current_ids = [str(user.id) for user in current]
    added = [user for user in users if str(user.id) not in current_ids]
    if not added:
        return
    for user in added:
        IssueAssignee.objects.get_or_create(
            issue=issue,
            assignee=user,
            deleted_at__isnull=True,
            defaults={"project_id": issue.project_id, "workspace_id": issue.workspace_id},
        )
    _emit_update(
        issue,
        actor,
        {"assignee_ids": current_ids + [str(user.id) for user in added]},
        {"assignee_ids": current_ids},
    )


def set_state(issue, state, actor) -> bool:
    """Move a work item to `state` (no-op if already there)."""
    if state is None or issue.state_id == state.id:
        return False
    previous = str(issue.state_id) if issue.state_id else None
    issue.state = state
    issue.save(update_fields=["state", "updated_at"])
    _emit_update(issue, actor, {"state_id": str(state.id)}, {"state_id": previous})
    return True


def first_state(project_id, group: str) -> Optional[object]:
    from plane.db.models import State

    return State.objects.filter(project_id=project_id, group=group).order_by("sequence").first()
