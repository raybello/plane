# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""CE compatibility routes for the upstream Plane SDK / MCP server, mounted under /api/v1/."""

from django.urls import path

from plane.integrations.compat import relations, worklogs

WORK_ITEM = "workspaces/<str:slug>/projects/<uuid:project_id>/work-items/<uuid:work_item_id>"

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
]
