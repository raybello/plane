# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Project-scoped admin-only API for automation rules and execution logs (F7.1, F7.2)."""

import re
import uuid
from typing import Any, Dict, List, Optional, Tuple

from rest_framework import status
from rest_framework.response import Response

from plane.db.models import Cycle, Label, Module, Project, ProjectMember, State
from plane.integrations.api.views import ADMIN, SessionAPIView, forbidden, workspace_role
from plane.integrations.constants import AutomationActionType, AutomationExecutionStatus, AutomationTrigger
from plane.integrations.models import (
    IntegrationAutomationExecution,
    IntegrationAutomationRule,
    IntegrationRepository,
)

MAX_RULES_PER_PROJECT = 100
MAX_ACTIONS_PER_RULE = 20
DEFAULT_EXECUTIONS_LIMIT = 50
MAX_EXECUTIONS_LIMIT = 200


def _require_project_admin(request, slug: str, project_id) -> Optional[Project]:
    workspace, ws_role = workspace_role(request.user, slug)
    if workspace is None:
        return None
    project = Project.objects.filter(workspace=workspace, pk=project_id).first()
    if project is None:
        return None
    if ws_role == ADMIN:
        return project
    if ProjectMember.objects.filter(project=project, member=request.user, is_active=True, role=ADMIN).exists():
        return project
    return None


def _is_valid_uuid(value: Any) -> bool:
    try:
        uuid.UUID(str(value))
        return True
    except (ValueError, TypeError, AttributeError):
        return False


def _validate_conditions(project: Project, raw: Any) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    if raw is None:
        return {}, None
    if not isinstance(raw, dict):
        return None, "Conditions must be a JSON object."

    cleaned: Dict[str, Any] = {}

    repo_id = raw.get("repository_id")
    if repo_id:
        if (
            not _is_valid_uuid(repo_id)
            or not IntegrationRepository.objects.filter(pk=repo_id, workspace_id=project.workspace_id).exists()
        ):
            return None, "Unknown repository in conditions."
        cleaned["repository_id"] = str(repo_id)

    repo_full_name = str(raw.get("repository_full_name") or "").strip()
    if repo_full_name:
        cleaned["repository_full_name"] = repo_full_name[:255]

    base_branch = str(raw.get("base_branch") or "").strip()
    is_regex = bool(raw.get("base_branch_is_regex"))
    if base_branch:
        if is_regex:
            try:
                re.compile(base_branch)
            except re.error as exc:
                return None, f"Invalid base branch regex: {exc}"
        cleaned["base_branch"] = base_branch[:255]
        if is_regex:
            cleaned["base_branch_is_regex"] = True

    label_name = str(raw.get("label_name") or "").strip()
    if label_name:
        cleaned["label_name"] = label_name[:255]

    labels = raw.get("labels")
    if labels is not None:
        if not isinstance(labels, list):
            return None, "Condition 'labels' must be a list of strings."
        cleaned_labels = [str(item).strip()[:255] for item in labels if str(item).strip()]
        if cleaned_labels:
            cleaned["labels"] = cleaned_labels

    author_login = str(raw.get("author_login") or "").strip()
    if author_login:
        cleaned["author_login"] = author_login[:255]

    return cleaned, None


