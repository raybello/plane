# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""CE compatibility routes for the upstream Plane SDK / MCP server, mounted under /api/v1/."""

from django.urls import path

from plane.integrations.compat import estimates, pages, relations, worklogs
from plane.integrations.compat import features, milestones, work_item_types
from plane.integrations.compat import work_item_query

WORK_ITEM = "workspaces/<str:slug>/projects/<uuid:project_id>/work-items/<uuid:work_item_id>"
PROJECT = "workspaces/<str:slug>/projects/<uuid:project_id>"

urlpatterns = [
    path(
        f"{WORK_ITEM}/dependencies/",
        relations.WorkItemDependenciesAPIEndpoint.as_view(http_method_names=["get", "post"]),
        name="compat-work-item-dependencies",
    ),
    path(
        f"{WORK_ITEM}/dependencies/<uuid:related_work_item_id>/",
        relations.WorkItemDependencyDetailAPIEndpoint.as_view(http_method_names=["delete"]),
        name="compat-work-item-dependency-detail",
    ),
    path(
        f"{WORK_ITEM}/work-item-relations/",
        relations.WorkItemCustomRelationsAPIEndpoint.as_view(http_method_names=["get", "post"]),
        name="compat-work-item-relations",
    ),
    path(
        f"{WORK_ITEM}/work-item-relations/<uuid:related_work_item_id>/",
        relations.WorkItemCustomRelationDetailAPIEndpoint.as_view(http_method_names=["delete"]),
        name="compat-work-item-relation-detail",
    ),
    path(
        "workspaces/<str:slug>/work-item-relation-definitions/",
        relations.WorkItemRelationDefinitionsAPIEndpoint.as_view(http_method_names=["get", "post"]),
        name="compat-work-item-relation-definitions",
    ),
    path(
        "workspaces/<str:slug>/work-item-relation-definitions/<str:definition_id>/",
        relations.WorkItemRelationDefinitionDetailAPIEndpoint.as_view(http_method_names=["get", "patch", "delete"]),
        name="compat-work-item-relation-definition-detail",
    ),
    path(
        f"{WORK_ITEM}/worklogs/",
        worklogs.WorkItemWorkLogsAPIEndpoint.as_view(http_method_names=["get", "post"]),
        name="compat-work-item-worklogs",
    ),
    path(
        f"{WORK_ITEM}/worklogs/<uuid:work_log_id>/",
        worklogs.WorkItemWorkLogDetailAPIEndpoint.as_view(http_method_names=["patch", "delete"]),
        name="compat-work-item-worklog-detail",
    ),
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/total-worklogs/",
        worklogs.ProjectWorkLogSummaryAPIEndpoint.as_view(http_method_names=["get"]),
        name="compat-project-total-worklogs",
    ),
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/pages/",
        pages.ProjectPagesAPIEndpoint.as_view(http_method_names=["get", "post"]),
        name="compat-project-pages",
    ),
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/pages/<uuid:page_id>/",
        pages.ProjectPageDetailAPIEndpoint.as_view(http_method_names=["get", "put", "patch", "delete"]),
        name="compat-project-page-detail",
    ),
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/pages/<uuid:page_id>/archive/",
        pages.ProjectPageArchiveAPIEndpoint.as_view(http_method_names=["post", "delete"]),
        name="compat-project-page-archive",
    ),
    path(
        f"{WORK_ITEM}/pages/",
        pages.WorkItemPagesAPIEndpoint.as_view(http_method_names=["get", "post"]),
        name="compat-work-item-pages",
    ),
    path(
        f"{WORK_ITEM}/pages/<uuid:work_item_page_id>/",
        pages.WorkItemPageDetailAPIEndpoint.as_view(http_method_names=["delete"]),
        name="compat-work-item-page-detail",
    ),
    path("workspaces/<str:slug>/pages/", pages.WorkspacePagesAPIEndpoint.as_view(), name="compat-workspace-pages"),
    path(
        "workspaces/<str:slug>/pages/<str:page_id>/",
        pages.WorkspacePagesAPIEndpoint.as_view(),
        name="compat-workspace-page-detail",
    ),
    path(
        "workspaces/<str:slug>/pages/<str:page_id>/archive/",
        pages.WorkspacePagesAPIEndpoint.as_view(),
        name="compat-workspace-page-archive",
    ),
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/estimates/",
        estimates.ProjectEstimateAPIEndpoint.as_view(http_method_names=["get", "post", "patch", "delete"]),
        name="compat-project-estimate",
    ),
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/estimates/<uuid:estimate_id>/estimate-points/",
        estimates.EstimatePointsAPIEndpoint.as_view(http_method_names=["get", "post"]),
        name="compat-estimate-points",
    ),
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/estimates/<uuid:estimate_id>/estimate-points/"
        "<uuid:estimate_point_id>/",
        estimates.EstimatePointDetailAPIEndpoint.as_view(http_method_names=["patch", "delete"]),
        name="compat-estimate-point-detail",
    ),
    # PQL: workspace-wide work item list and count (work_item_query.py)
    path(
        "workspaces/<str:slug>/work-items/",
        work_item_query.WorkspaceWorkItemsAPIEndpoint.as_view(http_method_names=["get"]),
        name="compat-workspace-work-items",
    ),
    path(
        "workspaces/<str:slug>/work-items/count/",
        work_item_query.WorkspaceWorkItemCountAPIEndpoint.as_view(http_method_names=["get"]),
        name="compat-workspace-work-item-count",
    ),
]

