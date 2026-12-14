# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Work item relations for the MCP `workitem_relation` tool, on CE's IssueRelation.

Plane Cloud splits relations into *dependencies* (blocking, start/finish ordering) and *custom relations*
typed by workspace relation definitions. CE stores both in IssueRelation with a fixed set of types, so:

- `…/work-items/<id>/dependencies/` serves blocking / blocked_by / start_before / start_after /
  finish_before / finish_after;
- `…/work-items/<id>/work-item-relations/` serves CE's other types (relates_to, duplicate,
  implemented_by / implements), grouped by label;
- `/workspaces/<slug>/work-item-relation-definitions/` lists those types as fixed definitions (CE has no
  custom definitions, so creating or editing one answers 400 with what to use instead).

Storage follows CE's own relation view: one row per pair, with the reverse direction derived.
"""

import json
from typing import Dict, List, Optional, Tuple

from django.core.serializers.json import DjangoJSONEncoder
from django.db.models import Q
from django.utils import timezone
from rest_framework import status
from rest_framework.response import Response

from plane.api.views.base import BaseAPIView
from plane.app.permissions import ProjectEntityPermission, WorkspaceEntityPermission
from plane.bgtasks.issue_activities_task import issue_activity
from plane.db.models import Issue, IssueAssignee, IssueLabel, IssueRelation, Project
from plane.utils.host import base_host

# API relation type -> (stored relation_type, the URL work item is the stored `issue` side)
DEPENDENCY_TYPES: Dict[str, Tuple[str, bool]] = {
    "blocked_by": ("blocked_by", True),
    "blocking": ("blocked_by", False),
    "start_before": ("start_before", True),
    "start_after": ("start_before", False),
    "finish_before": ("finish_before", True),
    "finish_after": ("finish_before", False),
}
STORED_DEPENDENCIES = {"blocked_by", "start_before", "finish_before"}
INVERSE = {"blocked_by": "blocking", "start_before": "start_after", "finish_before": "finish_after"}

# Fixed "definitions" for CE's other relation types: id -> (name, outward label, inward label)
DEFINITIONS: Dict[str, Tuple[str, str, str]] = {
    "relates_to": ("Relates to", "relates to", "relates to"),
    "duplicate": ("Duplicate", "duplicate of", "duplicate of"),
    "implemented_by": ("Implemented by", "implemented by", "implements"),
}
STORED_CUSTOM = set(DEFINITIONS)
SORT = {key: index for index, key in enumerate(DEFINITIONS)}


def _error(message: str, code=status.HTTP_400_BAD_REQUEST) -> Response:
    return Response({"error": message}, status=code)


def _linkable():
    """Work items a relation may start from or point at: CE's `issue_objects` plus items still in triage (intake),
    so agents can link an intake item to related work before it's accepted. Drafts, archived and deleted items
    stay excluded."""
    return Issue.objects.filter(
        deleted_at__isnull=True, archived_at__isnull=True, project__archived_at__isnull=True, is_draft=False
    )


def _work_item(slug, project_id, work_item_id) -> Optional[Issue]:
    return _linkable().filter(pk=work_item_id, project_id=project_id, workspace__slug=slug).first()


def _serialize(issues: List[Issue], relation_types: Dict) -> List[Dict]:
    """Work items in the SDK's WorkItemWithRelationType shape."""
    ids = [issue.id for issue in issues]
    labels: Dict = {}
    for issue_id, label_id in IssueLabel.objects.filter(issue_id__in=ids).values_list("issue_id", "label_id"):
        labels.setdefault(issue_id, []).append(str(label_id))
    assignees: Dict = {}
    for issue_id, user_id in IssueAssignee.objects.filter(issue_id__in=ids).values_list("issue_id", "assignee_id"):
        assignees.setdefault(issue_id, []).append(str(user_id))
    return [
        {
            "id": str(issue.id),
            "name": issue.name,
            "sequence_id": issue.sequence_id,
            "project_id": str(issue.project_id),
            "state_id": str(issue.state_id) if issue.state_id else None,
            "priority": issue.priority,
            "type_id": str(issue.type_id) if issue.type_id else None,
            "is_epic": False,
            "label_ids": labels.get(issue.id, []),
            "assignee_ids": assignees.get(issue.id, []),
            "sort_order": issue.sort_order,
            "created_at": issue.created_at.isoformat() if issue.created_at else None,
            "updated_at": issue.updated_at.isoformat() if issue.updated_at else None,
            "created_by": str(issue.created_by_id) if issue.created_by_id else None,
            "updated_by": str(issue.updated_by_id) if issue.updated_by_id else None,
            "relation_type": relation_types.get(issue.id),
        }
        for issue in issues
    ]


