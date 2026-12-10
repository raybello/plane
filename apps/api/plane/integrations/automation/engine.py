# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""PR lifecycle -> work item state automation.

For a PR event we find, per linked work item, the project's rule for that
event (most specific first: repository + target branch, then branch, then
repository, then any) and move the item to the rule's state.

- Only `closes` and `contributes` links automate; `contributes` links never
  apply the merged/closed states (they only move work forward).
- With several closing PRs, an item moves to a stage only when every open
  closing PR has reached it (merged waits for the last PR).
- "Prevent moving backwards" compares state groups (backlog < unstarted <
  started < completed < cancelled), then the state's sequence.
- A project with no rules uses defaults: opened -> first started state,
  merged -> first completed state.
"""

import logging
import re
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional

from plane.db.models import Issue, State
from plane.integrations.activity import record_integration_activity
from plane.integrations.constants import EntityKind, LinkType, PREvent, Provider
from plane.integrations.models import ExternalEntity, IntegrationSetting, PRAutomationRule, WorkItemExternalLink
from plane.integrations.workitems import first_state, set_state

logger = logging.getLogger("plane.integrations")

# How far along a PR is; an item only moves to a stage every closing PR has reached.
STAGE = {
    PREvent.DRAFT_OPENED: 0,
    PREvent.OPENED: 1,
    PREvent.REOPENED: 1,
    PREvent.READY_FOR_REVIEW: 1,
    PREvent.REVIEW_REQUESTED: 2,
    PREvent.CHANGES_REQUESTED: 3,
    PREvent.APPROVED: 3,
    PREvent.READY_TO_MERGE: 4,
    PREvent.MERGED: 5,
    PREvent.CLOSED: 5,
}
# When a project has no rule for these events, fall back to the rule for the parent event.
FALLBACK = {
    PREvent.REOPENED: PREvent.OPENED,
    PREvent.READY_FOR_REVIEW: PREvent.OPENED,
}
FINISHING = {PREvent.MERGED, PREvent.CLOSED}
GROUP_ORDER = {"backlog": 0, "unstarted": 1, "triage": 1, "started": 2, "completed": 3, "cancelled": 4}

DEFAULT_RULES = {
    PREvent.DRAFT_OPENED: "started",
    PREvent.OPENED: "started",
    PREvent.MERGED: "completed",
}

EVENT_LABEL = {
    PREvent.DRAFT_OPENED: "draft opened",
    PREvent.OPENED: "opened",
    PREvent.READY_FOR_REVIEW: "marked ready for review",
    PREvent.REVIEW_REQUESTED: "review requested",
    PREvent.CHANGES_REQUESTED: "changes requested",
    PREvent.APPROVED: "approved",
    PREvent.READY_TO_MERGE: "ready to merge",
    PREvent.MERGED: "merged",
    PREvent.CLOSED: "closed without merging",
    PREvent.REOPENED: "reopened",
}


def config_key(project_id) -> str:
    return f"automation:{project_id}"


def project_config(project) -> Dict:
    row = IntegrationSetting.objects.filter(
        workspace_id=project.workspace_id, provider=Provider.GITHUB, key=config_key(project.id)
    ).first()
    value = row.value if row else {}
    return {"enabled": value.get("enabled", True), "prevent_backwards": value.get("prevent_backwards", False)}


def save_project_config(project, *, enabled: bool, prevent_backwards: bool) -> Dict:
    IntegrationSetting.objects.update_or_create(
        workspace_id=project.workspace_id,
        provider=Provider.GITHUB,
        key=config_key(project.id),
        defaults={"value": {"enabled": bool(enabled), "prevent_backwards": bool(prevent_backwards)}},
    )
    return project_config(project)


def branch_matches(rule: PRAutomationRule, base_ref: str) -> bool:
    pattern = rule.base_branch_pattern
    if not pattern:
        return True
    if rule.is_regex:
        try:
            return re.fullmatch(pattern, base_ref or "") is not None
        except re.error:
            return False
    return pattern == base_ref


def _specificity(rule: PRAutomationRule):
    # Lower sorts first: branch-specific beats any-branch, repo-specific beats any-repo.
    return (0 if rule.base_branch_pattern else 1, 0 if rule.repository_id else 1, rule.sequence)


@dataclass
class Decision:
    matched: bool  # a rule (or default) applies to this event
    state: Optional[State]  # None with matched=True means an explicit "no action"


def resolve_rule(project, event: str, repository_id, base_ref: str, rules: Optional[List[PRAutomationRule]] = None):
    """The state to move to for `event`, honouring specificity and fallbacks."""
    if rules is None:
        rules = list(PRAutomationRule.objects.filter(project=project, is_active=True).select_related("target_state"))
    if not rules:
        group = DEFAULT_RULES.get(event)
        if group is None and event in FALLBACK:
            group = DEFAULT_RULES.get(FALLBACK[event])
        return Decision(matched=group is not None, state=first_state(project.id, group) if group else None)

    for candidate_event in (event, FALLBACK.get(event)):
        if candidate_event is None:
            continue
        matching = [
            rule
            for rule in rules
            if rule.event == candidate_event
            and (rule.repository_id is None or rule.repository_id == repository_id)
            and branch_matches(rule, base_ref)
        ]
        if matching:
            best = sorted(matching, key=_specificity)[0]
            return Decision(matched=True, state=best.target_state)
    return Decision(matched=False, state=None)


def is_backwards(current: Optional[State], target: State) -> bool:
    if current is None:
        return False
    current_rank = (GROUP_ORDER.get(current.group, 0), current.sequence)
    target_rank = (GROUP_ORDER.get(target.group, 0), target.sequence)
    return target_rank < current_rank


def _other_closing_prs_behind(issue, entity: ExternalEntity, stage: int) -> bool:
    """True when another open PR that closes this item hasn't reached `stage` yet."""
    others = (
        WorkItemExternalLink.objects.filter(
            issue=issue, is_skipped=False, link_type=LinkType.CLOSES, entity__kind=EntityKind.PULL_REQUEST
        )
        .exclude(entity=entity)
        .select_related("entity")
    )
    for link in others:
        other = link.entity
        if other.state == "closed":
            continue  # abandoned PRs don't hold the item back
        other_stage = other.data.get("stage")
        if other.state == "merged":
            other_stage = STAGE[PREvent.MERGED]
        if other_stage is None or other_stage < stage:
            return True
    return False


