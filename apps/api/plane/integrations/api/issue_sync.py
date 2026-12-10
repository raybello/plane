# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Issue sync mappings (repo <-> project) and on-demand "create GitHub issue"."""

from rest_framework import status
from rest_framework.response import Response

from plane.db.models import Issue, Project, ProjectMember, State
from plane.integrations.api.views import ADMIN, SessionAPIView, forbidden, workspace_role
from plane.integrations.constants import SyncDirection, SyncTrigger
from plane.integrations.github.errors import GitHubError
from plane.integrations.github.issue_sync import (
    DEFAULT_FIELD_MAP,
    INBOUND,
    OUTBOUND,
    create_on_github,
    sync_link,
)
from plane.integrations.models import IntegrationRepoProjectMapping, IntegrationRepository

STATE_KEYS = ("open", "completed", "not_planned", "duplicate")
MILESTONE_MODES = ("none", "module", "cycle")


def serialize_mapping(mapping):
    return {
        "id": str(mapping.id),
        "repository": {"id": str(mapping.repository_id), "full_name": mapping.repository.full_name},
        "project": {
            "id": str(mapping.project_id),
            "name": mapping.project.name,
            "identifier": mapping.project.identifier,
        },
        "direction": mapping.issue_sync_direction,
        "trigger": mapping.issue_sync_trigger,
        "state_map": mapping.state_map or {},
        "field_map": {**DEFAULT_FIELD_MAP, **(mapping.field_map or {})},
        "created_at": mapping.created_at,
    }


def _clean(data, workspace, mapping=None):
    """Validate a create/update payload. Returns (values, error)."""
    values = {}
    if mapping is None:
        repository = IntegrationRepository.objects.filter(
            workspace=workspace, pk=data.get("repository_id"), removed_at__isnull=True
        ).first()
        project = Project.objects.filter(workspace=workspace, pk=data.get("project_id")).first()
        if repository is None or project is None:
            return None, "Choose a connected repository and a project."
        values.update(repository=repository, project=project)
    else:
        repository, project = mapping.repository, mapping.project

    direction = data.get("direction", mapping.issue_sync_direction if mapping else SyncDirection.BIDIRECTIONAL)
    trigger = data.get("trigger", mapping.issue_sync_trigger if mapping else SyncTrigger.ALL)
    if direction not in SyncDirection.values or trigger not in SyncTrigger.values:
        return None, "Unknown direction or trigger."
    if direction in INBOUND:
        clash = IntegrationRepoProjectMapping.objects.filter(
            repository=repository, issue_sync_direction__in=INBOUND
        ).exclude(pk=mapping.pk if mapping else None)
        if clash.exists():
            return None, f"{repository.full_name} already brings its issues into another project."

    state_map = data.get("state_map", mapping.state_map if mapping else {}) or {}
    state_ids = {str(pk) for pk in State.objects.filter(project=project).values_list("id", flat=True)}
    state_map = {key: value for key, value in state_map.items() if key in STATE_KEYS and value}
    if any(str(value) not in state_ids for value in state_map.values()):
        return None, "Every mapped state must belong to the project."

    field_map = {**DEFAULT_FIELD_MAP, **(mapping.field_map if mapping else {}), **(data.get("field_map") or {})}
    field_map = {key: field_map[key] for key in DEFAULT_FIELD_MAP}
    if field_map["milestone"] not in MILESTONE_MODES:
        return None, "Milestones sync to 'module', 'cycle' or 'none'."
    for key in ("labels", "assignees", "priority", "parent", "comments"):
        field_map[key] = bool(field_map[key])

    values.update(issue_sync_direction=direction, issue_sync_trigger=trigger, state_map=state_map, field_map=field_map)
    return values, None


