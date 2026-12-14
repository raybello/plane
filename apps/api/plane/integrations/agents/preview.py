# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Dry run of PR and commit linking (AGENT_PLAN B2): what would link, how, and what automation would fire.

It runs the same parser (`linking/parser.py`) and the same planning step (`linking/service.plan_links`)
as the webhook handlers, and writes nothing.
"""

import difflib
import re
from typing import Any, Dict, List, Optional, Set

from plane.integrations.agents.attribution import active_agents, attribution_data, detect_agent, planned_assignment
from plane.integrations.agents.identity import get_agent_for_user
from plane.integrations.agents.resolve import _visible_projects, suggest_identifiers
from plane.integrations.automation.engine import is_backwards, project_config, resolve_rule
from plane.integrations.constants import AutomationTrigger, EntityKind, LinkType, PREvent
from plane.integrations.github.pull_requests import PR_LINK_SOURCES
from plane.integrations.linking.parser import (
    MODE_LINEAR,
    ParseResult,
    _strip_quotes_and_code,
)
from plane.integrations.linking.service import LinkPlan, existing_links, parser_for, plan_links
from plane.integrations.models import (
    ExternalEntity,
    IntegrationAutomationRule,
    IntegrationRepository,
    PRAutomationRule,
)
from plane.integrations.preferences import get_settings
from plane.integrations.workitems import resolve_work_items, work_item_key

MAX_COMMITS = 100
_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_/-])([A-Za-z][A-Za-z0-9]{0,11})-(\d+)(?![A-Za-z0-9_-])")
DONE_GROUPS = ("completed", "cancelled")


class _Automation:
    """What state automation and automation rules would do for a link (read-only, cached per project)."""

    def __init__(self, repository: Optional[IntegrationRepository], base_ref: str):
        self.repository_id = repository.id if repository else None
        self.base_ref = base_ref
        self._rules: Dict[Any, list] = {}
        self._custom: Dict[Any, list] = {}

    def _project_rules(self, project):
        if project.id not in self._rules:
            self._rules[project.id] = list(
                PRAutomationRule.objects.filter(project=project, is_active=True).select_related("target_state")
            )
            self._custom[project.id] = list(
                IntegrationAutomationRule.objects.filter(project=project, enabled=True).values_list(
                    "name", "trigger_type"
                )
            )
        return self._rules[project.id], self._custom[project.id]

    def _step(self, issue, event: str, label: str, branch: str, rules) -> Dict[str, Any]:
        target = resolve_rule(issue.project, event, self.repository_id, branch, rules).state
        step: Dict[str, Any] = {"when": label, "moves_to": None}
        if target is None or target.project_id != issue.project_id:
            step["note"] = "no state change configured"
        elif issue.state_id == target.id:
            step["note"] = f"already in {target.name}"
        elif is_backwards(issue.state, target) and (
            label.startswith("commit") or project_config(issue.project)["prevent_backwards"]
        ):
            step["note"] = f"won't move back from {issue.state.name} to {target.name}"
        else:
            step["moves_to"] = target.name
        return step

    def for_pull_request(self, issue, link_type: str, draft: bool) -> List[Dict[str, Any]]:
        if link_type not in (LinkType.CLOSES, LinkType.CONTRIBUTES):
            return []
        if not project_config(issue.project)["enabled"]:
            return [{"when": "any PR event", "moves_to": None, "note": "PR automation is off for this project"}]
        rules, custom = self._project_rules(issue.project)
        opened = PREvent.DRAFT_OPENED if draft else PREvent.OPENED
        steps = [self._step(issue, opened, "draft PR opened" if draft else "PR opened", self.base_ref, rules)]
        if link_type == LinkType.CLOSES:
            steps.append(self._step(issue, PREvent.MERGED, "PR merged", self.base_ref, rules))
        triggers = {
            AutomationTrigger.PR_DRAFT_OPENED if draft else AutomationTrigger.PR_OPENED,
            AutomationTrigger.PR_MERGED,
        }
        for name, trigger in custom:
            if trigger in triggers:
                steps.append(
                    {
                        "when": trigger.replace("_", " "),
                        "rule": name,
                        "note": "automation rule (if its conditions match)",
                    }
                )
        return steps

    def for_commit(self, issue, link_type: str, branch: str) -> List[Dict[str, Any]]:
        if link_type not in (LinkType.CLOSES, LinkType.CONTRIBUTES):
            return []
        if not project_config(issue.project)["enabled"]:
            return [{"when": "commit pushed", "moves_to": None, "note": "PR automation is off for this project"}]
        rules, _ = self._project_rules(issue.project)
        steps = [self._step(issue, PREvent.OPENED, "commit pushed", branch, rules)]
        if link_type == LinkType.CLOSES:
            steps.append(self._step(issue, PREvent.MERGED, "commit lands on the default branch", branch, rules))
        return steps


def _final_links(plan: LinkPlan, existing: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The links that would be active after applying `plan`, as (issue, link_type, source, action)."""
    removed = {link.pk for link in plan.remove} | {link.pk for link in plan.skip_existing}
    touched = set()
    final = []
    for issue, ref in plan.create:
        final.append((issue, ref.link_type, ref.source, "create"))
    for action, pairs in (("enable", plan.enable), ("update", plan.update), ("keep", plan.keep)):
        for link, ref in pairs:
            touched.add(link.pk)
            final.append((link.issue, ref.link_type, ref.source, action))
    for link, _ref in plan.manual:
        touched.add(link.pk)
        final.append((link.issue, link.link_type, link.source, "manual"))
    for link in existing.values():
        if link.pk in touched or link.pk in removed or link.is_skipped:
            continue
        final.append((link.issue, link.link_type, link.source, "unchanged"))
    return final


