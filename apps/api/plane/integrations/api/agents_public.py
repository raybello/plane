# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Public REST API (/api/v1/) for agent members and their queues (D1, D4), X-API-Key auth.

GET workspaces/<slug>/agents/                  active agents of the workspace
GET workspaces/<slug>/agents/<agent>/queue/    open work items queued for an agent

<agent> is the agent's slug or id, or "me" for the agent whose token makes the call. Results only
include projects the caller is a member of, and an agent token's projects."""

from django.urls import path
from rest_framework import status
from rest_framework.response import Response

from plane.api.views.base import BaseAPIView
from plane.integrations.agents.identity import get_agent_for_user
from plane.integrations.agents.queue import build_queue, serialize_agent_brief
from plane.integrations.agents.tokens import request_scope
from plane.integrations.api.agents import is_uuid, visible_project_ids
from plane.integrations.api.views import workspace_role
from plane.integrations.models import IntegrationAgent


def _no_workspace():
    return Response({"error": "You don't have permission to access this workspace."}, status=status.HTTP_403_FORBIDDEN)


def _scoped_project_ids(request, user, workspace, role):
    project_ids = visible_project_ids(user, workspace, role)
    scope = request_scope(request)
    if scope is not None:
        allowed = set(scope.project_ids or [])
        if project_ids is None:
            return sorted(allowed)
        return [pid for pid in project_ids if str(pid) in allowed]
    return project_ids


class WorkspaceAgentsPublicAPIEndpoint(BaseAPIView):
    def get(self, request, slug):
        workspace, _ = workspace_role(request.user, slug)
        if workspace is None:
            return _no_workspace()
        agents = IntegrationAgent.objects.filter(workspace=workspace, is_active=True)
        return Response(
            [{**serialize_agent_brief(agent), "github_logins": list(agent.github_logins or [])} for agent in agents]
        )


class AgentQueuePublicAPIEndpoint(BaseAPIView):
    def get(self, request, slug, agent):
        workspace, role = workspace_role(request.user, slug)
        if workspace is None:
            return _no_workspace()
        agents = IntegrationAgent.objects.filter(workspace=workspace, is_active=True)
        if agent == "me":
            found = get_agent_for_user(request.user)
            if found is None or found.workspace_id != workspace.id:
                return Response(
                    {"error": "'me' only works with an agent token. Use the agent's slug instead."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        else:
            found = (agents.filter(pk=agent) if is_uuid(agent) else agents.filter(slug=agent)).first()
            if found is None:
                slugs = ", ".join(agents.values_list("slug", flat=True)) or "none registered"
                return Response(
                    {"error": f"No active agent '{agent}' in this workspace. Agents: {slugs}."},
                    status=status.HTTP_404_NOT_FOUND,
                )
        project_ids = _scoped_project_ids(request, request.user, workspace, role)
        return Response(
            {
                "agent": serialize_agent_brief(found),
                "items": build_queue(
                    workspace.id,
                    project_ids=project_ids,
                    agent_ids=[found.id],
                    include_unassigned=request.query_params.get("include_unassigned") in ("1", "true"),
                    include_closed=request.query_params.get("include_closed") in ("1", "true"),
                ),
            }
        )


urlpatterns = [
    path(
        "workspaces/<str:slug>/agents/",
        WorkspaceAgentsPublicAPIEndpoint.as_view(http_method_names=["get"]),
        name="public-workspace-agents",
    ),
    path(
        "workspaces/<str:slug>/agents/<str:agent>/queue/",
        AgentQueuePublicAPIEndpoint.as_view(http_method_names=["get"]),
        name="public-agent-queue",
    ),
]