def _relations(slug, work_item_id, stored_types) -> List[Tuple[str, Issue]]:
    """(type as seen from the work item, the other work item) for each relation of the given stored types."""
    rows = (
        IssueRelation.objects.filter(workspace__slug=slug, relation_type__in=stored_types)
        .filter(Q(issue_id=work_item_id) | Q(related_issue_id=work_item_id))
        .select_related("issue", "related_issue")
    )
    out = []
    for row in rows:
        forward = row.issue_id == work_item_id
        other = row.related_issue if forward else row.issue
        if other is None or other.deleted_at is not None or other.archived_at is not None:
            continue
        out.append((row.relation_type, forward, other))
    return out


def _targets(slug, work_item_id, ids) -> Tuple[Optional[List[Issue]], Optional[Response]]:
    if not isinstance(ids, list) or not ids:
        return None, _error("work_item_ids must be a non-empty list of work item ids.")
    try:
        wanted = {str(value) for value in ids}
        issues = list(_linkable().filter(workspace__slug=slug, pk__in=wanted).exclude(pk=work_item_id))
    except Exception:  # noqa: BLE001 - malformed UUIDs
        return None, _error("work_item_ids must be work item UUIDs.")
    missing = wanted - {str(issue.id) for issue in issues} - {str(work_item_id)}
    if missing:
        return None, _error(f"No work item {sorted(missing)[0]} in this workspace.", status.HTTP_404_NOT_FOUND)
    if not issues:
        return None, _error("A work item can't be related to itself.")
    return issues, None


def _activity(request, kind, *, project_id, work_item_id, relation_type, issues, current=None):
    issue_activity.delay(
        type=f"issue_relation.activity.{kind}",
        requested_data=json.dumps({"relation_type": relation_type, "issues": issues}, cls=DjangoJSONEncoder),
        actor_id=str(request.user.id),
        issue_id=str(work_item_id),
        project_id=str(project_id),
        current_instance=current,
        epoch=int(timezone.now().timestamp()),
        notification=True,
        origin=base_host(request=request, is_app=True),
    )


def _create(request, slug, project_id, work_item, stored_type, url_side_is_issue, targets, api_type) -> List[Dict]:
    project = Project.objects.get(pk=project_id)
    existing = {
        (row.issue_id, row.related_issue_id)
        for row in IssueRelation.objects.filter(workspace__slug=slug).filter(
            Q(issue_id=work_item.id, related_issue__in=targets) | Q(related_issue_id=work_item.id, issue__in=targets)
        )
    }
    new_rows = []
    for target in targets:
        if (work_item.id, target.id) in existing or (target.id, work_item.id) in existing:
            continue  # one relation per pair, as in CE
        issue_id, related_id = (work_item.id, target.id) if url_side_is_issue else (target.id, work_item.id)
        new_rows.append(
            IssueRelation(
                issue_id=issue_id,
                related_issue_id=related_id,
                relation_type=stored_type,
                project_id=project_id,
                workspace_id=project.workspace_id,
                created_by=request.user,
                updated_by=request.user,
            )
        )
    IssueRelation.objects.bulk_create(new_rows, batch_size=10, ignore_conflicts=True)
    _activity(
        request,
        "created",
        project_id=project_id,
        work_item_id=work_item.id,
        relation_type=api_type,
        issues=[str(target.id) for target in targets],
    )
    return _serialize(targets, {target.id: api_type for target in targets})


