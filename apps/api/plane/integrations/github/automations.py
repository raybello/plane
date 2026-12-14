# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Project-scoped automation rule engine (F7.1, F7.2).

Evaluates enabled IntegrationAutomationRule rows for linked work items whenever
a PR, label, review, or check event arrives. Only non-skipped `closes` and
`contributes` links trigger automations (reference-only `relates` links are
ignored, matching PR state automation semantics).

Every rule run records an IntegrationAutomationExecution row, and errors in a
single rule are captured in the log so they never crash webhook processing.
"""

import html
import logging
import re
from typing import Any, Dict, Iterable, List, Optional

from plane.db.models import (
    Cycle,
    CycleIssue,
    Issue,
    IssueAssignee,
    IssueComment,
    IssueLabel,
    Label,
    Module,
    ModuleIssue,
    ProjectMember,
    State,
)
from plane.integrations.activity import record_integration_activity
from plane.integrations.agents.attribution import actor_for
from plane.integrations.bot import ensure_bot_project_member, get_or_create_github_bot
from plane.integrations.constants import (
    AutomationActionType,
    AutomationExecutionStatus,
    AutomationTrigger,
    EntityKind,
    LinkType,
    Provider,
)
from plane.integrations.events.registry import EventContext, on
from plane.integrations.github.checks import FAILING
from plane.integrations.github.pr_automation import externally_merged
from plane.integrations.github.pull_requests import repository_for, upsert_pull_request
from plane.integrations.models import (
    ExternalEntity,
    IntegrationAutomationExecution,
    IntegrationAutomationRule,
    WorkItemExternalLink,
)
from plane.integrations.users import find_plane_user
from plane.integrations.workitems import set_state

logger = logging.getLogger("plane.integrations")

AUTOMATION_LINK_TYPES = (LinkType.CLOSES, LinkType.CONTRIBUTES)
LABEL_TRIGGERS = {AutomationTrigger.PR_LABEL_ADDED, AutomationTrigger.PR_LABEL_REMOVED}
TEMPLATE_VAR_RE = re.compile(r"\{([a-z_]+)\}")


def _render_template(template: str, variables: Dict[str, str]) -> str:
    def replace(match: re.Match) -> str:
        key = match.group(1)
        return variables.get(key, match.group(0))

    return TEMPLATE_VAR_RE.sub(replace, template)


def _text_to_html(text: str) -> str:
    escaped = html.escape(text).replace("\n", "<br/>")
    return f"<p>{escaped}</p>"


def matches_conditions(
    conditions: Optional[Dict[str, Any]],
    entity: ExternalEntity,
    *,
    trigger_type: str,
    event_label: str = "",
) -> bool:
    """Return True when all configured rule conditions match the PR entity and event."""
    if not conditions:
        return True

    repo_id = conditions.get("repository_id")
    if repo_id and str(entity.repository_id or "") != str(repo_id):
        return False

    repo_full_name = (conditions.get("repository_full_name") or "").strip().lower()
    if repo_full_name:
        actual_repo = (entity.repository.full_name if entity.repository else "").strip().lower()
        if actual_repo != repo_full_name:
            return False

    base_branch_pattern = (conditions.get("base_branch") or "").strip()
    if base_branch_pattern:
        actual_base = (entity.data or {}).get("base_ref", "") or ""
        if conditions.get("base_branch_is_regex"):
            try:
                if re.fullmatch(base_branch_pattern, actual_base) is None:
                    return False
            except re.error:
                return False
        elif actual_base != base_branch_pattern:
            return False

    pr_labels_lower = {str(lbl).strip().lower() for lbl in ((entity.data or {}).get("labels") or []) if lbl}

    label_name = (conditions.get("label_name") or "").strip().lower()
    if label_name:
        if trigger_type in LABEL_TRIGGERS:
            if (event_label or "").strip().lower() != label_name:
                return False
        elif label_name not in pr_labels_lower:
            return False

    required_labels = conditions.get("labels") or []
    if isinstance(required_labels, list):
        for req in required_labels:
            req_clean = str(req).strip().lower()
            if req_clean and req_clean not in pr_labels_lower:
                return False

    author_login = (conditions.get("author_login") or "").strip().lower()
    if author_login:
        actual_author = (entity.author_login or "").strip().lower()
        if actual_author != author_login:
            return False

    return True


def _apply_action(
    rule: IntegrationAutomationRule,
    action: Dict[str, Any],
    action_index: int,
    issue: Issue,
    entity: ExternalEntity,
    installation,
    actor,
    *,
    event_label: str = "",
    delivery_id: Optional[str] = None,
) -> Dict[str, Any]:
    action_type = action.get("type")

    if action_type == AutomationActionType.SET_STATE:
        state_id = action.get("state_id")
        if not state_id:
            raise ValueError("set_state action requires state_id")
        state = State.objects.filter(pk=state_id, project_id=issue.project_id).first()
        if state is None:
            raise ValueError(f"State {state_id} does not belong to project")
        changed = set_state(issue, state, actor)
        if changed:
            record_integration_activity(
                issue,
                verb="automated",
                comment=f"automation '{rule.name}' moved work item to {state.name}",
                actor=actor,
                new_value=entity.url,
            )
        return {"type": action_type, "state_id": str(state.id), "state_name": state.name, "changed": changed}

    if action_type == AutomationActionType.ADD_LABEL:
        label_id = action.get("label_id")
        label_name = (action.get("label_name") or "").strip()
        label = None
        if label_id:
            label = Label.objects.filter(pk=label_id, project_id=issue.project_id).first()
            if label is None:
                raise ValueError(f"Label {label_id} does not belong to project")
        elif label_name:
            label = Label.objects.filter(project_id=issue.project_id, name__iexact=label_name).first()
            if label is None:
                label = Label.objects.create(
                    project_id=issue.project_id,
                    workspace_id=issue.workspace_id,
                    name=label_name,
                    color="#858e96",
                )
        else:
            raise ValueError("add_label action requires label_id or label_name")

        changed = False
        if not IssueLabel.objects.filter(issue=issue, label=label).exists():
            IssueLabel.objects.create(
                issue=issue, label=label, project_id=issue.project_id, workspace_id=issue.workspace_id
            )
            changed = True
            record_integration_activity(
                issue,
                verb="automated",
                comment=f"automation '{rule.name}' added label '{label.name}'",
                actor=actor,
                new_value=label.name,
            )
        return {"type": action_type, "label_id": str(label.id), "label_name": label.name, "changed": changed}

    if action_type == AutomationActionType.ASSIGN:
        assignee_id = action.get("assignee_id")
        if not assignee_id:
            raise ValueError("assign action requires assignee_id")
        if assignee_id == "pr_author":
            author_data = (entity.data or {}).get("author") or {}
            user = find_plane_user(
                issue.workspace_id,
                provider=installation.provider,
                host=installation.host,
                external_user_id=author_data.get("id"),
                login=entity.author_login,
            )
            if user is None:
                return {
                    "type": action_type,
                    "assignee_id": "pr_author",
                    "changed": False,
                    "skipped_reason": "unmapped_pr_author",
                }
            if not ProjectMember.objects.filter(
                project_id=issue.project_id, member=user, is_active=True, role__gte=15
            ).exists():
                return {
                    "type": action_type,
                    "assignee_id": str(user.id),
                    "changed": False,
                    "skipped_reason": "not_project_member",
                }
        else:
            member = (
                ProjectMember.objects.filter(
                    project_id=issue.project_id, member_id=assignee_id, is_active=True, role__gte=15
                )
                .select_related("member")
                .first()
            )
            if member is None:
                raise ValueError(f"Assignee {assignee_id} is not an active project member")
            user = member.member

        changed = False
        if not IssueAssignee.objects.filter(issue=issue, assignee=user).exists():
            IssueAssignee.objects.create(
                issue=issue, assignee=user, project_id=issue.project_id, workspace_id=issue.workspace_id
            )
            changed = True
            record_integration_activity(
                issue,
                verb="automated",
                comment=f"automation '{rule.name}' assigned {user.display_name or user.email}",
                actor=actor,
                new_value=str(user.id),
            )
        return {"type": action_type, "assignee_id": str(user.id), "changed": changed}

    if action_type == AutomationActionType.COMMENT:
        template = (action.get("body") or "").strip()
        if not template:
            raise ValueError("comment action requires body")
        variables = {
            "pr_number": str(entity.number or ""),
            "pr_title": entity.title or "",
            "pr_url": entity.url or "",
            "author": entity.author_login or "",
            "repo": entity.repository.full_name if entity.repository else "",
            "base_branch": (entity.data or {}).get("base_ref", "") or "",
            "head_branch": (entity.data or {}).get("head_ref", "") or "",
            "label": event_label or "",
        }
        rendered = _render_template(template, variables)
        comment_html = _text_to_html(rendered)
        ext_id = f"automation:{rule.id}:{delivery_id}:{issue.id}:{action_index}" if delivery_id else ""
        if (
            ext_id
            and IssueComment.objects.filter(
                issue=issue, external_source="github_automation", external_id=ext_id
            ).exists()
        ):
            return {"type": action_type, "changed": False}
        ensure_bot_project_member(issue.project, actor)
        comment = IssueComment(
            issue=issue,
            project_id=issue.project_id,
            workspace_id=issue.workspace_id,
            comment_html=comment_html,
            actor=actor,
            external_source="github_automation",
            external_id=ext_id or None,
        )
        comment.save(created_by_id=actor.id)
        return {"type": action_type, "comment_id": str(comment.id), "changed": True}

    if action_type == AutomationActionType.ADD_TO_CYCLE:
        cycle_id = action.get("cycle_id")
        if not cycle_id:
            raise ValueError("add_to_cycle action requires cycle_id")
        cycle = Cycle.objects.filter(pk=cycle_id, project_id=issue.project_id).first()
        if cycle is None:
            raise ValueError(f"Cycle {cycle_id} does not belong to project")
        changed = False
        if not CycleIssue.objects.filter(issue=issue, cycle=cycle).exists():
            CycleIssue.objects.create(
                issue=issue, cycle=cycle, project_id=issue.project_id, workspace_id=issue.workspace_id
            )
            changed = True
            record_integration_activity(
                issue,
                verb="automated",
                comment=f"automation '{rule.name}' added work item to cycle '{cycle.name}'",
                actor=actor,
                new_value=str(cycle.id),
            )
        return {"type": action_type, "cycle_id": str(cycle.id), "cycle_name": cycle.name, "changed": changed}

    if action_type == AutomationActionType.ADD_TO_MODULE:
        module_id = action.get("module_id")
        if not module_id:
            raise ValueError("add_to_module action requires module_id")
        module = Module.objects.filter(pk=module_id, project_id=issue.project_id).first()
        if module is None:
            raise ValueError(f"Module {module_id} does not belong to project")
        changed = False
        if not ModuleIssue.objects.filter(issue=issue, module=module).exists():
            ModuleIssue.objects.create(
                issue=issue, module=module, project_id=issue.project_id, workspace_id=issue.workspace_id
            )
            changed = True
            record_integration_activity(
                issue,
                verb="automated",
                comment=f"automation '{rule.name}' added work item to module '{module.name}'",
                actor=actor,
                new_value=str(module.id),
            )
        return {"type": action_type, "module_id": str(module.id), "module_name": module.name, "changed": changed}

    raise ValueError(f"Unknown action type: {action_type}")


def evaluate_automations(
    entity: ExternalEntity,
    trigger_type: str,
    installation,
    *,
    event_label: str = "",
    delivery_id: Optional[str] = None,
    links: Optional[Iterable[WorkItemExternalLink]] = None,
) -> List[IntegrationAutomationExecution]:
    """Run all matching automation rules for work items linked to `entity`."""
    if entity.kind != EntityKind.PULL_REQUEST or installation is None:
        return []

    if links is None:
        links = WorkItemExternalLink.objects.filter(
            entity=entity, is_skipped=False, link_type__in=AUTOMATION_LINK_TYPES
        )
    else:
        links = [link for link in links if not link.is_skipped and link.link_type in AUTOMATION_LINK_TYPES]

    executions: List[IntegrationAutomationExecution] = []
    rules_by_project: Dict[Any, List[IntegrationAutomationRule]] = {}

    for link in links:
        issue = Issue.issue_objects.filter(pk=link.issue_id).select_related("project", "workspace", "state").first()
        if issue is None:
            continue
        project_id = issue.project_id
        if project_id not in rules_by_project:
            rules_by_project[project_id] = list(
                IntegrationAutomationRule.objects.filter(
                    project_id=project_id, trigger_type=trigger_type, enabled=True
                ).order_by("priority", "created_at")
            )

        rules = rules_by_project[project_id]
        if not rules:
            continue

        actor = actor_for(entity, installation.bot_user or get_or_create_github_bot(issue.workspace))

        for rule in rules:
            if not matches_conditions(rule.conditions, entity, trigger_type=trigger_type, event_label=event_label):
                continue

            applied: List[Dict[str, Any]] = []
            try:
                actions = rule.actions if isinstance(rule.actions, list) else []
                for idx, action in enumerate(actions):
                    if not isinstance(action, dict):
                        raise ValueError("Action must be a JSON object")
                    result = _apply_action(
                        rule,
                        action,
                        idx,
                        issue,
                        entity,
                        installation,
                        actor,
                        event_label=event_label,
                        delivery_id=delivery_id,
                    )
                    applied.append(result)

                if not actions or (
                    all(not item.get("changed") for item in applied)
                    and any(item.get("skipped_reason") for item in applied)
                ):
                    exec_status = AutomationExecutionStatus.SKIPPED
                else:
                    exec_status = AutomationExecutionStatus.SUCCEEDED
                error_msg = ""
            except Exception as exc:
                logger.warning(
                    "Automation rule %s failed on issue %s: %s",
                    rule.id,
                    issue.id,
                    exc,
                    exc_info=True,
                )
                exec_status = AutomationExecutionStatus.FAILED
                error_msg = str(exc)

            executions.append(
                IntegrationAutomationExecution.objects.create(
                    rule=rule,
                    workspace_id=issue.workspace_id,
                    project_id=issue.project_id,
                    issue=issue,
                    entity=entity,
                    trigger_event=trigger_type,
                    status=exec_status,
                    actions_applied=applied,
                    error=error_msg,
                )
            )

    return executions


def _delivery_id(ctx: EventContext) -> Optional[str]:
    if ctx.delivery is not None:
        return getattr(ctx.delivery, "delivery_id", None)
    return None


@on(Provider.GITHUB, "pull_request")
@on(Provider.GITHUB_ENTERPRISE, "pull_request")
def run_pull_request_automations(ctx: EventContext):
    entity = ctx.shared.get("pull_request")
    if entity is None or ctx.shared.get("stale") or ctx.installation is None or ctx.installation.suspended_at:
        return "skipped"

    action = ctx.action
    pr = ctx.payload.get("pull_request") or {}
    trigger_type: Optional[str] = None
    event_label = ""

    if action == "opened":
        trigger_type = AutomationTrigger.PR_DRAFT_OPENED if pr.get("draft") else AutomationTrigger.PR_OPENED
    elif action == "converted_to_draft":
        trigger_type = AutomationTrigger.PR_DRAFT_OPENED
    elif action == "ready_for_review":
        trigger_type = AutomationTrigger.PR_READY_FOR_REVIEW
    elif action == "closed":
        merged = bool(pr.get("merged")) or externally_merged(ctx, pr)
        trigger_type = AutomationTrigger.PR_MERGED if merged else AutomationTrigger.PR_CLOSED
    elif action == "reopened":
        trigger_type = AutomationTrigger.PR_REOPENED
    elif action == "labeled":
        trigger_type = AutomationTrigger.PR_LABEL_ADDED
        event_label = (ctx.payload.get("label") or {}).get("name", "")
    elif action == "unlabeled":
        trigger_type = AutomationTrigger.PR_LABEL_REMOVED
        event_label = (ctx.payload.get("label") or {}).get("name", "")
    elif action == "review_requested":
        trigger_type = AutomationTrigger.REVIEW_REQUESTED

    if trigger_type is None:
        return "ignored"

    runs = evaluate_automations(
        entity,
        trigger_type,
        ctx.installation,
        event_label=event_label,
        delivery_id=_delivery_id(ctx),
    )
    return {"executed": len(runs)}


@on(Provider.GITHUB, "pull_request_review")
@on(Provider.GITHUB_ENTERPRISE, "pull_request_review")
def run_review_automations(ctx: EventContext):
    if ctx.installation is None or ctx.installation.suspended_at or ctx.action != "submitted":
        return "ignored"
    repository = repository_for(ctx)
    pr = ctx.payload.get("pull_request") or {}
    review = ctx.payload.get("review") or {}
    if repository is None or not pr:
        return "no-repository"

    state = (review.get("state") or "").upper()
    if state == "APPROVED":
        trigger_type = AutomationTrigger.REVIEW_APPROVED
    elif state == "CHANGES_REQUESTED":
        trigger_type = AutomationTrigger.REVIEW_CHANGES_REQUESTED
    else:
        return "ignored"

    entity, _ = upsert_pull_request(repository, pr)
    runs = evaluate_automations(entity, trigger_type, ctx.installation, delivery_id=_delivery_id(ctx))
    return {"executed": len(runs)}


def _entities_for_check(repository, sha: str, pr_numbers: List[int]) -> List[ExternalEntity]:
    by_id: Dict[Any, ExternalEntity] = {}
    if sha:
        for entity in ExternalEntity.objects.filter(
            repository=repository, kind=EntityKind.PULL_REQUEST, data__head_sha=sha
        ).exclude(state__in=["merged", "closed"]):
            by_id[entity.id] = entity
    if pr_numbers:
        for entity in ExternalEntity.objects.filter(
            repository=repository, kind=EntityKind.PULL_REQUEST, number__in=pr_numbers
        ).exclude(state__in=["merged", "closed"]):
            by_id[entity.id] = entity
    return list(by_id.values())


def _trigger_for_check_entity(entity: ExternalEntity, sha: str, fallback_trigger: Optional[str]) -> Optional[str]:
    checks = (entity.data or {}).get("checks") or {}
    if sha and checks.get("sha") == sha:
        combined_state = checks.get("state")
        if combined_state == "success":
            return AutomationTrigger.CHECK_PASSED
        if combined_state == "failure":
            return AutomationTrigger.CHECK_FAILED
        return None
    return fallback_trigger


@on(Provider.GITHUB, "check_run", "completed")
@on(Provider.GITHUB_ENTERPRISE, "check_run", "completed")
def run_check_run_automations(ctx: EventContext):
    if ctx.installation is None or ctx.installation.suspended_at:
        return "unlinked"
    repository = repository_for(ctx)
    run = ctx.payload.get("check_run") or {}
    if repository is None or not run:
        return "no-repository"
    conclusion = (run.get("conclusion") or "").lower()
    fallback = None
    if conclusion == "success":
        fallback = AutomationTrigger.CHECK_PASSED
    elif conclusion in FAILING:
        fallback = AutomationTrigger.CHECK_FAILED
    sha = run.get("head_sha") or ""
    numbers = [pr.get("number") for pr in (run.get("pull_requests") or []) if pr.get("number")]
    total = 0
    for entity in _entities_for_check(repository, sha, numbers):
        trigger = _trigger_for_check_entity(entity, sha, fallback)
        if trigger:
            total += len(evaluate_automations(entity, trigger, ctx.installation, delivery_id=_delivery_id(ctx)))
    return {"executed": total}


@on(Provider.GITHUB, "check_suite", "completed")
@on(Provider.GITHUB_ENTERPRISE, "check_suite", "completed")
def run_check_suite_automations(ctx: EventContext):
    if ctx.installation is None or ctx.installation.suspended_at:
        return "unlinked"
    repository = repository_for(ctx)
    suite = ctx.payload.get("check_suite") or {}
    if repository is None or not suite:
        return "no-repository"
    conclusion = (suite.get("conclusion") or "").lower()
    fallback = None
    if conclusion == "success":
        fallback = AutomationTrigger.CHECK_PASSED
    elif conclusion in FAILING:
        fallback = AutomationTrigger.CHECK_FAILED
    sha = suite.get("head_sha") or ""
    numbers = [pr.get("number") for pr in (suite.get("pull_requests") or []) if pr.get("number")]
    total = 0
    for entity in _entities_for_check(repository, sha, numbers):
        trigger = _trigger_for_check_entity(entity, sha, fallback)
        if trigger:
            total += len(evaluate_automations(entity, trigger, ctx.installation, delivery_id=_delivery_id(ctx)))
    return {"executed": total}


@on(Provider.GITHUB, "status")
@on(Provider.GITHUB_ENTERPRISE, "status")
def run_status_automations(ctx: EventContext):
    if ctx.installation is None or ctx.installation.suspended_at:
        return "unlinked"
    repository = repository_for(ctx)
    state = (ctx.payload.get("state") or "").lower()
    sha = ctx.payload.get("sha") or ""
    if repository is None or not sha:
        return "no-repository"
    fallback = None
    if state == "success":
        fallback = AutomationTrigger.CHECK_PASSED
    elif state in ("failure", "error"):
        fallback = AutomationTrigger.CHECK_FAILED
    else:
        return "ignored"
    total = 0
    for entity in _entities_for_check(repository, sha, []):
        trigger = _trigger_for_check_entity(entity, sha, fallback)
        if trigger:
            total += len(evaluate_automations(entity, trigger, ctx.installation, delivery_id=_delivery_id(ctx)))
    return {"executed": total}