class IssueSyncMappingsEndpoint(SessionAPIView):
    def get(self, request, slug):
        workspace, role = workspace_role(request.user, slug)
        if role != ADMIN:
            return forbidden()
        mappings = (
            IntegrationRepoProjectMapping.objects.filter(workspace=workspace)
            .exclude(issue_sync_direction=SyncDirection.NONE)
            .select_related("repository", "project")
            .order_by("created_at")
        )
        projects = Project.objects.filter(workspace=workspace, archived_at__isnull=True).order_by("name")
        states = {}
        for state in State.objects.filter(project__in=projects).order_by("sequence"):
            states.setdefault(str(state.project_id), []).append(
                {"id": str(state.id), "name": state.name, "group": state.group}
            )
        return Response(
            {
                "mappings": [serialize_mapping(mapping) for mapping in mappings],
                "repositories": [
                    {"id": str(repo.id), "full_name": repo.full_name}
                    for repo in IntegrationRepository.objects.filter(
                        workspace=workspace, removed_at__isnull=True
                    ).order_by("full_name")
                ],
                "projects": [
                    {"id": str(p.id), "name": p.name, "identifier": p.identifier, "states": states.get(str(p.id), [])}
                    for p in projects
                ],
            }
        )

    def post(self, request, slug):
        workspace, role = workspace_role(request.user, slug)
        if role != ADMIN:
            return forbidden()
        values, error = _clean(request.data, workspace)
        if error:
            return Response({"error": error}, status=status.HTTP_400_BAD_REQUEST)
        mapping = IntegrationRepoProjectMapping.objects.filter(
            repository=values["repository"], project=values["project"]
        ).first()
        if mapping is None:
            mapping = IntegrationRepoProjectMapping(repository=values.pop("repository"), project=values.pop("project"))
        else:
            values.pop("repository"), values.pop("project")
        for key, value in values.items():
            setattr(mapping, key, value)
        mapping.save()
        return Response(serialize_mapping(mapping), status=status.HTTP_201_CREATED)


class IssueSyncMappingDetailEndpoint(SessionAPIView):
    def _get(self, request, slug, pk):
        workspace, role = workspace_role(request.user, slug)
        if role != ADMIN:
            return None, None
        mapping = (
            IntegrationRepoProjectMapping.objects.filter(workspace=workspace, pk=pk)
            .select_related("repository", "project")
            .first()
        )
        return workspace, mapping

    def patch(self, request, slug, pk):
        workspace, mapping = self._get(request, slug, pk)
        if mapping is None:
            return forbidden()
        values, error = _clean(request.data, workspace, mapping)
        if error:
            return Response({"error": error}, status=status.HTTP_400_BAD_REQUEST)
        for key, value in values.items():
            setattr(mapping, key, value)
        mapping.save()
        return Response(serialize_mapping(mapping))

    def delete(self, request, slug, pk):
        _, mapping = self._get(request, slug, pk)
        if mapping is None:
            return forbidden()
        # Links stay, so the history is kept; with no mapping nothing syncs any more.
        mapping.issue_sync_direction = SyncDirection.NONE
        mapping.save(update_fields=["issue_sync_direction", "updated_at"])
        return Response(status=status.HTTP_204_NO_CONTENT)


class IssueCreateOnGitHubEndpoint(SessionAPIView):
    """Create (and start syncing) a GitHub issue for a work item, in a chosen mapped repository."""

    def post(self, request, slug, project_id, issue_id):
        workspace, ws_role = workspace_role(request.user, slug)
        if workspace is None:
            return forbidden()
        issue = (
            Issue.issue_objects.filter(workspace=workspace, project_id=project_id, pk=issue_id)
            .select_related("project", "state", "workspace")
            .first()
        )
        member = ProjectMember.objects.filter(project_id=project_id, member=request.user, is_active=True).first()
        if issue is None or not (ws_role == ADMIN or (member and member.role >= 15)):
            return forbidden()
        if sync_link(issue) is not None:
            return Response({"error": "This work item already syncs with a GitHub issue."}, status=400)
        mapping = (
            IntegrationRepoProjectMapping.objects.filter(
                project_id=project_id, issue_sync_direction__in=OUTBOUND, pk=request.data.get("mapping_id")
            )
            .select_related("repository__installation", "project")
            .first()
        )
        if mapping is None:
            return Response({"error": "Choose a repository this project sends issues to."}, status=400)
        try:
            entity = create_on_github(issue, mapping)
        except GitHubError as exc:
            return Response({"error": f"GitHub error: {exc}"}, status=status.HTTP_502_BAD_GATEWAY)
        return Response({"url": entity.url, "number": entity.number}, status=status.HTTP_201_CREATED)