def _other_closing_prs_alive(issue, entity: ExternalEntity) -> bool:
    return (
        WorkItemExternalLink.objects.filter(
            issue=issue, is_skipped=False, link_type=LinkType.CLOSES, entity__kind=EntityKind.PULL_REQUEST
        )
        .exclude(entity=entity)
        .exclude(entity__state="closed")
        .exists()
    )


def record_stage(entity: ExternalEntity, event: str) -> None:
    """Remember the furthest stage the PR is at (drafts and reopenings can move it back)."""
    stage = STAGE.get(event)
    if stage is None:
        return
    current = entity.data.get("stage")
    if (
        event in (PREvent.DRAFT_OPENED, PREvent.REOPENED, PREvent.CHANGES_REQUESTED)
        or current is None
        or stage > current
    ):
        entity.data = {**entity.data, "stage": stage, "last_event": event}
        ExternalEntity.objects.filter(pk=entity.pk).update(data=entity.data)


def apply_event(entity: ExternalEntity, event: str, actor, links: Optional[Iterable[WorkItemExternalLink]] = None):
    """Move the work items linked to `entity` for a PR event. Returns [(issue_key, state_name)] moved."""
    if entity.kind != EntityKind.PULL_REQUEST:
        return []
    record_stage(entity, event)
    stage = STAGE.get(event, 0)
    base_ref = entity.data.get("base_ref", "")
    if links is None:
        links = WorkItemExternalLink.objects.filter(entity=entity, is_skipped=False)
    links = [
        link
        for link in links
        if link.link_type in (LinkType.CLOSES, LinkType.CONTRIBUTES)
        and not (link.link_type == LinkType.CONTRIBUTES and event in FINISHING)
    ]
    moved = []
    rules_cache: Dict = {}
    for link in links:
        issue = Issue.issue_objects.filter(pk=link.issue_id).select_related("project", "state").first()
        if issue is None:
            continue
        project = issue.project
        config = project_config(project)
        if not config["enabled"]:
            continue
        if project.id not in rules_cache:
            rules_cache[project.id] = list(
                PRAutomationRule.objects.filter(project=project, is_active=True).select_related("target_state")
            )
        decision = resolve_rule(project, event, entity.repository_id, base_ref, rules_cache[project.id])
        target = decision.state
        if target is None or target.project_id != project.id:
            continue
        if link.link_type == LinkType.CLOSES:
            if event == PREvent.CLOSED and _other_closing_prs_alive(issue, entity):
                continue  # another PR still delivers this item
            if event != PREvent.CLOSED and _other_closing_prs_behind(issue, entity, stage):
                continue
        if config["prevent_backwards"] and is_backwards(issue.state, target):
            continue
        if set_state(issue, target, actor):
            record_integration_activity(
                issue,
                verb="automated",
                comment=f"pull request #{entity.number} {EVENT_LABEL.get(event, event)} → {target.name}",
                actor=actor,
                new_value=entity.url,
            )
            moved.append((f"{project.identifier}-{issue.sequence_id}", target.name))
    return moved


def apply_commit_event(entity: ExternalEntity, *, on_default_branch: bool, actor, links=None):
    """Commit linking: pushed -> the project's "opened" rule (started by default); reaching the
    default branch -> its "merged" rule (completed by default). Commits never move an item backwards,
    and only closing links complete an item."""
    if entity.kind != EntityKind.COMMIT:
        return []
    branch = entity.data.get("branch", "")
    if links is None:
        links = WorkItemExternalLink.objects.filter(entity=entity, is_skipped=False)
    moved = []
    for link in links:
        if link.link_type not in (LinkType.CLOSES, LinkType.CONTRIBUTES):
            continue
        # Contributing commits only move work forward, even once they land on the default branch.
        event = PREvent.MERGED if on_default_branch and link.link_type == LinkType.CLOSES else PREvent.OPENED
        issue = Issue.issue_objects.filter(pk=link.issue_id).select_related("project", "state").first()
        if issue is None or not project_config(issue.project)["enabled"]:
            continue
        target = resolve_rule(issue.project, event, entity.repository_id, branch).state
        if target is None or target.project_id != issue.project_id or is_backwards(issue.state, target):
            continue
        if set_state(issue, target, actor):
            where = "landed on the default branch" if event == PREvent.MERGED else "pushed"
            record_integration_activity(
                issue,
                verb="automated",
                comment=f"commit {entity.external_id[:7]} {where} → {target.name}",
                actor=actor,
                new_value=entity.url,
            )
            moved.append((f"{issue.project.identifier}-{issue.sequence_id}", target.name))
    return moved