# Work item types (epics), project/workspace features and milestones.
urlpatterns += [
    path(
        f"{PROJECT}/work-item-types/",
        work_item_types.ProjectWorkItemTypesAPIEndpoint.as_view(http_method_names=["get", "post"]),
        name="compat-project-work-item-types",
    ),
    path(
        f"{PROJECT}/work-item-types/<uuid:type_id>/",
        work_item_types.ProjectWorkItemTypeDetailAPIEndpoint.as_view(http_method_names=["get", "patch", "delete"]),
        name="compat-project-work-item-type-detail",
    ),
    path(
        f"{PROJECT}/import-work-item-types/",
        work_item_types.ImportWorkItemTypesAPIEndpoint.as_view(http_method_names=["post"]),
        name="compat-project-import-work-item-types",
    ),
    path(
        "workspaces/<str:slug>/work-item-types/",
        work_item_types.WorkspaceWorkItemTypesAPIEndpoint.as_view(http_method_names=["get", "post"]),
        name="compat-workspace-work-item-types",
    ),
    path(
        "workspaces/<str:slug>/work-item-types/<uuid:type_id>/",
        work_item_types.WorkspaceWorkItemTypeDetailAPIEndpoint.as_view(http_method_names=["get", "patch", "delete"]),
        name="compat-workspace-work-item-type-detail",
    ),
    path(
        f"{PROJECT}/features/",
        features.ProjectFeaturesAPIEndpoint.as_view(http_method_names=["get", "patch"]),
        name="compat-project-features",
    ),
    path(
        "workspaces/<str:slug>/features/",
        features.WorkspaceFeaturesAPIEndpoint.as_view(http_method_names=["get", "patch"]),
        name="compat-workspace-features",
    ),
    path(
        f"{PROJECT}/milestones/",
        milestones.MilestonesAPIEndpoint.as_view(http_method_names=["get", "post"]),
        name="compat-project-milestones",
    ),
    path(
        f"{PROJECT}/milestones/<uuid:milestone_id>/",
        milestones.MilestoneDetailAPIEndpoint.as_view(http_method_names=["get", "patch", "delete"]),
        name="compat-project-milestone-detail",
    ),
    path(
        f"{PROJECT}/milestones/<uuid:milestone_id>/work-items/",
        milestones.MilestoneWorkItemsAPIEndpoint.as_view(http_method_names=["get", "post", "delete"]),
        name="compat-project-milestone-work-items",
    ),
]
