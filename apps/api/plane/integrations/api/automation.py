# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""PR automation settings: per-project rules mapping PR events (optionally per repo/branch) to states."""

import re

from django.db import transaction
from rest_framework import status
from rest_framework.response import Response

from plane.db.models import Project, ProjectMember, State
from plane.integrations.api.views import ADMIN, SessionAPIView, forbidden, workspace_role
from plane.integrations.automation.engine import DEFAULT_RULES, EVENT_LABEL, project_config, save_project_config
from plane.integrations.constants import PREvent
from plane.integrations.models import IntegrationRepository, PRAutomationRule
from plane.integrations.workitems import first_state

MAX_RULES = 100


def _project(request, slug, project_id, *, write=False):
    workspace, ws_role = workspace_role(request.user, slug)
    if workspace is None:
        return None
    project = Project.objects.filter(workspace=workspace, pk=project_id).first()
    if project is None:
        return None
    member = ProjectMember.objects.filter(project=project, member=request.user, is_active=True).first()
    if ws_role == ADMIN or (member and (member.role == ADMIN or not write)):
        return project
    return None


def serialize_rule(rule):
    return {
        "id": str(rule.id),
        "event": rule.event,
        "repository_id": str(rule.repository_id) if rule.repository_id else None,
        "base_branch_pattern": rule.base_branch_pattern,
        "is_regex": rule.is_regex,
        "target_state_id": str(rule.target_state_id) if rule.target_state_id else None,
        "is_active": rule.is_active,
    }


class ProjectAutomationEndpoint(SessionAPIView):
    def get(self, request, slug, project_id):
        project = _project(request, slug, project_id)
        if project is None:
            return forbidden()
        rules = PRAutomationRule.objects.filter(project=project).order_by("sequence", "created_at")
        states = State.objects.filter(project=project).order_by("sequence")
        defaults = {}
        for event, group in DEFAULT_RULES.items():
            state = first_state(project.id, group)
            defaults[event] = str(state.id) if state else None
        return Response(
            {
                **project_config(project),
                "rules": [serialize_rule(rule) for rule in rules],
                "using_defaults": not rules.exists(),
                "defaults": defaults,
                "events": [{"value": value, "label": EVENT_LABEL[value]} for value in PREvent.values],
                "states": [
                    {"id": str(state.id), "name": state.name, "group": state.group, "color": state.color}
                    for state in states
                ],
                "repositories": [
                    {"id": str(repo.id), "full_name": repo.full_name}
                    for repo in IntegrationRepository.objects.filter(
                        workspace_id=project.workspace_id, removed_at__isnull=True
                    ).order_by("full_name")
                ],
            }
        )

    def put(self, request, slug, project_id):
        project = _project(request, slug, project_id, write=True)
        if project is None:
            return forbidden()
        data = request.data
        rules = data.get("rules") or []
        if not isinstance(rules, list) or len(rules) > MAX_RULES:
            return Response({"error": f"Send at most {MAX_RULES} rules."}, status=status.HTTP_400_BAD_REQUEST)

        state_ids = {str(pk) for pk in State.objects.filter(project=project).values_list("id", flat=True)}
        repo_ids = {
            str(pk)
            for pk in IntegrationRepository.objects.filter(workspace_id=project.workspace_id).values_list(
                "id", flat=True
            )
        }
        cleaned = []
        for index, rule in enumerate(rules):
            event = rule.get("event")
            state_id = rule.get("target_state_id") or None
            repo_id = rule.get("repository_id") or None
            pattern = str(rule.get("base_branch_pattern") or "").strip()[:255]
            is_regex = bool(rule.get("is_regex"))
            if event not in PREvent.values:
                return Response({"error": f"Rule {index + 1}: unknown event."}, status=400)
            if state_id is not None and str(state_id) not in state_ids:
                return Response({"error": f"Rule {index + 1}: the state isn't in this project."}, status=400)
            if repo_id is not None and str(repo_id) not in repo_ids:
                return Response({"error": f"Rule {index + 1}: unknown repository."}, status=400)
            if state_id is None and not pattern:
                return Response({"error": f"Rule {index + 1}: 'No action' needs a target branch pattern."}, status=400)
            if is_regex:
                try:
                    re.compile(pattern)
                except re.error as exc:
                    return Response({"error": f"Rule {index + 1}: invalid regex ({exc})."}, status=400)
            cleaned.append(
                PRAutomationRule(
                    project=project,
                    workspace_id=project.workspace_id,
                    event=event,
                    target_state_id=state_id,
                    repository_id=repo_id,
                    base_branch_pattern=pattern,
                    is_regex=is_regex,
                    sequence=float(index + 1),
                    is_active=rule.get("is_active", True) is not False,
                )
            )

        with transaction.atomic():
            PRAutomationRule.objects.filter(project=project).delete()
            PRAutomationRule.objects.bulk_create(cleaned)
            save_project_config(
                project,
                enabled=data.get("enabled", True) is not False,
                prevent_backwards=bool(data.get("prevent_backwards")),
            )
        return self.get(request, slug, project_id)


class WorkspaceAutomationSummaryEndpoint(SessionAPIView):
    """Projects the user can see, with their automation status (for the Integrations page)."""

    def get(self, request, slug):
        workspace, ws_role = workspace_role(request.user, slug)
        if workspace is None:
            return forbidden()
        projects = Project.objects.filter(workspace=workspace, archived_at__isnull=True).order_by("name")
        if ws_role != ADMIN:
            projects = projects.filter(
                project_projectmember__member=request.user, project_projectmember__is_active=True
            )
        counts = {}
        for rule in PRAutomationRule.objects.filter(project__in=projects).values("project_id"):
            counts[rule["project_id"]] = counts.get(rule["project_id"], 0) + 1
        return Response(
            [
                {
                    "id": str(project.id),
                    "name": project.name,
                    "identifier": project.identifier,
                    "rule_count": counts.get(project.id, 0),
                    **project_config(project),
                }
                for project in projects.distinct()
            ]
        )
