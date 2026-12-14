# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Agent-aware completion (AGENT_PLAN F1, F2).

F1: when an agent's pull request is merged, post its "Summary" and "Test plan" sections as a comment on
each work item it closes or contributes to, and tick the work item's checklist items that the PR body
reports as done (`- [x] …`). Off by default (`agent_pr_summary_on_merge`).

F2: a `/plane split [KEY-1]` comment on a pull request turns the PR body's unchecked task list items into
sub-work-items of the linked work item, and replies on the PR with what it created. On by default
(`pr_split_command_enabled`); only people who can edit the work item may run it, and it is idempotent.
"""

import logging
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

from bs4 import BeautifulSoup
from django.db import transaction
from django.utils.html import strip_tags

from plane.db.models import Issue, IssueComment, ProjectMember
from plane.integrations.agents.attribution import actor_for, attributed_agent
from plane.integrations.bot import ensure_bot_project_member
from plane.integrations.constants import EntityKind, LinkType, Provider
from plane.integrations.events.registry import EventContext, on
from plane.integrations.github.client import GitHubClient
from plane.integrations.github.errors import GitHubError
from plane.integrations.github.markup import EMPTY_HTML, markdown_to_html
from plane.integrations.github.pull_requests import repository_for
from plane.integrations.models import ExternalEntity, WorkItemExternalLink
from plane.integrations.preferences import get_settings
from plane.integrations.users import find_plane_user
from plane.integrations.workitems import _emit_update, resolve_work_items, work_item_key

logger = logging.getLogger("plane.integrations.agents")

COMMENT_SOURCE = "github"
SUMMARY_SECTIONS = ("summary", "test plan")
SPLIT_MARK = "<!-- plane-split -->"
MEMBER = 15
MAX_SPLIT_ITEMS = 25

_HEADING_RE = re.compile(r"^(?P<hashes>#{1,6})\s+(?P<text>.+?)\s*#*\s*$")
_TASK_RE = re.compile(r"^\s*[-*+]\s+\[(?P<mark>[ xX])\]\s+(?P<text>.+?)\s*$")
_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_FENCE_RE = re.compile(r"^\s*(```|~~~)")
_SPLIT_RE = re.compile(r"^\s*/plane\s+split\b(?P<args>[^\n]*)$", re.IGNORECASE | re.MULTILINE)
_KEY_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9]{0,11}-\d+\b")


# --- Markdown helpers ---------------------------------------------------------------------------


def _lines_outside_code(markdown: str) -> Iterable[str]:
    fenced = False
    for line in _COMMENT_RE.sub("", markdown or "").splitlines():
        if _FENCE_RE.match(line):
            fenced = not fenced
            continue
        if not fenced:
            yield line


def extract_sections(markdown: str, names: Iterable[str] = SUMMARY_SECTIONS) -> Dict[str, str]:
    """Body of each heading whose text matches one of `names` (case-insensitive), up to the next heading of the
    same or a higher level. Keys are the wanted names; empty sections are left out."""
    wanted = [name.lower() for name in names]
    found: Dict[str, List[str]] = {}
    current: Optional[str] = None
    level = 0
    fenced = False
    for line in _COMMENT_RE.sub("", markdown or "").splitlines():
        if _FENCE_RE.match(line):
            fenced = not fenced
        heading = None if fenced else _HEADING_RE.match(line)
        if heading:
            depth = len(heading.group("hashes"))
            text = heading.group("text").strip().rstrip(":").lower()
            if current is not None and depth <= level:
                current = None
            if current is None and text in wanted and text not in found:
                current, level = text, depth
                found[current] = []
                continue
        if current is not None:
            found[current].append(line)
    return {name: "\n".join(lines).strip() for name, lines in found.items() if "\n".join(lines).strip()}


def task_items(markdown: str) -> List[Tuple[bool, str]]:
    """(checked, text) for each task list item outside code blocks."""
    items = []
    for line in _lines_outside_code(markdown):
        match = _TASK_RE.match(line)
        if match:
            items.append((match.group("mark").lower() == "x", match.group("text").strip()))
    return items


def _normalize(text: str) -> str:
    text = re.sub(r"[`*_~\[\]()]", " ", text or "")
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s-]", " ", text.lower())).strip()


def _same_item(a: str, b: str) -> bool:
    a, b = _normalize(a), _normalize(b)
    if not a or not b:
        return False
    if a == b:
        return True
    shorter, longer = sorted((a, b), key=len)
    return len(shorter) >= 12 and shorter in longer


# --- F1: PR summary and acceptance criteria on merge --------------------------------------------


def _target_issues(entity: ExternalEntity) -> List[Issue]:
    links = (
        WorkItemExternalLink.objects.filter(
            entity=entity, is_skipped=False, link_type__in=[LinkType.CLOSES, LinkType.CONTRIBUTES]
        )
        .select_related("issue__project", "issue__workspace")
        .order_by("created_at")
    )
    issues, seen = [], set()
    for link in links:
        if link.issue_id not in seen and link.issue.deleted_at is None:
            seen.add(link.issue_id)
            issues.append(link.issue)
    return issues


def tick_checklist(description_html: str, done: Iterable[str]) -> Tuple[str, List[str]]:
    """Mark the description's unchecked task items that match one of `done` as checked."""
    done = [text for text in done if text]
    if not description_html or not done:
        return description_html, []
    soup = BeautifulSoup(description_html, "html.parser")
    ticked = []
    for li in soup.find_all("li", attrs={"data-type": "taskItem"}):
        if li.get("data-checked") == "true":
            continue
        text = li.get_text(" ", strip=True)
        if any(_same_item(text, item) for item in done):
            li["data-checked"] = "true"
            box = li.find("input", attrs={"type": "checkbox"})
            if box is not None:
                box["checked"] = "checked"
            ticked.append(text)
    return (str(soup), ticked) if ticked else (description_html, [])