def _delete(request, slug, project_id, work_item, related_id, stored_types) -> Response:
    row = (
        IssueRelation.objects.filter(workspace__slug=slug, relation_type__in=stored_types)
        .filter(
            Q(issue_id=work_item.id, related_issue_id=related_id)
            | Q(issue_id=related_id, related_issue_id=work_item.id)
        )
        .first()
    )
    if row is None:
        return _error("These work items aren't related that way.", status.HTTP_404_NOT_FOUND)
    current = json.dumps(
        {
            "id": str(row.id),
            "issue": str(row.issue_id),
            "related_issue": str(row.related_issue_id),
            "relation_type": row.relation_type,
        },
        cls=DjangoJSONEncoder,
    )
    row.delete()
    _activity(
        request,
        "deleted",
        project_id=project_id,
        work_item_id=work_item.id,
        relation_type=row.relation_type,
        issues=[str(related_id)],
        current=current,
    )
    return Response(status=status.HTTP_204_NO_CONTENT)


class WorkItemDependenciesAPIEndpoint(BaseAPIView):
    """GET/POST /api/v1/workspaces/<slug>/projects/<project_id>/work-items/<work_item_id>/dependencies/"""

    permission_classes = [ProjectEntityPermission]

    def get(self, request, slug, project_id, work_item_id):
        if _work_item(slug, project_id, work_item_id) is None:
            return _error("Work item not found.", status.HTTP_404_NOT_FOUND)
        grouped: Dict[str, List[Issue]] = {key: [] for key in DEPENDENCY_TYPES}
        types: Dict[str, Dict] = {key: {} for key in DEPENDENCY_TYPES}
        for stored, forward, other in _relations(slug, work_item_id, STORED_DEPENDENCIES):
            key = stored if forward else INVERSE[stored]
            grouped[key].append(other)
            types[key][other.id] = key
        order = ("blocking", "blocked_by", "start_before", "start_after", "finish_before", "finish_after")
        return Response({key: _serialize(grouped[key], types[key]) for key in order})

    def post(self, request, slug, project_id, work_item_id):
        work_item = _work_item(slug, project_id, work_item_id)
        if work_item is None:
            return _error("Work item not found.", status.HTTP_404_NOT_FOUND)
        relation_type = request.data.get("relation_type")
        if relation_type not in DEPENDENCY_TYPES:
            return _error(f"relation_type must be one of: {', '.join(DEPENDENCY_TYPES)}.")
        targets, error = _targets(slug, work_item.id, request.data.get("work_item_ids"))
        if error:
            return error
        stored, url_side_is_issue = DEPENDENCY_TYPES[relation_type]
        data = _create(request, slug, project_id, work_item, stored, url_side_is_issue, targets, relation_type)
        return Response(data, status=status.HTTP_201_CREATED)


class WorkItemDependencyDetailAPIEndpoint(BaseAPIView):
    """DELETE …/work-items/<work_item_id>/dependencies/<related_work_item_id>/"""

    permission_classes = [ProjectEntityPermission]

    def delete(self, request, slug, project_id, work_item_id, related_work_item_id):
        work_item = _work_item(slug, project_id, work_item_id)
        if work_item is None:
            return _error("Work item not found.", status.HTTP_404_NOT_FOUND)
        return _delete(request, slug, project_id, work_item, related_work_item_id, STORED_DEPENDENCIES)


def _definition_for(definition_id, label) -> Tuple[Optional[str], Optional[bool], Optional[str]]:
    """(stored type, url side is the stored issue, label) or an error message in the last slot."""
    definition = DEFINITIONS.get(str(definition_id or ""))
    if definition is None:
        return (
            None,
            None,
            (
                f"relation_definition_id must be one of: {', '.join(DEFINITIONS)} "
                "(Plane Community Edition has a fixed set of relation types)."
            ),
        )
    _, outward, inward = definition
    label = str(label or "").strip().lower() or outward
    if label not in (outward, inward):
        return None, None, f"relation_definition_label for {definition_id} must be '{outward}' or '{inward}'."
    return str(definition_id), label == outward, label


