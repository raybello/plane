# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Permission checks for agent endpoints, matching the /api/v1/ development endpoints (api/public.py)."""

from plane.db.models import ProjectMember, WorkspaceMember
from plane.integrations.agents.resolve import resolve_work_item
from plane.integrations.agents.tokens import project_scope_denial

ADMIN = 20
MEMBER = 15


class AccessDenied(Exception):
    def __init__(self, message: str, status: int = 403):
        super().__init__(message)
        self.message = message
        self.status = status


def workspace_for(user, slug: str):
    """(workspace, role) for an active member, else AccessDenied."""
    member = (
        WorkspaceMember.objects.filter(workspace__slug=slug, member=user, is_active=True)
        .select_related("workspace")
        .first()
    )
    if member is None:
        raise AccessDenied(
            f"You don't have permission to access workspace '{slug}'. Check the slug, and that the API key "
            "belongs to a member of that workspace."
        )
    return member.workspace, member.role


def project_access(user, issue, workspace_role) -> int:
    """The caller's effective role in the item's project (workspace admins count as project admins)."""
    member = ProjectMember.objects.filter(project_id=issue.project_id, member=user, is_active=True).first()
    if member is not None:
        return member.role
    if workspace_role == ADMIN:
        return ADMIN
    return 0


def work_item_for(user, slug: str, reference: str, *, write: bool = False, request=None):
    """Resolve `reference` (KEY-123, URL or UUID) and check the caller may read (or change) it.

    Pass the request so a scoped agent token (D3) is held to its projects. Raises AccessDenied or
    agents.resolve.WorkItemNotFound.
    """
    workspace, workspace_role = workspace_for(user, slug)
    issue = resolve_work_item(workspace, reference, user=user)
    if request is not None:
        denial = project_scope_denial(request, issue.project_id)
        if denial:
            raise AccessDenied(denial)
    role = project_access(user, issue, workspace_role)
    key = f"{issue.project.identifier}-{issue.sequence_id}"
    if role == 0:
        raise AccessDenied(
            f"You don't have permission to access project {issue.project.identifier}, so you can't see {key}. "
            "Ask a project admin to add you."
        )
    if write and role < MEMBER:
        raise AccessDenied(f"You can view {key} but not change it: you need the Member role in the project.")
    return issue