def _validate_actions(project: Project, raw: Any) -> Tuple[Optional[List[Dict[str, Any]]], Optional[str]]:
    if not isinstance(raw, list) or not raw:
        return None, "At least one action is required."
    if len(raw) > MAX_ACTIONS_PER_RULE:
        return None, f"At most {MAX_ACTIONS_PER_RULE} actions per rule are allowed."

    state_ids = {str(pk) for pk in State.objects.filter(project=project).values_list("id", flat=True)}
    label_ids = {str(pk) for pk in Label.objects.filter(project=project).values_list("id", flat=True)}
    member_ids = {
        str(pk)
        for pk in ProjectMember.objects.filter(project=project, is_active=True, role__gte=15).values_list(
            "member_id", flat=True
        )
    }
    cycle_ids = {str(pk) for pk in Cycle.objects.filter(project=project).values_list("id", flat=True)}
    module_ids = {str(pk) for pk in Module.objects.filter(project=project).values_list("id", flat=True)}

    cleaned: List[Dict[str, Any]] = []
    for index, action in enumerate(raw):
        if not isinstance(action, dict):
            return None, f"Action {index + 1}: must be a JSON object."
        action_type = action.get("type")
        if action_type not in AutomationActionType.values:
            return None, f"Action {index + 1}: unknown action type."

        if action_type == AutomationActionType.SET_STATE:
            state_id = str(action.get("state_id") or "")
            if state_id not in state_ids:
                return None, f"Action {index + 1}: state does not belong to this project."
            cleaned.append({"type": action_type, "state_id": state_id})

        elif action_type == AutomationActionType.ADD_LABEL:
            label_id = str(action.get("label_id") or "").strip()
            label_name = str(action.get("label_name") or "").strip()
            if label_id:
                if label_id not in label_ids:
                    return None, f"Action {index + 1}: label does not belong to this project."
                cleaned.append({"type": action_type, "label_id": label_id})
            elif label_name:
                cleaned.append({"type": action_type, "label_name": label_name[:255]})
            else:
                return None, f"Action {index + 1}: select a label or enter a label name."

        elif action_type == AutomationActionType.ASSIGN:
            assignee_id = str(action.get("assignee_id") or "").strip()
            if assignee_id == "pr_author":
                cleaned.append({"type": action_type, "assignee_id": "pr_author"})
            elif assignee_id in member_ids:
                cleaned.append({"type": action_type, "assignee_id": assignee_id})
            else:
                return None, f"Action {index + 1}: assignee must be 'pr_author' or an active project member."

        elif action_type == AutomationActionType.COMMENT:
            body = str(action.get("body") or "").strip()
            if not body:
                return None, f"Action {index + 1}: comment body is required."
            cleaned.append({"type": action_type, "body": body[:4000]})

        elif action_type == AutomationActionType.ADD_TO_CYCLE:
            cycle_id = str(action.get("cycle_id") or "")
            if cycle_id not in cycle_ids:
                return None, f"Action {index + 1}: cycle does not belong to this project."
            cleaned.append({"type": action_type, "cycle_id": cycle_id})

        elif action_type == AutomationActionType.ADD_TO_MODULE:
            module_id = str(action.get("module_id") or "")
            if module_id not in module_ids:
                return None, f"Action {index + 1}: module does not belong to this project."
            cleaned.append({"type": action_type, "module_id": module_id})

    return cleaned, None


def serialize_rule(rule: IntegrationAutomationRule) -> Dict[str, Any]:
    return {
        "id": str(rule.id),
        "project_id": str(rule.project_id),
        "name": rule.name,
        "enabled": rule.enabled,
        "priority": rule.priority,
        "trigger_type": rule.trigger_type,
        "conditions": rule.conditions or {},
        "actions": rule.actions or [],
        "created_by": (
            {
                "id": str(rule.created_by.id),
                "display_name": rule.created_by.display_name or rule.created_by.email,
            }
            if rule.created_by
            else None
        ),
        "created_at": rule.created_at.isoformat(),
        "updated_at": rule.updated_at.isoformat(),
    }


def serialize_execution(execution: IntegrationAutomationExecution) -> Dict[str, Any]:
    issue_data = None
    if execution.issue is not None:
        issue_data = {
            "id": str(execution.issue.id),
            "key": f"{execution.issue.project.identifier}-{execution.issue.sequence_id}",
            "name": execution.issue.name,
        }
    entity_data = None
    if execution.entity is not None:
        entity_data = {
            "id": str(execution.entity.id),
            "number": execution.entity.number,
            "title": execution.entity.title,
            "url": execution.entity.url,
            "repository": execution.entity.repository.full_name if execution.entity.repository else None,
        }
    return {
        "id": str(execution.id),
        "rule_id": str(execution.rule_id),
        "rule_name": execution.rule.name if execution.rule else "",
        "trigger_event": execution.trigger_event,
        "status": execution.status,
        "actions_applied": execution.actions_applied or [],
        "error": execution.error,
        "executed_at": execution.executed_at.isoformat(),
        "issue": issue_data,
        "entity": entity_data,
    }