class WorkItemCustomRelationsAPIEndpoint(BaseAPIView):
    """GET/POST …/work-items/<work_item_id>/work-item-relations/ for relates_to, duplicate and implemented_by."""

    permission_classes = [ProjectEntityPermission]

    def get(self, request, slug, project_id, work_item_id):
        if _work_item(slug, project_id, work_item_id) is None:
            return _error("Work item not found.", status.HTTP_404_NOT_FOUND)
        grouped: Dict[str, List[Issue]] = {}
        types: Dict[str, Dict] = {}
        for stored, forward, other in _relations(slug, work_item_id, STORED_CUSTOM):
            _, outward, inward = DEFINITIONS[stored]
            label = outward if forward else inward
            grouped.setdefault(label, []).append(other)
            types.setdefault(label, {})[other.id] = label
        return Response({label: _serialize(items, types[label]) for label, items in grouped.items()})

    def post(self, request, slug, project_id, work_item_id):
        work_item = _work_item(slug, project_id, work_item_id)
        if work_item is None:
            return _error("Work item not found.", status.HTTP_404_NOT_FOUND)
        stored, url_side_is_issue, label_or_error = _definition_for(
            request.data.get("relation_definition_id"), request.data.get("relation_definition_type")
        )
        if stored is None:
            return _error(label_or_error)
        targets, error = _targets(slug, work_item.id, request.data.get("work_item_ids"))
        if error:
            return error
        data = _create(request, slug, project_id, work_item, stored, url_side_is_issue, targets, label_or_error)
        return Response(data, status=status.HTTP_201_CREATED)


class WorkItemCustomRelationDetailAPIEndpoint(BaseAPIView):
    """DELETE …/work-items/<work_item_id>/work-item-relations/<related_work_item_id>/"""

    permission_classes = [ProjectEntityPermission]

    def delete(self, request, slug, project_id, work_item_id, related_work_item_id):
        work_item = _work_item(slug, project_id, work_item_id)
        if work_item is None:
            return _error("Work item not found.", status.HTTP_404_NOT_FOUND)
        return _delete(request, slug, project_id, work_item, related_work_item_id, STORED_CUSTOM)


def _definition(key) -> Dict:
    name, outward, inward = DEFINITIONS[key]
    return {
        "id": key,
        "name": name,
        "outward": outward,
        "inward": inward,
        "is_default": True,
        "is_active": True,
        "color": None,
        "sort_order": SORT[key],
        "created_at": None,
        "updated_at": None,
        "workspace": None,
    }


FIXED = (
    "Plane Community Edition has a fixed set of relation types and no custom definitions. Use a built-in "
    "dependency (relation_type) or one of: relates_to, duplicate, implemented_by."
)


class WorkItemRelationDefinitionsAPIEndpoint(BaseAPIView):
    """GET /api/v1/workspaces/<slug>/work-item-relation-definitions/ (fixed CE types); POST answers 400."""

    permission_classes = [WorkspaceEntityPermission]

    def get(self, request, slug):
        results = [_definition(key) for key in DEFINITIONS]
        wanted_active = request.query_params.get("is_active")
        if wanted_active == "false":
            results = []
        return Response(
            {
                "grouped_by": None,
                "sub_grouped_by": None,
                "total_count": len(results),
                "next_cursor": f"{len(results)}:1:0",
                "prev_cursor": f"{len(results)}:-1:1",
                "next_page_results": False,
                "prev_page_results": False,
                "count": len(results),
                "total_pages": 1,
                "total_results": len(results),
                "extra_stats": None,
                "results": results,
            }
        )

    def post(self, request, slug):
        return _error(FIXED)


class WorkItemRelationDefinitionDetailAPIEndpoint(BaseAPIView):
    permission_classes = [WorkspaceEntityPermission]

    def get(self, request, slug, definition_id):
        if definition_id not in DEFINITIONS:
            return _error(FIXED, status.HTTP_404_NOT_FOUND)
        return Response(_definition(definition_id))

    def patch(self, request, slug, definition_id):
        return _error(FIXED)

    def delete(self, request, slug, definition_id):
        return _error(FIXED)