def _summary_html(entity: ExternalEntity, agent, sections: Dict[str, str], ticked: List[str], client) -> str:
    repo = entity.repository.full_name if entity.repository_id else ""
    who = f" by {agent.name}" if agent is not None else ""
    head = f'<p>Merged <a href="{entity.url}">{repo}#{entity.number}</a>{who}.</p>'
    parts = [head]
    for name in SUMMARY_SECTIONS:
        if sections.get(name):
            try:
                body = markdown_to_html(client, sections[name], repo or None)
            except GitHubError:
                body = f"<pre>{strip_tags(sections[name])}</pre>"
            if body and body != EMPTY_HTML:
                parts.append(f"<h3>{name.capitalize()}</h3>{body}")
    if ticked:
        items = "".join(f"<li>{strip_tags(text)}</li>" for text in ticked)
        parts.append(f"<p>Acceptance criteria ticked from the PR checklist:</p><ul>{items}</ul>")
    return "".join(parts)


def post_merge_summary(entity: ExternalEntity, pr: Dict[str, Any], client=None) -> Dict[str, Any]:
    """F1 for one merged PR. Returns {"posted": [...keys], "ticked": {key: [...]}}; idempotent per work item."""
    result: Dict[str, Any] = {"posted": [], "ticked": {}}
    agent = attributed_agent(entity)
    if agent is None or not get_settings(entity.workspace_id).get("agent_pr_summary_on_merge"):
        return result
    body = pr.get("body") or ""
    sections = extract_sections(body)
    done = [text for checked, text in task_items(body) if checked]
    if not sections and not done:
        return result
    done_for = set((entity.data or {}).get("agent_summary_posted") or [])
    installation = entity.repository.installation if entity.repository_id else None
    if client is None and installation is not None:
        client = GitHubClient.for_installation(installation)
    actor = actor_for(entity, installation.bot_user if installation else agent.bot_user)
    for issue in _target_issues(entity):
        if str(issue.id) in done_for:
            continue
        key = work_item_key(issue)
        ticked: List[str] = []
        with transaction.atomic():
            if done:
                html, ticked = tick_checklist(issue.description_html or "", done)
                if ticked:
                    before = {"description_html": issue.description_html}
                    issue.description_html = html
                    issue.description_stripped = strip_tags(html).strip() or None
                    issue.description_binary = None  # the editor rebuilds it from the HTML
                    issue.save(update_fields=["description_html", "description_stripped", "description_binary"])
                    _emit_update(issue, actor, {"description_html": html}, before)
            ensure_bot_project_member(issue.project, actor)
            comment = IssueComment(
                issue_id=issue.id,
                project_id=issue.project_id,
                workspace_id=issue.workspace_id,
                comment_html=_summary_html(entity, agent, sections, ticked, client),
                actor=actor,
                external_source=COMMENT_SOURCE,
                external_id=f"agent-summary:{entity.id}:{issue.id}",
            )
            comment.save(created_by_id=actor.id)
            done_for.add(str(issue.id))
            entity.data = {**(entity.data or {}), "agent_summary_posted": sorted(done_for)}
            ExternalEntity.objects.filter(pk=entity.pk).update(data=entity.data)
        result["posted"].append(key)
        if ticked:
            result["ticked"][key] = ticked
    return result