def _project_options(project: Project) -> Dict[str, Any]:
    repositories = IntegrationRepository.objects.filter(
        workspace_id=project.workspace_id, removed_at__isnull=True
    ).order_by("full_name")
    states = State.objects.filter(project=project).order_by("sequence")
    labels = Label.objects.filter(project=project).order_by("name")
    members = (
        ProjectMember.objects.filter(project=project, is_active=True, role__gte=15)
        .select_related("member")
        .order_by("member__display_name", "member__email")
    )
    cycles = Cycle.objects.filter(project=project, archived_at__isnull=True).order_by("-created_at")
    modules = Module.objects.filter(project=project, archived_at__isnull=True).order_by("name")

    return {
        "repositories": [{"id": str(r.id), "full_name": r.full_name} for r in repositories],
        "states": [{"id": str(s.id), "name": s.name, "group": s.group, "color": s.color} for s in states],
        "labels": [{"id": str(lbl.id), "name": lbl.name, "color": lbl.color or ""} for lbl in labels],
        "members": [
            {
                "id": str(pm.member_id),
                "display_name": pm.member.display_name or pm.member.email,
                "email": pm.member.email,
            }
            for pm in members
            if not pm.member.is_bot
        ],
        "cycles": [{"id": str(c.id), "name": c.name} for c in cycles],
        "modules": [{"id": str(m.id), "name": m.name} for m in modules],
    }