def _describe(issue, link_type, source, action, visible, automation) -> Dict[str, Any]:
    item = {
        "work_item": work_item_key(issue),
        "link_type": link_type,
        "closes": link_type == LinkType.CLOSES,
        "source": source,
        "action": action,
        "automation": automation,
    }
    if issue.project_id in visible:
        item.update(
            {
                "title": issue.name,
                "state": issue.state.name if issue.state_id else None,
                "state_group": issue.state.group if issue.state_id else None,
            }
        )
    return item


class _Preview:
    def __init__(self, workspace, user, repository, base_ref):
        self.workspace = workspace
        self.user = user
        self.parser = parser_for(workspace)
        self.settings = get_settings(workspace.id)
        self.automation = _Automation(repository, base_ref)
        self.visible = set(_visible_projects(workspace, user).values_list("id", flat=True))
        self.warnings: List[str] = []
        self._warned = set()

    def warn(self, message: str) -> None:
        if message not in self._warned:
            self._warned.add(message)
            self.warnings.append(message)

    def check(self, result: ParseResult, plan: LinkPlan, final, where: str) -> None:
        for ref in plan.missing:
            suggestions = suggest_identifiers(self.workspace, ref.identifier, ref.sequence, user=self.user)
            hint = f" Did you mean {' or '.join(suggestions[:3])}?" if suggestions else ""
            self.warn(f"{ref.key} ({where}) doesn't exist, or is archived or a draft, so it won't link.{hint}")
        for key in plan.missing_skips:
            self.warn(f"'skip {key}' ({where}) names a work item that doesn't exist.")
        for link, _ref in plan.blocked:
            self.warn(
                f"{work_item_key(link.issue)} was unlinked by hand, so the text won't link it again. "
                "Link it in Plane to restore it."
            )
        for link, ref in plan.manual:
            if link.link_type != ref.link_type:
                self.warn(
                    f"{work_item_key(link.issue)} was linked by hand as '{link.link_type}'; "
                    f"the text says '{ref.link_type}' but the manual link wins."
                )
        for link in plan.remove:
            self.warn(f"{work_item_key(link.issue)} would be unlinked: the {where} no longer mentions it.")
        for issue, link_type, _source, _action in final:
            if link_type == LinkType.CLOSES and issue.state_id and issue.state.group in DONE_GROUPS:
                self.warn(
                    f"{work_item_key(issue)} is already {issue.state.name} ({issue.state.group}); a closing link "
                    f"won't reopen it. Use 'Refs {work_item_key(issue)}' if the work only relates to it."
                )
        for project_key, link_type in result.new_items:
            if not self.settings["create_from_new_enabled"]:
                self.warn(
                    f"{project_key}-NEW won't create a work item: creating from PROJ-NEW is off for the workspace."
                )
            elif link_type != LinkType.CLOSES:
                self.warn(
                    f"{project_key}-NEW has no closing word, so the new work item is linked as a reference and won't "
                    f"complete on merge. Write 'Closes {project_key}-NEW' or 'Plane: closes {project_key}-NEW'."
                )

    def check_attribution(self, found, where: str) -> None:
        """An agent previewing its own PR that nothing attributes to it."""
        caller = get_agent_for_user(self.user)
        if caller is None or (found and found["agent"].id == caller.id):
            return
        if found:
            self.warn(f"The {where} would be attributed to {found['agent'].name}, not to you ({caller.name}).")
            return
        logins = ", ".join(caller.github_logins or []) or "none registered"
        self.warn(
            f"Nothing attributes the {where} to {caller.name}: add 'Plane-Agent: {caller.slug}' to the description, "
            f"or open it from one of {caller.name}'s GitHub logins ({logins}). Otherwise auto-assign treats the "
            "GitHub author as a person."
        )

    def unknown_prefixes(self, texts: List[str]) -> None:
        identifiers = self.parser.identifiers
        for text in texts:
            for key, number in _TOKEN_RE.findall(text or ""):
                key = key.upper()
                if key in identifiers:
                    continue
                close = difflib.get_close_matches(key, list(identifiers), n=1, cutoff=0.6)
                if close:
                    self.warn(
                        f"{key}-{number} looks like a work item ID, but {key} isn't a project in this workspace. "
                        f"Did you mean {close[0]}-{number}?"
                    )

    def unlinked_mentions(self, body: str, result: ParseResult) -> None:
        """Linear mode: a bare ID in the description needs a magic word."""
        if self.parser.mode != MODE_LINEAR or not body:
            return
        linked = set(result.by_key()) | result.skipped
        for key, number in _TOKEN_RE.findall(_strip_quotes_and_code(body)):
            ident = f"{key.upper()}-{int(number)}"
            if key.upper() in self.parser.identifiers and ident not in linked:
                self.warn(
                    f"{ident} is mentioned in the description without a magic word, so it won't link. "
                    f"Write 'Fixes {ident}' to close it or 'Refs {ident}' to reference it."
                )


