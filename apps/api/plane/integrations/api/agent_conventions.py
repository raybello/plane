# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""E1/E2 endpoints: the rendered agent conventions block and the per-repository AGENTS.md sync.

Session (web app):
    GET   /api/integrations/workspaces/<slug>/github/agent-conventions/[?repository=<id>]
    PATCH /api/integrations/workspaces/<slug>/github/agent-conventions/repositories/<id>/  {"enabled": bool}
    POST  /api/integrations/workspaces/<slug>/github/agent-conventions/sync/  {"repository_id"?: id}
API key (X-API-Key):
    GET   /api/v1/workspaces/<slug>/agent-conventions/[?repository=<owner/name>][&raw=1]
"""

import uuid

from django.http import HttpResponse
from django.urls import path
from rest_framework import status
from rest_framework.response import Response

from plane.api.views.base import BaseAPIView
from plane.integrations.agents.agents_md import (
    BRANCH,
    enabled_repository_ids,
    get_status,
    schedule_sync,
    set_repository_enabled,
)
from plane.integrations.agents.conventions import conventions_payload, project_map
from plane.integrations.api.views import ADMIN, SessionAPIView, forbidden, workspace_role
from plane.integrations.models import IntegrationRepository


def _repositories(workspace):
    return IntegrationRepository.objects.filter(
        workspace=workspace, removed_at__isnull=True, is_archived=False
    ).select_related("installation")


def _find_repository(workspace, value):
    """A connected repository by id or by `owner/name`."""
    value = str(value or "").strip()
    if not value:
        return None
    try:
        return _repositories(workspace).filter(pk=uuid.UUID(value)).first()
    except ValueError:
        return _repositories(workspace).filter(full_name__iexact=value).first()


def _repository_rows(workspace):
    enabled = set(enabled_repository_ids(workspace.id))
    statuses = get_status(workspace.id)
    keys_by_repo = {}
    for row in project_map(workspace):
        for name in row["repositories"]:
            keys_by_repo.setdefault(name, []).append(row["identifier"])
    return [
        {
            "id": str(repo.id),
            "full_name": repo.full_name,
            "default_branch": repo.default_branch,
            "projects": keys_by_repo.get(repo.full_name, []),
            "enabled": str(repo.id) in enabled,
            # GitHub reports the installation's granted permissions; the sync needs contents: write.
            "contents_permission": (repo.installation.permissions or {}).get("contents", ""),
            "status": statuses.get(str(repo.id)),
        }
        for repo in _repositories(workspace).order_by("full_name")
    ]


class WorkspaceAgentConventionsEndpoint(SessionAPIView):
    def get(self, request, slug):
        workspace, role = workspace_role(request.user, slug)
        if workspace is None:
            return forbidden()
        repository = None
        if request.query_params.get("repository"):
            repository = _find_repository(workspace, request.query_params["repository"])
            if repository is None:
                return Response(
                    {"error": "That repository isn't connected to this workspace."}, status=status.HTTP_404_NOT_FOUND
                )
        return Response(
            {
                **conventions_payload(workspace, repository),
                "is_admin": role == ADMIN,
                "branch": BRANCH,
                "repositories": _repository_rows(workspace),
            }
        )


class WorkspaceAgentConventionsRepositoryEndpoint(SessionAPIView):
    def patch(self, request, slug, pk):
        workspace, role = workspace_role(request.user, slug)
        if role != ADMIN:
            return forbidden()
        repository = _repositories(workspace).filter(pk=pk).first()
        if repository is None:
            return Response(
                {"error": "That repository isn't connected to this workspace."}, status=status.HTTP_404_NOT_FOUND
            )
        enabled = request.data.get("enabled")
        if not isinstance(enabled, bool):
            return Response({"error": 'Send {"enabled": true} or false.'}, status=status.HTTP_400_BAD_REQUEST)
        # Saving the setting queues the sync (signals.py); a newly enabled repository has no status yet, so it runs.
        set_repository_enabled(workspace.id, repository.id, enabled)
        row = next(item for item in _repository_rows(workspace) if item["id"] == str(repository.id))
        return Response(row)


class WorkspaceAgentConventionsSyncEndpoint(SessionAPIView):
    def post(self, request, slug):
        workspace, role = workspace_role(request.user, slug)
        if role != ADMIN:
            return forbidden()
        enabled = set(enabled_repository_ids(workspace.id))
        repository_id = request.data.get("repository_id")
        if repository_id:
            repository = _find_repository(workspace, repository_id)
            if repository is None or str(repository.id) not in enabled:
                return Response(
                    {"error": "Turn on the AGENTS.md sync for that repository first."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            ids = [str(repository.id)]
        else:
            if not enabled:
                return Response(
                    {"error": "Turn on the AGENTS.md sync for at least one repository first."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            ids = sorted(enabled)
        schedule_sync(workspace.id, repository_ids=ids, force=True)
        return Response({"status": "scheduled", "repository_ids": ids}, status=status.HTTP_202_ACCEPTED)


class AgentConventionsPublicAPIEndpoint(BaseAPIView):
    """GET /api/v1/workspaces/<slug>/agent-conventions/ — the rendered block for API-key clients."""

    def get(self, request, slug):
        workspace, _ = workspace_role(request.user, slug)
        if workspace is None:
            return Response(
                {"error": "You don't have permission to access this workspace. Check the slug and your API token."},
                status=status.HTTP_403_FORBIDDEN,
            )
        repository = None
        if request.query_params.get("repository"):
            repository = _find_repository(workspace, request.query_params["repository"])
            if repository is None:
                return Response(
                    {
                        "error": "That repository isn't connected to this workspace. "
                        "Pass `owner/name` of a repository the GitHub App can access, or leave it out."
                    },
                    status=status.HTTP_404_NOT_FOUND,
                )
        payload = conventions_payload(workspace, repository)
        if request.query_params.get("raw") in ("1", "true", "yes"):
            return HttpResponse(payload["markdown"], content_type="text/markdown; charset=utf-8")
        return Response(payload)


public_urlpatterns = [
    path(
        "workspaces/<str:slug>/agent-conventions/",
        AgentConventionsPublicAPIEndpoint.as_view(http_method_names=["get"]),
        name="public-agent-conventions",
    ),
]