@on(Provider.GITHUB, "pull_request", "closed")
@on(Provider.GITHUB_ENTERPRISE, "pull_request", "closed")
def handle_agent_pr_merged(ctx: EventContext):
    entity = ctx.shared.get("pull_request")
    pr = ctx.payload.get("pull_request") or {}
    if entity is None or ctx.shared.get("stale") or not pr.get("merged"):
        return "skipped"
    try:
        return post_merge_summary(entity, pr)
    except Exception:  # noqa: BLE001 - never fail the delivery for a courtesy comment
        logger.exception("agent PR summary failed", extra={"entity_id": str(entity.id)})
        return "error"


# --- F2: /plane split ---------------------------------------------------------------------------


def parse_split_command(body: str) -> Optional[List[str]]:
    """Work item keys named after `/plane split` (possibly none), or None when the comment has no command."""
    match = _SPLIT_RE.search(_COMMENT_RE.sub("", body or ""))
    if match is None:
        return None
    return [key.upper() for key in _KEY_RE.findall(match.group("args"))]


def _can_edit(user, issue) -> bool:
    return (
        user is not None
        and ProjectMember.objects.filter(
            project_id=issue.project_id, member=user, is_active=True, role__gte=MEMBER
        ).exists()
    )


def _parent_for(entity: ExternalEntity, keys: List[str]) -> Tuple[Optional[Issue], str]:
    if keys:
        issues = resolve_work_items(entity.workspace_id, keys[:1])
        issue = issues.get(keys[0])
        if issue is None:
            return None, f"There is no work item {keys[0]}."
        return issue, ""
    closing = [
        link.issue
        for link in WorkItemExternalLink.objects.filter(entity=entity, is_skipped=False, link_type=LinkType.CLOSES)
        .select_related("issue__project")
        .order_by("created_at")
        if link.issue.deleted_at is None
    ]
    if len(closing) == 1:
        return closing[0], ""
    if not closing:
        return None, "This pull request doesn't close a work item. Name one: `/plane split KEY-123`."
    keys = ", ".join(work_item_key(issue) for issue in closing)
    return None, f"This pull request closes several work items ({keys}). Name one: `/plane split KEY-123`."