def _agent_summary(found) -> Optional[Dict[str, Any]]:
    data = attribution_data(found)
    if data is None:
        return None
    name = data["name"]
    return {
        **data,
        "effect": (
            f"Links and state changes are recorded as {name}. Auto-assign gives an item with nobody assigned to "
            f"the person who handed it to {name} (or {name}'s owner), never to the bot."
        ),
    }


def _add_assignments(items: List[Dict[str, Any]], final, found, preview) -> None:
    """Agent work: who auto-assign would add to each newly linked item."""
    for item, (issue, _link_type, _source, action) in zip(items, final):
        if action in ("create", "enable"):
            planned = planned_assignment(issue, found["agent"], preview.settings)
            if issue.project_id not in preview.visible:
                planned = {"person": None if planned["person"] is None else "someone", "agent": planned["agent"]}
            item["assign"] = planned


def _find_pull_request(repository, number, branch) -> Optional[ExternalEntity]:
    if repository is None:
        return None
    queryset = ExternalEntity.objects.filter(repository=repository, kind=EntityKind.PULL_REQUEST)
    if number:
        return queryset.filter(number=number).first()
    if branch:
        return queryset.filter(data__head_ref=branch, state__in=("open", "draft")).order_by("-updated_at").first()
    return None


def preview_links(
    workspace,
    user,
    *,
    branch: str = "",
    title: str = "",
    body: str = "",
    commits: Optional[List[str]] = None,
    repository: str = "",
    number: Optional[int] = None,
    base_branch: str = "",
    draft: bool = False,
    project_ids: Optional[Set[str]] = None,
    author: str = "",
) -> Dict[str, Any]:
    """What linking a PR (branch, title, body) and its commit messages would do. Writes nothing.

    project_ids (a scoped agent token's projects) further limits which items show titles and states.
    author is the GitHub login that opens the PR or authors the commits (default: the existing PR's author);
    with it and the trailers in the texts, `agent` reports which registered agent the work is attributed to (D2).
    """
    repo = None
    pre_warnings = []
    if repository:
        repo = IntegrationRepository.objects.filter(
            workspace=workspace, full_name__iexact=repository.strip(), removed_at__isnull=True
        ).first()
        if repo is None:
            pre_warnings.append(
                f"{repository} isn't connected to this workspace, so nothing would link from it. "
                "Connect the repository in workspace settings → GitHub."
            )
    base_ref = base_branch or (repo.default_branch if repo else "") or ""
    preview = _Preview(workspace, user, repo, base_ref)
    if project_ids is not None:
        preview.visible = {pid for pid in preview.visible if str(pid) in project_ids}
    for message in pre_warnings:
        preview.warn(message)

    entity = _find_pull_request(repo, number, branch)
    pr_section: Dict[str, Any] = {
        "existing": {"repository": repo.full_name, "number": entity.number, "url": entity.url} if entity else None,
        "links": [],
        "skipped": [],
        "new_items": [],
        "agent": None,
    }
    keys_seen = set()
    agents = active_agents(workspace.id)
    pr_login = author or (entity.author_login if entity else "")
    if branch or title or body:
        found = detect_agent(workspace.id, login=pr_login, texts=[body], agents=agents)
        pr_section["agent"] = _agent_summary(found)
        result = preview.parser.parse_pull_request(branch=branch, title=title, body=body)
        existing = existing_links(entity)
        issues = resolve_work_items(workspace.id, set(result.by_key()) | result.skipped)
        plan = plan_links(result, issues=issues, existing=existing, sources=PR_LINK_SOURCES)
        final = _final_links(plan, existing)
        pr_section["links"] = [
            _describe(
                issue,
                link_type,
                source,
                action,
                preview.visible,
                preview.automation.for_pull_request(issue, link_type, draft),
            )
            for issue, link_type, source, action in final
        ]
        if found:
            _add_assignments(pr_section["links"], final, found, preview)
        preview.check_attribution(found, "pull request")
        pr_section["removed"] = [work_item_key(link.issue) for link in plan.remove + plan.skip_existing]
        pr_section["skipped"] = sorted(result.skipped)
        pr_section["new_items"] = [
            {
                "project": key,
                "link_type": link_type,
                "will_create": bool(preview.settings["create_from_new_enabled"]),
            }
            for key, link_type in result.new_items
        ]
        keys_seen.update(item["work_item"] for item in pr_section["links"])
        preview.check(result, plan, final, "pull request")
        preview.unlinked_mentions(body, result)

    commit_sections = []
    for index, message in enumerate((commits or [])[:MAX_COMMITS]):
        message = str(message or "")
        result = preview.parser.parse_commit(message)
        issues = resolve_work_items(workspace.id, set(result.by_key()) | result.skipped)
        plan = plan_links(result, issues=issues, existing={}, sources=("commit",))
        final = _final_links(plan, {})
        links = [
            _describe(
                issue,
                link_type,
                source,
                action,
                preview.visible,
                preview.automation.for_commit(issue, link_type, branch),
            )
            for issue, link_type, source, action in final
        ]
        found = detect_agent(workspace.id, login=author, texts=[message], agents=agents)
        if found:
            _add_assignments(links, final, found, preview)
        keys_seen.update(item["work_item"] for item in links)
        commit_sections.append(
            {
                "index": index,
                "summary": message.split("\n", 1)[0][:200],
                "links": links,
                "skipped": sorted(result.skipped),
                "agent": _agent_summary(found),
            }
        )
        preview.check(result, plan, final, f"commit {index + 1}")

    preview.unknown_prefixes([branch, title, body, *[str(m or "") for m in (commits or [])]])
    if not keys_seen and not pr_section["new_items"]:
        preview.warn(
            "Nothing would link. Put the work item ID in the branch name or PR title (KEY-123), "
            "or add a trailer such as 'Plane: closes KEY-123' to the description."
        )
    return {
        "mode": preview.parser.mode,
        "pull_request": pr_section,
        "commits": commit_sections,
        "would_link": sorted(keys_seen),
        "warnings": preview.warnings,
    }
