# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Project and workspace feature flags for the SDK's `get_features` / `update_features`.

- `…/projects/<project_id>/features/`: GET reports CE's project toggles (modules, cycles, views, pages, intakes)
  plus `work_item_types` and `epics`, which are always on in this fork. PATCH (project admins) changes CE's
  toggles; turning types or epics off, or turning on a Plane Cloud feature CE doesn't have (workflows,
  parallel_cycles, project_updates), answers 400.
- `/workspaces/<slug>/features/`: GET reports every workspace feature off. Crucially `work_item_types: false`, so
  the MCP treats work item types as owned by each project. PATCH (workspace admins) accepts `false` for anything
  and answers 400 to any attempt to turn a feature on.

Errors are `{"error": ...}` bodies only: the MCP reads a 400 carrying a `work_item_types` key as "the workspace
owns types".
"""

from rest_framework import status
from rest_framework.response import Response

from plane.api.views.base import BaseAPIView
from plane.app.permissions import ProjectEntityPermission, WorkspaceEntityPermission
from plane.db.models import Intake, Project, ProjectMember, WorkspaceMember

ADMIN = 20

# SDK field -> CE Project field
PROJECT_TOGGLES = {
    "modules": "module_view",
    "cycles": "cycle_view",
    "views": "issue_views_view",
    "pages": "page_view",
    "intakes": "intake_view",
}
ALWAYS_ON = ("work_item_types", "epics")
NOT_IN_CE = ("workflows", "parallel_cycles", "project_updates")

WORKSPACE_FEATURES = (
    "project_grouping",
    "initiatives",
    "teams",
    "customers",
    "wiki",
    "pi",
    "work_item_types",
    "releases",
    "states_owned_by_workspace",
)


def _error(message: str, code=status.HTTP_400_BAD_REQUEST) -> Response:
    return Response({"error": message}, status=code)


def project_features(project: Project):
    data = {name: bool(getattr(project, field)) for name, field in PROJECT_TOGGLES.items()}
    data.update({name: True for name in ALWAYS_ON})
    data.update({name: False for name in NOT_IN_CE})
    return data


def _booleans(data, known):
    if not isinstance(data, dict):
        return None, "Send a JSON object of feature flags."
    unknown = sorted(set(data) - set(known))
    if unknown:
        return None, f"Unknown feature(s): {', '.join(unknown)}. Known: {', '.join(known)}."
    flags = {key: value for key, value in data.items() if value is not None}
    wrong = sorted(key for key, value in flags.items() if not isinstance(value, bool))
    if wrong:
        return None, f"Feature flags must be true or false: {', '.join(wrong)}."
    return flags, None


class ProjectFeaturesAPIEndpoint(BaseAPIView):
    """GET/PATCH /api/v1/workspaces/<slug>/projects/<project_id>/features/"""

    permission_classes = [ProjectEntityPermission]

    def _project(self, slug, project_id):
        return Project.objects.filter(pk=project_id, workspace__slug=slug).first()

    def get(self, request, slug, project_id):
        project = self._project(slug, project_id)
        if project is None:
            return _error("Project not found.", status.HTTP_404_NOT_FOUND)
        return Response(project_features(project))

    def patch(self, request, slug, project_id):
        project = self._project(slug, project_id)
        if project is None:
            return _error("Project not found.", status.HTTP_404_NOT_FOUND)
        # As CE's project update: a project admin, or a workspace admin who is a member of the project.
        is_admin = (
            ProjectMember.objects.filter(project=project, member=request.user, role=ADMIN, is_active=True).exists()
            or WorkspaceMember.objects.filter(
                workspace__slug=slug, member=request.user, role=ADMIN, is_active=True
            ).exists()
        )
        if not is_admin:
            return _error("Only project admins can change project features.", status.HTTP_403_FORBIDDEN)
        if project.archived_at:
            return _error("Archived project cannot be updated.")
        flags, problem = _booleans(request.data, (*PROJECT_TOGGLES, *ALWAYS_ON, *NOT_IN_CE))
        if problem:
            return _error(problem)
        off = [name for name in ALWAYS_ON if flags.get(name) is False]
        if off:
            return _error(f"{' and '.join(off)} are always on in this Plane edition and can't be turned off.")
        missing = [name for name in NOT_IN_CE if flags.get(name)]
        if missing:
            return _error(f"This Plane edition (Community) has no {', '.join(missing)}, so they can't be turned on.")
        changed = []
        for name, field in PROJECT_TOGGLES.items():
            if name in flags and getattr(project, field) != flags[name]:
                setattr(project, field, flags[name])
                changed.append(field)
        if changed:
            project.save(update_fields=[*changed, "updated_at"])
        if project.intake_view and not Intake.objects.filter(project=project, is_default=True).exists():
            Intake.objects.create(name=f"{project.name} Intake", project=project, is_default=True)
        return Response(project_features(project))


class WorkspaceFeaturesAPIEndpoint(BaseAPIView):
    """GET/PATCH /api/v1/workspaces/<slug>/features/"""

    permission_classes = [WorkspaceEntityPermission]

    def get(self, request, slug):
        return Response({name: False for name in WORKSPACE_FEATURES})

    def patch(self, request, slug):
        if not WorkspaceMember.objects.filter(
            workspace__slug=slug, member=request.user, role=ADMIN, is_active=True
        ).exists():
            return _error("Only workspace admins can change workspace features.", status.HTTP_403_FORBIDDEN)
        flags, problem = _booleans(request.data, WORKSPACE_FEATURES)
        if problem:
            return _error(problem)
        on = sorted(name for name, value in flags.items() if value)
        if on:
            return _error(
                f"This Plane edition (Community) has no workspace-level {', '.join(on)}, so they can't be turned "
                "on. Work item types are managed per project here."
            )
        return Response({name: False for name in WORKSPACE_FEATURES})
