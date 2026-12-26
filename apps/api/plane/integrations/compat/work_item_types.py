# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Work item types (epics and others) for the MCP `workitem_type` tool, on CE's IssueType / ProjectIssueType.

Every type is an `IssueType` row of the workspace, made usable in a project by a `ProjectIssueType` link. This
fork reports types as project-owned (workspace features say `work_item_types: false`), so the MCP's `resolve`
creates them per project:

- `…/projects/<project_id>/work-item-types/`: GET (a plain list, as the SDK expects, of the types linked to the
  project) and POST (creates the type in the workspace and links it to the project, plus any `project_ids`).
- `…/projects/<project_id>/work-item-types/<type_id>/`: GET, PATCH, DELETE (unlinks the type from the project, and
  deletes it once no project uses it).
- `…/projects/<project_id>/import-work-item-types/`: POST `{"work_item_types": [ids]}` links workspace types.
- `/workspaces/<slug>/work-item-types/` and `…/work-item-types/<type_id>/`: the workspace catalogue (GET, POST,
  GET, PATCH, DELETE).

Rules:
- A type never becomes a default (`is_default` stays false): CE's work item create falls back to the project's
  default type, so a default would silently type every new work item.
- A type named "Epic" (any case) is created with `is_epic: true` unless the request says otherwise.
- Names are unique (case-insensitively) among a project's types, and among workspace-scope creates.
- A type is never deleted or unlinked from a project while work items there still use it (400); change or clear
  those work items' type first.

