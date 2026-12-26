# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Workspace-wide work item list and count for the MCP `workitem list` (no project_id) and `workitem count`.

- `GET /api/v1/workspaces/<slug>/work-items/?pql=&order_by=&per_page=&cursor=&fields=&expand=` pages through the
  work items of every project the caller can see (CE's guest rules apply), in the project list's envelope.
- `GET /api/v1/workspaces/<slug>/work-items/count/?pql=&group_by=&sub_group_by=` answers the SDK's
  `WorkItemGroupedCountResponse`.

Both take PQL (`plane/integrations/compat/pql.py`); structured `filters` are refused with 400.
"""

from django.db.models import Case, CharField, Exists, Max, OuterRef, Value, When
from rest_framework import status
from rest_framework.response import Response

from plane.api.serializers import IssueSerializer
from plane.api.views.base import BaseAPIView
from plane.app.permissions import WorkspaceEntityPermission
from plane.db.models import Issue, Workspace
from plane.integrations.compat.pql import (
    GROUP_BY_VALUES,
    PQLError,
    compile_pql,
    default_work_items,
    grouped_counts,
)
from plane.utils.order_queryset import ISSUE_ORDER_BY_ALLOWLIST, sanitize_order_by

FILTERS_UNSUPPORTED = (
    "Structured filters are not supported on this Plane edition; pass a PQL query in the pql parameter instead."
)
PRIORITY_ORDER = ["urgent", "high", "medium", "low", "none"]
STATE_ORDER = ["backlog", "unstarted", "started", "completed", "cancelled"]


def filters_rejected(request):
    """400 for `filters=` (PQL is the supported filter language), else None."""
    if request.GET.get("filters"):
        return Response(
            {"error": FILTERS_UNSUPPORTED, "filters": FILTERS_UNSUPPORTED, "unsupported_parameters": ["filters"]},
            status=status.HTTP_400_BAD_REQUEST,
        )
    return None


def pql_work_items(request, workspace):
    """The work items a request covers: its PQL query's set, or the default list set. Raises PQLError."""
    text = request.GET.get("pql", "").strip()
    if not text:
        return default_work_items()
    return compile_pql(text, user=request.user, workspace=workspace).work_items()


def visible_work_items(request, slug):
    """`pql_work_items` limited to the workspace and to what the caller may view. Raises PQLError."""
    from plane.api.views.issue import visible_issue_q

    workspace = Workspace.objects.get(slug=slug)
    visible = Issue.objects.filter(id=OuterRef("id")).filter(visible_issue_q(request.user))
    return pql_work_items(request, workspace).filter(workspace=workspace).filter(Exists(visible))


def order_work_items(queryset, order_by_param):
    """The project list's ordering (CE's IssueListCreateAPIEndpoint.get), for an allowlisted order_by."""
    if order_by_param in ("priority", "-priority"):
        order = PRIORITY_ORDER if order_by_param == "priority" else PRIORITY_ORDER[::-1]
        return queryset.annotate(
            priority_order=Case(
                *[When(priority=p, then=Value(i)) for i, p in enumerate(order)], output_field=CharField()
            )
        ).order_by("priority_order")
    if order_by_param in ("state__name", "state__group", "-state__name", "-state__group"):
        order = STATE_ORDER if not order_by_param.startswith("-") else STATE_ORDER[::-1]
        return queryset.annotate(
            state_order=Case(
                *[When(state__group=group, then=Value(i)) for i, group in enumerate(order)],
                default=Value(len(order)),
                output_field=CharField(),
            )
        ).order_by("state_order")
    if order_by_param.lstrip("-") in ("labels__name", "assignees__first_name"):
        descending = order_by_param.startswith("-")
        return queryset.annotate(max_values=Max(order_by_param.lstrip("-"))).order_by(
            "-max_values" if descending else "max_values"
        )
    return queryset.order_by(order_by_param)


class WorkspaceWorkItemsAPIEndpoint(BaseAPIView):
    """GET /api/v1/workspaces/<slug>/work-items/"""

    model = Issue
    permission_classes = [WorkspaceEntityPermission]
    use_read_replica = True

    def get(self, request, slug):
        rejected = filters_rejected(request)
        if rejected:
            return rejected
        try:
            issues = visible_work_items(request, slug)
        except PQLError as exc:
            return exc.response()
        external_id, external_source = request.GET.get("external_id"), request.GET.get("external_source")
        if external_id and external_source:
            issues = issues.filter(external_id=external_id, external_source=external_source)
        issues = issues.select_related("project", "workspace", "state", "parent").prefetch_related(
            "assignees", "labels"
        )
        order_by_param = sanitize_order_by(
            request.GET.get("order_by", "-created_at"), ISSUE_ORDER_BY_ALLOWLIST, default="-created_at"
        )
        return self.paginate(
            request=request,
            queryset=order_work_items(issues, order_by_param),
            total_count_queryset=issues,
            on_results=lambda page: IssueSerializer(
                page, many=True, fields=self.fields, expand=self.expand, context={"request": request}
            ).data,
        )


class WorkspaceWorkItemCountAPIEndpoint(BaseAPIView):
    """GET /api/v1/workspaces/<slug>/work-items/count/"""

    model = Issue
    permission_classes = [WorkspaceEntityPermission]
    use_read_replica = True

    def get(self, request, slug):
        rejected = filters_rejected(request)
        if rejected:
            return rejected
        group_by = request.GET.get("group_by", "").strip() or None
        sub_group_by = request.GET.get("sub_group_by", "").strip() or None
        for name, value in (("group_by", group_by), ("sub_group_by", sub_group_by)):
            if value and value not in GROUP_BY_VALUES:
                message = f"Invalid {name} {value!r}; use one of {', '.join(GROUP_BY_VALUES)}"
                return Response({"error": message, name: message}, status=status.HTTP_400_BAD_REQUEST)
        if sub_group_by and not group_by:
            message = "sub_group_by needs group_by"
            return Response({"error": message, "sub_group_by": message}, status=status.HTTP_400_BAD_REQUEST)
        try:
            issues = visible_work_items(request, slug)
        except PQLError as exc:
            return exc.response()
        try:
            return Response(grouped_counts(issues, group_by, sub_group_by))
        except PQLError as exc:  # a grouping key CE has no data for (milestone_id, release_work_items__release_id)
            key = "sub_group_by" if sub_group_by and sub_group_by in exc.message else "group_by"
            return Response({"error": exc.message, key: exc.message}, status=status.HTTP_400_BAD_REQUEST)
