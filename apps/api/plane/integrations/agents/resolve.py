# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Find a work item from what an agent knows: `MCORE-61`, a work item URL, or a UUID.

Errors are meant to be read by an agent, so they say what to try next and carry
near-miss suggestions ("No work item MCORE-999. Did you mean MCORE-99?").
"""

import difflib
import re
from typing import List, Optional, Union

from plane.db.models import Issue, Project, ProjectMember, Workspace, WorkspaceMember
from plane.integrations.agents.refs import parse_work_item_ref

MAX_SUGGESTIONS = 5
ADMIN = 20
_LOOSE_RE = re.compile(r"^\s*(?P<key>[A-Za-z][A-Za-z0-9]{0,11}?)[\s_#:./-]*(?P<number>\d{1,9})\s*$")


class WorkItemNotFound(Exception):
    def __init__(self, message: str, suggestions: Optional[List[str]] = None):
        super().__init__(message)
        self.message = message
        self.suggestions = list(suggestions or [])

    def as_dict(self) -> dict:
        return {"error": self.message, "suggestions": self.suggestions}


def _workspace(workspace_slug_or_obj) -> Workspace:
    if isinstance(workspace_slug_or_obj, Workspace):
        return workspace_slug_or_obj
    workspace = Workspace.objects.filter(slug=str(workspace_slug_or_obj or "").strip()).first()
    if workspace is None:
        raise WorkItemNotFound(
            f"No workspace '{workspace_slug_or_obj}'. Check the workspace slug (the first part of your Plane URLs)."
        )
    return workspace


def _visible_projects(workspace: Workspace, user):
    projects = Project.objects.filter(workspace=workspace, archived_at__isnull=True)
    if user is None:
        return projects
    is_admin = WorkspaceMember.objects.filter(
        workspace=workspace, member=user, is_active=True, role__gte=ADMIN
    ).exists()
    if is_admin:
        return projects
    member_of = ProjectMember.objects.filter(member=user, is_active=True, workspace=workspace).values("project_id")
    return projects.filter(id__in=member_of)


def _number_variants(number: int) -> List[int]:
    """Typo neighbours of a sequence number: one digit dropped or doubled, adjacent digits swapped, ±1."""
    digits = str(number)
    found: List[int] = []

    def add(text: str) -> None:
        if text and text.isdigit() and int(text) > 0 and int(text) != number and int(text) not in found:
            found.append(int(text))

    for index in range(len(digits)):
        add(digits[:index] + digits[index + 1 :])
    for index in range(len(digits) - 1):
        add(digits[:index] + digits[index + 1] + digits[index] + digits[index + 2 :])
    add(str(number - 1))
    add(str(number + 1))
    return found


def _existing_keys(projects, pairs) -> List[str]:
    by_project = {}
    for project, number in pairs:
        by_project.setdefault(project, []).append(number)
    keys = []
    for project, numbers in by_project.items():
        existing = set(
            Issue.issue_objects.filter(project=project, sequence_id__in=numbers).values_list("sequence_id", flat=True)
        )
        keys.extend(f"{project.identifier}-{number}" for number in numbers if number in existing)
    return keys


def suggest_identifiers(workspace, key: str, number: int, *, user=None) -> List[str]:
    """Existing work items close to KEY-number, best first."""
    projects = list(_visible_projects(_workspace(workspace), user))
    by_key = {project.identifier.upper(): project for project in projects}
    project = by_key.get(key.upper())
    pairs = []
    if project is not None:
        pairs = [(project, candidate) for candidate in _number_variants(number)]
    else:
        for close in difflib.get_close_matches(key.upper(), list(by_key), n=3, cutoff=0.5):
            pairs.append((by_key[close], number))
    return _existing_keys(projects, pairs)[:MAX_SUGGESTIONS]


def _not_found(workspace: Workspace, key: str, number: int, user) -> WorkItemNotFound:
    identifier = f"{key}-{number}"
    projects = list(_visible_projects(workspace, user))
    known_keys = sorted(project.identifier.upper() for project in projects)
    suggestions = suggest_identifiers(workspace, key, number, user=user)
    hint = f" Did you mean {' or '.join(suggestions[:3])}?" if suggestions else ""

    if key not in known_keys:
        listed = ", ".join(known_keys[:12]) or "none you can access"
        return WorkItemNotFound(
            f"No project with identifier {key} in workspace '{workspace.slug}'.{hint} Project keys: {listed}.",
            suggestions,
        )
    hidden = (
        Issue.objects.filter(workspace=workspace, project__identifier__iexact=key, sequence_id=number)
        .values("archived_at", "is_draft")
        .first()
    )
    if hidden and hidden["archived_at"]:
        return WorkItemNotFound(f"{identifier} is archived. Restore it in Plane before working on it.", suggestions)
    if hidden and hidden["is_draft"]:
        return WorkItemNotFound(f"{identifier} is a draft. Publish it in Plane before working on it.", suggestions)
    return WorkItemNotFound(
        f"No work item {identifier}.{hint or ' Check the number, or search for the item in Plane.'}", suggestions
    )


def resolve_work_item(workspace_slug_or_obj: Union[str, Workspace], identifier: str, *, user=None) -> Issue:
    """The live work item that `identifier` (KEY-123, a work item URL or a UUID) names in the workspace.

    Raises WorkItemNotFound with suggestions. Passing `user` limits suggestions to projects they can see;
    it does not check access to the item itself (callers do that).
    """
    workspace = _workspace(workspace_slug_or_obj)
    ref = parse_work_item_ref(identifier)
    if ref is None:
        loose = _LOOSE_RE.match(identifier or "")
        suggestions = []
        if loose:
            suggestions = [f"{loose.group('key').upper()}-{int(loose.group('number'))}"]
        hint = f" Did you mean {suggestions[0]}?" if suggestions else ""
        return_message = (
            f"'{identifier}' isn't a work item identifier.{hint} Use KEY-123 (for example SBX-12), "
            "the work item's URL, or its UUID."
        )
        raise WorkItemNotFound(return_message, suggestions)
    if ref.workspace_slug and ref.workspace_slug != workspace.slug:
        raise WorkItemNotFound(
            f"That URL points to workspace '{ref.workspace_slug}', not '{workspace.slug}'. "
            f"Use workspace_slug '{ref.workspace_slug}' or a URL from '{workspace.slug}'."
        )

    issues = Issue.issue_objects.filter(workspace=workspace).select_related("project", "workspace", "state")
    if ref.identifier:
        key, _, number = ref.identifier.rpartition("-")
        issue = issues.filter(project__identifier__iexact=key, sequence_id=int(number)).first()
        if issue is None:
            raise _not_found(workspace, key, int(number), user)
        return issue

    queryset = issues.filter(pk=ref.work_item_id)
    if ref.project_id:
        queryset = queryset.filter(project_id=ref.project_id)
    issue = queryset.first()
    if issue is None:
        raise WorkItemNotFound(
            f"No work item with id {ref.work_item_id} in workspace '{workspace.slug}'. "
            "It may be archived, a draft or deleted; try its KEY-123 identifier."
        )
    return issue