class ProjectAutomationRulesEndpoint(SessionAPIView):
    def get(self, request, slug, project_id):
        project = _require_project_admin(request, slug, project_id)
        if project is None:
            return forbidden()
        rules = (
            IntegrationAutomationRule.objects.filter(project=project)
            .select_related("created_by")
            .order_by("priority", "created_at")
        )
        return Response(
            {
                "rules": [serialize_rule(rule) for rule in rules],
                "triggers": [{"value": value, "label": label} for value, label in AutomationTrigger.choices],
                "action_types": [{"value": value, "label": label} for value, label in AutomationActionType.choices],
                "options": _project_options(project),
            }
        )

    def post(self, request, slug, project_id):
        project = _require_project_admin(request, slug, project_id)
        if project is None:
            return forbidden()
        if IntegrationAutomationRule.objects.filter(project=project).count() >= MAX_RULES_PER_PROJECT:
            return Response(
                {"error": f"At most {MAX_RULES_PER_PROJECT} automation rules per project are allowed."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        data = request.data
        name = str(data.get("name") or "").strip()
        if not name:
            return Response({"error": "Rule name is required."}, status=status.HTTP_400_BAD_REQUEST)

        trigger_type = data.get("trigger_type")
        if trigger_type not in AutomationTrigger.values:
            return Response({"error": "Unknown trigger type."}, status=status.HTTP_400_BAD_REQUEST)

        conditions, cond_error = _validate_conditions(project, data.get("conditions"))
        if cond_error:
            return Response({"error": cond_error}, status=status.HTTP_400_BAD_REQUEST)

        actions, action_error = _validate_actions(project, data.get("actions"))
        if action_error:
            return Response({"error": action_error}, status=status.HTTP_400_BAD_REQUEST)

        try:
            priority = int(data.get("priority", 0))
        except (TypeError, ValueError):
            return Response({"error": "Priority must be an integer."}, status=status.HTTP_400_BAD_REQUEST)

        rule = IntegrationAutomationRule.objects.create(
            project=project,
            workspace_id=project.workspace_id,
            name=name[:255],
            enabled=data.get("enabled", True) is not False,
            priority=priority,
            trigger_type=trigger_type,
            conditions=conditions,
            actions=actions,
            created_by=request.user,
        )
        return Response(serialize_rule(rule), status=status.HTTP_201_CREATED)


class ProjectAutomationRuleDetailEndpoint(SessionAPIView):
    def patch(self, request, slug, project_id, rule_id):
        project = _require_project_admin(request, slug, project_id)
        if project is None:
            return forbidden()
        rule = (
            IntegrationAutomationRule.objects.filter(project=project, pk=rule_id).select_related("created_by").first()
        )
        if rule is None:
            return Response({"error": "Automation rule not found."}, status=status.HTTP_404_NOT_FOUND)

        data = request.data
        if "name" in data:
            name = str(data.get("name") or "").strip()
            if not name:
                return Response({"error": "Rule name is required."}, status=status.HTTP_400_BAD_REQUEST)
            rule.name = name[:255]

        if "enabled" in data:
            rule.enabled = bool(data.get("enabled"))

        if "priority" in data:
            try:
                rule.priority = int(data.get("priority"))
            except (TypeError, ValueError):
                return Response({"error": "Priority must be an integer."}, status=status.HTTP_400_BAD_REQUEST)

        if "trigger_type" in data:
            trigger_type = data.get("trigger_type")
            if trigger_type not in AutomationTrigger.values:
                return Response({"error": "Unknown trigger type."}, status=status.HTTP_400_BAD_REQUEST)
            rule.trigger_type = trigger_type

        if "conditions" in data:
            conditions, cond_error = _validate_conditions(project, data.get("conditions"))
            if cond_error:
                return Response({"error": cond_error}, status=status.HTTP_400_BAD_REQUEST)
            rule.conditions = conditions

        if "actions" in data:
            actions, action_error = _validate_actions(project, data.get("actions"))
            if action_error:
                return Response({"error": action_error}, status=status.HTTP_400_BAD_REQUEST)
            rule.actions = actions

        rule.save()
        return Response(serialize_rule(rule))

    def delete(self, request, slug, project_id, rule_id):
        project = _require_project_admin(request, slug, project_id)
        if project is None:
            return forbidden()
        deleted, _ = IntegrationAutomationRule.objects.filter(project=project, pk=rule_id).delete()
        if not deleted:
            return Response({"error": "Automation rule not found."}, status=status.HTTP_404_NOT_FOUND)
        return Response(status=status.HTTP_204_NO_CONTENT)


class ProjectAutomationExecutionsEndpoint(SessionAPIView):
    def get(self, request, slug, project_id):
        project = _require_project_admin(request, slug, project_id)
        if project is None:
            return forbidden()

        qs = (
            IntegrationAutomationExecution.objects.filter(project=project)
            .select_related("rule", "issue__project", "entity__repository")
            .order_by("-executed_at", "-created_at")
        )

        rule_id = request.query_params.get("rule_id")
        if rule_id:
            if not _is_valid_uuid(rule_id):
                return Response({"error": "Invalid rule_id."}, status=status.HTTP_400_BAD_REQUEST)
            qs = qs.filter(rule_id=rule_id)

        exec_status = request.query_params.get("status")
        if exec_status:
            if exec_status not in AutomationExecutionStatus.values:
                return Response({"error": "Invalid status filter."}, status=status.HTTP_400_BAD_REQUEST)
            qs = qs.filter(status=exec_status)

        try:
            limit = min(max(int(request.query_params.get("limit", DEFAULT_EXECUTIONS_LIMIT)), 1), MAX_EXECUTIONS_LIMIT)
            offset = max(int(request.query_params.get("offset", 0)), 0)
        except (TypeError, ValueError):
            return Response({"error": "Invalid limit or offset."}, status=status.HTTP_400_BAD_REQUEST)

        total = qs.count()
        rows = qs[offset : offset + limit]
        return Response(
            {
                "executions": [serialize_execution(row) for row in rows],
                "total": total,
                "limit": limit,
                "offset": offset,
            }
        )