Errors are `{"error": ...}` bodies only. The MCP reads a 400 carrying a `work_item_types` key or a `code` of
`workspace_managed` as "the workspace owns types", so those keys must never appear here.
"""

import uuid
from typing import Dict, Iterable, List, Optional, Set, Tuple

from django.db import transaction
from rest_framework import status
from rest_framework.response import Response

from plane.api.views.base import BaseAPIView
from plane.app.permissions import ProjectEntityPermission, WorkspaceEntityPermission
from plane.db.models import Issue, IssueType, Project, ProjectMember, Workspace
from plane.db.models.issue_type import ProjectIssueType

MEMBER = 15
EPIC = "epic"
TEXT_FIELDS = ("external_source", "external_id")


def _error(message: str, code=status.HTTP_400_BAD_REQUEST, **extra) -> Response:
    return Response({"error": message, **extra}, status=code)


def _iso(value):
    return value.isoformat() if value else None


def _links(issue_type: IssueType):
    return ProjectIssueType.objects.filter(issue_type=issue_type, deleted_at__isnull=True)


def serialize(issue_type: IssueType, project_ids: Optional[List[str]] = None) -> Dict:
    if project_ids is None:
        project_ids = [str(pid) for pid in _links(issue_type).values_list("project_id", flat=True)]
    return {
        "id": str(issue_type.id),
        "name": issue_type.name,
        "description": issue_type.description,
        "logo_props": issue_type.logo_props,
        "is_epic": issue_type.is_epic,
        "is_default": issue_type.is_default,
        "is_active": issue_type.is_active,
        "level": int(issue_type.level or 0),
        "external_source": issue_type.external_source,
        "external_id": issue_type.external_id,
        "project_ids": project_ids,
        "workspace": str(issue_type.workspace_id),
        "created_at": _iso(issue_type.created_at),
        "updated_at": _iso(issue_type.updated_at),
        "deleted_at": _iso(issue_type.deleted_at),
        "created_by": str(issue_type.created_by_id) if issue_type.created_by_id else None,
        "updated_by": str(issue_type.updated_by_id) if issue_type.updated_by_id else None,
    }


def _serialize_many(types: Iterable[IssueType]) -> List[Dict]:
    types = list(types)
    by_type: Dict = {t.id: [] for t in types}
    for type_id, project_id in ProjectIssueType.objects.filter(
        issue_type_id__in=by_type.keys(), deleted_at__isnull=True
    ).values_list("issue_type_id", "project_id"):
        by_type[type_id].append(str(project_id))
    return [serialize(t, by_type[t.id]) for t in types]


def _project_types(project_id):
    return IssueType.objects.filter(
        project_issue_types__project_id=project_id, project_issue_types__deleted_at__isnull=True
    ).distinct()


def _uuids(values) -> Tuple[List[uuid.UUID], List]:
    """(the valid UUIDs, the values that aren't UUIDs)."""
    good, bad = [], []
    for value in values:
        try:
            good.append(uuid.UUID(str(value)))
        except (TypeError, ValueError, AttributeError):
            bad.append(value)
    return good, bad


def _name_clash(project_ids, name: str, exclude=None) -> Optional[Tuple[str, IssueType]]:
    """(project id, the existing type) when one of the projects already has a type called `name`."""
    for project_id in project_ids:
        existing = _project_types(project_id).filter(name__iexact=name)
        if exclude is not None:
            existing = existing.exclude(pk=exclude.pk)
        found = existing.first()
        if found is not None:
            return str(project_id), found
    return None


def _clash_error(clash) -> Response:
    project_id, existing = clash
    return _error(
        f'Project {project_id} already has a work item type named "{existing.name}" (id {existing.id}); '
        "use that one instead of creating another.",
        existing_id=str(existing.id),
    )


def _in_use(issue_type: IssueType, project_ids=None) -> int:
    items = Issue.all_objects.filter(type=issue_type, deleted_at__isnull=True)
    if project_ids is not None:
        items = items.filter(project_id__in=project_ids)
    return items.count()


def _in_use_error(count: int, where: str) -> Response:
    return _error(
        f"{count} work item(s) {where} still use this type. Change or clear their type (type_id) first; "
        "the type was left unchanged."
    )


def _writable_projects(request, workspace: Workspace, raw) -> Tuple[Optional[Set[uuid.UUID]], Optional[Response]]:
    """The project ids in `raw` (a list), checked to be projects of the workspace the caller can write to."""
    if raw is None:
        return None, None
    if not isinstance(raw, list):
        return None, _error("project_ids must be a list of project ids.")
    ids, bad = _uuids(raw)
    ids = set(ids)
    writable = set(
        ProjectMember.objects.filter(
            project_id__in=ids,
            project__workspace=workspace,
            project__archived_at__isnull=True,
            member=request.user,
            is_active=True,
            role__gte=MEMBER,
        ).values_list("project_id", flat=True)
    )
    unknown = [str(v) for v in bad] + sorted(str(pid) for pid in ids - writable)
    if unknown:
        return None, _error(
            "These project_ids aren't projects of this workspace that you can edit: " + ", ".join(unknown),
            unknown_project_ids=unknown,
        )
    return ids, None


def _fields(data, *, creating: bool) -> Tuple[Dict, Optional[str]]:
    """The model fields a create/update body sets, or an error message."""
    out: Dict = {}
    if "name" in data or creating:
        name = data.get("name")
        if not isinstance(name, str) or not name.strip():
            return {}, "name is required."
        if len(name.strip()) > 255:
            return {}, "name is too long (255 characters at most)."
        out["name"] = name.strip()
    if data.get("description") is not None:
        if not isinstance(data["description"], str):
            return {}, "description must be text."
        out["description"] = data["description"]
    if data.get("logo_props") is not None:
        if not isinstance(data["logo_props"], dict):
            return {}, "logo_props must be an object."
        out["logo_props"] = data["logo_props"]
    for key in ("is_epic", "is_active"):
        if data.get(key) is not None:
            if not isinstance(data[key], bool):
                return {}, f"{key} must be true or false."
            out[key] = data[key]
    if data.get("level") is not None:
        if isinstance(data["level"], bool) or not isinstance(data["level"], (int, float)):
            return {}, "level must be a number."
        out["level"] = data["level"]
    for key in TEXT_FIELDS:
        if key in data:
            value = data[key]
            if value is not None and not isinstance(value, str):
                return {}, f"{key} must be text."
            out[key] = value[:255] if value else None
    if creating and "is_epic" not in out:
        out["is_epic"] = out["name"].casefold() == EPIC
    return out, None


def _link(issue_type: IssueType, project_ids, user) -> None:
    for project_id in project_ids:
        if not _links(issue_type).filter(project_id=project_id).exists():
            ProjectIssueType.objects.create(
                issue_type=issue_type,
                project_id=project_id,
                workspace_id=issue_type.workspace_id,
                is_default=False,
                created_by=user,
            )


def _unlink(issue_type: IssueType, project_ids) -> None:
    for link in _links(issue_type).filter(project_id__in=project_ids):
        link.delete()


def _create(request, workspace: Workspace, project_id=None) -> Response:
    fields, problem = _fields(request.data, creating=True)
    if problem:
        return _error(problem)
    extra, error = _writable_projects(request, workspace, request.data.get("project_ids"))
    if error:
        return error
    targets = set(extra or ())
    if project_id is not None:
        targets.add(uuid.UUID(str(project_id)))
    clash = _name_clash(targets, fields["name"])
    if clash:
        return _clash_error(clash)
    if project_id is None:
        existing = IssueType.objects.filter(workspace=workspace, name__iexact=fields["name"]).first()
        if existing is not None:
            return _error(
                f'This workspace already has a work item type named "{existing.name}" (id {existing.id}).',
                existing_id=str(existing.id),
            )
    with transaction.atomic():
        issue_type = IssueType(workspace=workspace, is_default=False, **fields)
        issue_type.save(created_by_id=request.user.id)
        _link(issue_type, targets, request.user)
    return Response(serialize(issue_type), status=status.HTTP_201_CREATED)


def _update(request, workspace: Workspace, issue_type: IssueType, project_id=None) -> Response:
    fields, problem = _fields(request.data, creating=False)
    if problem:
        return _error(problem)
    wanted, error = _writable_projects(request, workspace, request.data.get("project_ids"))
    if error:
        return error
    current = set(_links(issue_type).values_list("project_id", flat=True))
    added, removed = set(), set()
    if wanted is not None:
        if project_id is not None and uuid.UUID(str(project_id)) not in wanted:
            return _error(
                "project_ids must include this project; to remove the type from this project, delete it here."
            )
        added, removed = wanted - current, current - wanted
        if removed:
            # Only projects the caller can edit can be unlinked.
            _, error = _writable_projects(request, workspace, [str(pid) for pid in removed])
            if error:
                return error
            count = _in_use(issue_type, removed)
            if count:
                return _in_use_error(count, "in the projects being removed")
    if "name" in fields:
        clash = _name_clash((current - removed) | added, fields["name"], exclude=issue_type)
        if clash:
            return _clash_error(clash)
    elif added:
        clash = _name_clash(added, issue_type.name)
        if clash:
            return _clash_error(clash)
    with transaction.atomic():
        for key, value in fields.items():
            setattr(issue_type, key, value)
        issue_type.save()
        _link(issue_type, added, request.user)
        _unlink(issue_type, removed)
    return Response(serialize(issue_type))


def _delete_type(issue_type: IssueType) -> None:
    _unlink(issue_type, list(_links(issue_type).values_list("project_id", flat=True)))
    issue_type.delete()


class ProjectWorkItemTypesAPIEndpoint(BaseAPIView):
    """GET/POST /api/v1/workspaces/<slug>/projects/<project_id>/work-item-types/"""

    permission_classes = [ProjectEntityPermission]

    def get(self, request, slug, project_id):
        types = _project_types(project_id).filter(workspace__slug=slug).order_by("level", "created_at")
        return Response(_serialize_many(types))

    def post(self, request, slug, project_id):
        project = Project.objects.filter(pk=project_id, workspace__slug=slug).select_related("workspace").first()
        if project is None:
            return _error("Project not found.", status.HTTP_404_NOT_FOUND)
        return _create(request, project.workspace, project_id=project.id)


class ProjectWorkItemTypeDetailAPIEndpoint(BaseAPIView):
    """GET/PATCH/DELETE …/projects/<project_id>/work-item-types/<type_id>/"""

    permission_classes = [ProjectEntityPermission]

    def _type(self, slug, project_id, type_id):
        return _project_types(project_id).filter(pk=type_id, workspace__slug=slug).select_related("workspace").first()

    def get(self, request, slug, project_id, type_id):
        issue_type = self._type(slug, project_id, type_id)
        if issue_type is None:
            return _error("Work item type not found in this project.", status.HTTP_404_NOT_FOUND)
        return Response(serialize(issue_type))

    def patch(self, request, slug, project_id, type_id):
        issue_type = self._type(slug, project_id, type_id)
        if issue_type is None:
            return _error("Work item type not found in this project.", status.HTTP_404_NOT_FOUND)
        return _update(request, issue_type.workspace, issue_type, project_id=project_id)

    def delete(self, request, slug, project_id, type_id):
        issue_type = self._type(slug, project_id, type_id)
        if issue_type is None:
            return _error("Work item type not found in this project.", status.HTTP_404_NOT_FOUND)
        count = _in_use(issue_type, [project_id])
        if count:
            return _in_use_error(count, "in this project")
        with transaction.atomic():
            _unlink(issue_type, [project_id])
            if not _links(issue_type).exists():
                issue_type.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class ImportWorkItemTypesAPIEndpoint(BaseAPIView):
    """POST …/projects/<project_id>/import-work-item-types/ `{"work_item_types": [ids]}`"""

    permission_classes = [ProjectEntityPermission]

    def post(self, request, slug, project_id):
        raw = request.data.get("work_item_types")
        if not isinstance(raw, list) or not raw:
            return _error("Pass a non-empty list of workspace work item type ids.")
        ids, bad = _uuids(raw)
        found = {t.id: t for t in IssueType.objects.filter(pk__in=ids, workspace__slug=slug)}
        unknown = [str(v) for v in bad] + [str(i) for i in ids if i not in found]
        if unknown:
            return _error("These aren't work item types of this workspace: " + ", ".join(unknown), unknown_ids=unknown)
        new = [t for t in found.values() if not _links(t).filter(project_id=project_id).exists()]
        names: Dict[str, IssueType] = {}
        for issue_type in new:
            key = issue_type.name.casefold()
            if key in names:
                return _error(
                    f'Two of these types are both named "{issue_type.name}"; import only one of them.',
                )
            names[key] = issue_type
            clash = _name_clash([project_id], issue_type.name)
            if clash:
                return _clash_error(clash)
        with transaction.atomic():
            for issue_type in new:
                _link(issue_type, [project_id], request.user)
        return Response(_serialize_many(_project_types(project_id).filter(pk__in=found.keys())))


class WorkspaceWorkItemTypesAPIEndpoint(BaseAPIView):
    """GET/POST /api/v1/workspaces/<slug>/work-item-types/"""

    permission_classes = [WorkspaceEntityPermission]

    def get(self, request, slug):
        return Response(_serialize_many(IssueType.objects.filter(workspace__slug=slug).order_by("level", "created_at")))

    def post(self, request, slug):
        workspace = Workspace.objects.filter(slug=slug).first()
        if workspace is None:
            return _error("Workspace not found.", status.HTTP_404_NOT_FOUND)
        return _create(request, workspace)


class WorkspaceWorkItemTypeDetailAPIEndpoint(BaseAPIView):
    """GET/PATCH/DELETE /api/v1/workspaces/<slug>/work-item-types/<type_id>/"""

    permission_classes = [WorkspaceEntityPermission]

    def _type(self, slug, type_id):
        return IssueType.objects.filter(pk=type_id, workspace__slug=slug).select_related("workspace").first()

    def get(self, request, slug, type_id):
        issue_type = self._type(slug, type_id)
        if issue_type is None:
            return _error("Work item type not found.", status.HTTP_404_NOT_FOUND)
        return Response(serialize(issue_type))

    def patch(self, request, slug, type_id):
        issue_type = self._type(slug, type_id)
        if issue_type is None:
            return _error("Work item type not found.", status.HTTP_404_NOT_FOUND)
        return _update(request, issue_type.workspace, issue_type)

    def delete(self, request, slug, type_id):
        issue_type = self._type(slug, type_id)
        if issue_type is None:
            return _error("Work item type not found.", status.HTTP_404_NOT_FOUND)
        count = _in_use(issue_type)
        if count:
            return _in_use_error(count, "in this workspace")
        linked = list(_links(issue_type).values_list("project_id", flat=True))
        if linked:
            _, error = _writable_projects(request, issue_type.workspace, [str(pid) for pid in linked])
            if error:
                return _error("The type is used by projects you can't edit, so it can't be deleted.", 403)
        with transaction.atomic():
            _delete_type(issue_type)
        return Response(status=status.HTTP_204_NO_CONTENT)
