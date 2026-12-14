# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Workspace agent members, their scoped tokens and the agent queue (D1, D3, D4), session auth.

Managing agents and tokens needs a workspace admin. The queue is readable by workspace members,
limited to the projects they belong to."""

import uuid

from rest_framework import status
from rest_framework.response import Response

from plane.db.models import APIToken, ProjectMember, WorkspaceMember
from plane.integrations.agents.members import (
    AgentError,
    agent_project_ids,
    create_agent,
    deactivate_agent,
    update_agent,
    workspace_projects,
)
from plane.integrations.agents.queue import build_queue
from plane.integrations.agents.tokens import TokenScopeError, create_agent_token, serialize_token
from plane.integrations.api.views import ADMIN, SessionAPIView, forbidden, workspace_role
from plane.integrations.models import IntegrationAgent, IntegrationAgentTokenScope


def is_uuid(value) -> bool:
    try:
        uuid.UUID(str(value))
    except (TypeError, ValueError):
        return False
    return True


def bad_request(message: str) -> Response:
    return Response({"error": message}, status=status.HTTP_400_BAD_REQUEST)


def serialize_agent(agent, *, project_ids=None) -> dict:
    bot = agent.bot_user
    return {
        "id": str(agent.id),
        "name": agent.name,
        "slug": agent.slug,
        "github_logins": list(agent.github_logins or []),
        "is_active": agent.is_active,
        "owner_id": str(agent.owner_id) if agent.owner_id else None,
        "bot_user": {
            "id": str(bot.id),
            "display_name": bot.display_name,
            "avatar_url": bot.avatar_url,
        },
        "project_ids": agent_project_ids(agent) if project_ids is None else project_ids,
        "active_token_count": APIToken.objects.filter(
            user_id=agent.bot_user_id, is_active=True, integration_agent_scope__isnull=False
        ).count(),
        "created_at": agent.created_at,
        "updated_at": agent.updated_at,
    }


def _owner(workspace, owner_id):
    if not owner_id:
        return None
    member = (
        WorkspaceMember.objects.filter(workspace=workspace, member_id=owner_id, is_active=True, member__is_bot=False)
        .select_related("member")
        .first()
    )
    if member is None:
        raise AgentError("owner_id must be an active (human) member of this workspace.")
    return member.member


def _admin_workspace(request, slug):
    workspace, role = workspace_role(request.user, slug)
    return workspace if role == ADMIN else None


def _agent(workspace, pk):
    return IntegrationAgent.objects.filter(workspace=workspace, pk=pk).select_related("bot_user").first()


def _not_found():
    return Response({"error": "Agent not found."}, status=status.HTTP_404_NOT_FOUND)


class WorkspaceAgentsEndpoint(SessionAPIView):
    """GET/POST /api/integrations/workspaces/<slug>/agents/"""

    def get(self, request, slug):
        workspace = _admin_workspace(request, slug)
        if workspace is None:
            return forbidden()
        agents = IntegrationAgent.objects.filter(workspace=workspace).select_related("bot_user")
        return Response([serialize_agent(agent) for agent in agents])

    def post(self, request, slug):
        workspace = _admin_workspace(request, slug)
        if workspace is None:
            return forbidden()
        data = request.data
        try:
            owner = _owner(workspace, data.get("owner_id")) or request.user
            agent = create_agent(
                workspace,
                name=data.get("name"),
                slug=data.get("slug") or "",
                github_logins=data.get("github_logins"),
                owner=owner,
                projects=workspace_projects(workspace, data.get("project_ids") or []),
            )
        except AgentError as exc:
            return bad_request(str(exc))
        return Response(serialize_agent(agent), status=status.HTTP_201_CREATED)


class WorkspaceAgentDetailEndpoint(SessionAPIView):
    """GET/PATCH/DELETE /api/integrations/workspaces/<slug>/agents/<pk>/ (DELETE deactivates)."""

    def get(self, request, slug, pk):
        workspace = _admin_workspace(request, slug)
        if workspace is None:
            return forbidden()
        agent = _agent(workspace, pk)
        return Response(serialize_agent(agent)) if agent else _not_found()

    def patch(self, request, slug, pk):
        workspace = _admin_workspace(request, slug)
        if workspace is None:
            return forbidden()
        agent = _agent(workspace, pk)
        if agent is None:
            return _not_found()
        data = request.data
        try:
            agent = update_agent(
                agent,
                name=data.get("name"),
                github_logins=data.get("github_logins"),
                owner=_owner(workspace, data.get("owner_id")),
                projects=workspace_projects(workspace, data["project_ids"]) if "project_ids" in data else None,
                is_active=data.get("is_active"),
            )
        except AgentError as exc:
            return bad_request(str(exc))
        return Response(serialize_agent(agent))

    def delete(self, request, slug, pk):
        workspace = _admin_workspace(request, slug)
        if workspace is None:
            return forbidden()
        agent = _agent(workspace, pk)
        if agent is None:
            return _not_found()
        deactivate_agent(agent)
        return Response(status=status.HTTP_204_NO_CONTENT)


class WorkspaceAgentTokensEndpoint(SessionAPIView):
    """GET/POST /api/integrations/workspaces/<slug>/agents/<pk>/tokens/

    POST {project_ids: [...], scopes?: [...], expires_in_days?: 30, label?: ""} returns the token
    value once, in "token"."""

    def get(self, request, slug, pk):
        workspace = _admin_workspace(request, slug)
        if workspace is None:
            return forbidden()
        agent = _agent(workspace, pk)
        if agent is None:
            return _not_found()
        scopes = IntegrationAgentTokenScope.objects.filter(agent=agent).select_related("token")
        return Response([serialize_token(scope) for scope in scopes])

    def post(self, request, slug, pk):
        workspace = _admin_workspace(request, slug)
        if workspace is None:
            return forbidden()
        agent = _agent(workspace, pk)
        if agent is None:
            return _not_found()
        data = request.data
        try:
            _, scope = create_agent_token(
                agent,
                projects=workspace_projects(workspace, data.get("project_ids") or []),
                scopes=data.get("scopes"),
                expires_in_days=data.get("expires_in_days"),
                label=data.get("label") or "",
                created_by=request.user,
            )
        except (AgentError, TokenScopeError) as exc:
            return bad_request(str(exc))
        return Response(serialize_token(scope, include_secret=True), status=status.HTTP_201_CREATED)


class WorkspaceAgentTokenDetailEndpoint(SessionAPIView):
    """DELETE /api/integrations/workspaces/<slug>/agents/<pk>/tokens/<token_id>/ revokes the token."""

    def delete(self, request, slug, pk, token_id):
        workspace = _admin_workspace(request, slug)
        if workspace is None:
            return forbidden()
        scope = IntegrationAgentTokenScope.objects.filter(
            workspace=workspace, agent_id=pk, token_id=token_id
        ).select_related("token")
        scope = scope.first()
        if scope is None:
            return Response({"error": "Token not found."}, status=status.HTTP_404_NOT_FOUND)
        APIToken.objects.filter(pk=scope.token_id).update(is_active=False)
        return Response(status=status.HTTP_204_NO_CONTENT)


def visible_project_ids(user, workspace, role):
    """Projects the user can see: every project for workspace admins, else their projects."""
    if role == ADMIN:
        return None
    return list(
        ProjectMember.objects.filter(workspace=workspace, member=user, is_active=True).values_list(
            "project_id", flat=True
        )
    )


class WorkspaceAgentQueueEndpoint(SessionAPIView):
    """GET /api/integrations/workspaces/<slug>/agents/queue/?project_id=&agent_id=&include_closed=

    Open work items queued for agents, with their linked pull requests, plus the active agents."""

    def get(self, request, slug):
        workspace, role = workspace_role(request.user, slug)
        if workspace is None:
            return forbidden()
        project_ids = visible_project_ids(request.user, workspace, role)
        project_id = request.query_params.get("project_id")
        agent_id = request.query_params.get("agent_id")
        if not all(is_uuid(value) for value in (project_id, agent_id) if value):
            return bad_request("project_id and agent_id must be UUIDs.")
        if project_id:
            if project_ids is not None and project_id not in {str(pid) for pid in project_ids}:
                return forbidden()
            project_ids = [project_id]
        agents = IntegrationAgent.objects.filter(workspace=workspace, is_active=True).select_related("bot_user")
        return Response(
            {
                "agents": [
                    {"id": str(a.id), "name": a.name, "slug": a.slug, "bot_user_id": str(a.bot_user_id)} for a in agents
                ],
                "items": build_queue(
                    workspace.id,
                    project_ids=project_ids,
                    agent_ids=[agent_id] if agent_id else None,
                    include_unassigned=not agent_id,
                    include_closed=request.query_params.get("include_closed") in ("1", "true"),
                ),
            }
        )