def split_into_subitems(entity: ExternalEntity, pr_body: str, parent: Issue, actor) -> Dict[str, Any]:
    """Create one sub-work-item of `parent` per unchecked task in `pr_body`. Already created items are reused."""
    created_map: Dict[str, str] = dict((entity.data or {}).get("split_items") or {})
    tasks = [text for checked, text in task_items(pr_body) if not checked][:MAX_SPLIT_ITEMS]
    created, existing = [], []
    if getattr(actor, "is_bot", False):
        ensure_bot_project_member(parent.project, actor)
    for text in tasks:
        norm = _normalize(text)
        if not norm:
            continue
        known = created_map.get(f"{parent.id}:{norm}")
        issue = Issue.issue_objects.filter(pk=known).first() if known else None
        if issue is not None:
            existing.append(issue)
            continue
        with transaction.atomic():
            issue = Issue(
                name=strip_tags(text)[:255],
                description_html=(
                    f'<p>Split from <a href="{entity.url}">{entity.repository.full_name}#{entity.number}</a>.</p>'
                ),
                project_id=parent.project_id,
                workspace_id=parent.workspace_id,
                parent=parent,
                state=None,
            )
            issue.save(created_by_id=actor.id)
            created_map[f"{parent.id}:{norm}"] = str(issue.id)
        created.append(issue)
    entity.data = {**(entity.data or {}), "split_items": created_map}
    ExternalEntity.objects.filter(pk=entity.pk).update(data=entity.data)
    return {"created": created, "existing": existing}


def _reply(client, entity: ExternalEntity, text: str) -> None:
    try:
        client.post(
            f"/repos/{entity.repository.full_name}/issues/{entity.number}/comments",
            json={"body": f"{SPLIT_MARK}\n{text}"},
        )
    except GitHubError:
        logger.warning("could not reply to /plane split", extra={"entity_id": str(entity.id)})


def _work_item_line(issue: Issue) -> str:
    from plane.integrations.workitems import work_item_url

    return f"- [{work_item_key(issue)}]({work_item_url(issue)}) {issue.name}"


@on(Provider.GITHUB, "issue_comment", "created")
@on(Provider.GITHUB_ENTERPRISE, "issue_comment", "created")
def handle_split_command(ctx: EventContext):
    issue_payload = ctx.payload.get("issue") or {}
    comment = ctx.payload.get("comment") or {}
    body = comment.get("body") or ""
    if not issue_payload.get("pull_request") or SPLIT_MARK in body or ctx.installation is None:
        return "skipped"
    keys = parse_split_command(body)
    if keys is None:
        return "skipped"
    if not get_settings(ctx.installation.workspace_id).get("pr_split_command_enabled", True):
        return "disabled"
    repository = repository_for(ctx)
    entity = (
        ExternalEntity.objects.filter(
            repository=repository, kind=EntityKind.PULL_REQUEST, number=issue_payload.get("number")
        ).first()
        if repository is not None
        else None
    )
    if entity is None:
        return "unknown-pr"
    client = GitHubClient.for_installation(ctx.installation)
    parent, problem = _parent_for(entity, keys)
    if parent is None:
        _reply(client, entity, problem)
        return "no-parent"
    sender = comment.get("user") or {}
    user = find_plane_user(
        ctx.installation.workspace_id,
        provider=ctx.installation.provider,
        host=ctx.installation.host,
        external_user_id=sender.get("id"),
        login=sender.get("login"),
    )
    if not _can_edit(user, parent):
        _reply(
            client,
            entity,
            f"Only members of project {parent.project.identifier} can split work. Connect your GitHub account "
            "in Plane (or ask an admin to map it) and try again.",
        )
        return "forbidden"
    result = split_into_subitems(entity, issue_payload.get("body") or "", parent, actor_for(entity, user))
    created, existing = result["created"], result["existing"]
    if not created and not existing:
        _reply(client, entity, "There are no unchecked task list items (`- [ ] …`) in the PR description to split.")
        return {"created": 0}
    lines = [f"Split into sub-work-items of {work_item_key(parent)}:"]
    lines += [_work_item_line(issue) for issue in created]
    if existing:
        lines.append("Already created earlier:")
        lines += [_work_item_line(issue) for issue in existing]
    _reply(client, entity, "\n".join(lines))
    return {"created": len(created), "existing": len(existing)}
