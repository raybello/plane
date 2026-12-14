# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Smart linking for GitHub pull requests:

- F2.7: Create a work item when a PR title or description mentions `PROJ-NEW` (idempotent).
- F2.8: Optionally populate title, description, labels, cycle and module via the instance LLM,
        falling back cleanly to the PR title/body if the LLM is unconfigured or fails.
- F2.9: On PR merge, auto-link high-confidence matching work items, store medium-confidence
        suggestions for user review, or optionally create a closing work item.
"""

import html
import json
import logging
import os
import re
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Dict, List, Optional, Set, Tuple

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from openai import OpenAI

from plane.app.views.external.base import SUPPORTED_PROVIDERS
from plane.db.models import (
    Cycle,
    CycleIssue,
    Issue,
    IssueAssignee,
    IssueLabel,
    Label,
    Module,
    ModuleIssue,
    Project,
    State,
)
from plane.integrations.agents.attribution import actor_for, assign_on_link
from plane.integrations.bot import ensure_bot_project_member
from plane.integrations.constants import LinkSource, LinkType, Provider
from plane.integrations.events.registry import EventContext, on
from plane.integrations.github.issue_sync import project_default_state
from plane.integrations.github.markup import EMPTY_HTML, clean_github_html
from plane.integrations.linking.parser import STRENGTH
from plane.integrations.linking.service import _activity
from plane.integrations.models import ExternalEntity, IntegrationRepoProjectMapping, WorkItemExternalLink
from plane.integrations.preferences import get_settings
from plane.integrations.users import find_plane_user
from plane.integrations.workitems import first_state, work_item_key
from plane.license.utils.instance_value import get_configuration_value
from plane.utils.content_validator import validate_html_content

logger = logging.getLogger("plane.integrations")

LLM_TIMEOUT_SECONDS = 15.0
HIGH_CONFIDENCE_THRESHOLD = 0.72
MEDIUM_CONFIDENCE_THRESHOLD = 0.35
MAX_SUGGESTIONS = 3
MAX_CANDIDATES = 200

_STOP_WORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "chore",
        "do",
        "docs",
        "feat",
        "feature",
        "fix",
        "for",
        "from",
        "in",
        "into",
        "is",
        "it",
        "new",
        "of",
        "on",
        "or",
        "pr",
        "refactor",
        "task",
        "that",
        "the",
        "this",
        "to",
        "update",
        "wip",
        "with",
    }
)

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


# --- LLM config and structured generation (F2.8) --------------------------------


def get_ai_llm_config() -> Optional[Tuple[str, str, str, Optional[str]]]:
    """Read Plane's LLM provider config quietly (returns None when unconfigured)."""
    api_key, provider_key, model, base_url = get_configuration_value(
        [
            {"key": "LLM_API_KEY", "default": os.environ.get("LLM_API_KEY")},
            {"key": "LLM_PROVIDER", "default": os.environ.get("LLM_PROVIDER", "openai")},
            {"key": "LLM_MODEL", "default": os.environ.get("LLM_MODEL")},
            {"key": "LLM_BASE_URL", "default": os.environ.get("LLM_BASE_URL")},
        ]
    )
    if not api_key:
        return None
    provider_name = (provider_key or "openai").lower()
    provider_cls = SUPPORTED_PROVIDERS.get(provider_name)
    if not provider_cls and not base_url:
        return None
    if not model:
        model = provider_cls.default_model if provider_cls else "gpt-4o-mini"
    return api_key, model, provider_name, (base_url or None)


def _extract_json_object(raw: str) -> Optional[Dict[str, Any]]:
    text = _FENCE_RE.sub("", (raw or "").strip()).strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            return None
        try:
            parsed = json.loads(text[start : end + 1])
        except ValueError:
            return None
    return parsed if isinstance(parsed, dict) else None


def _project_ai_context(project: Project) -> Dict[str, Any]:
    now = timezone.now()
    labels = [
        {"id": str(row["id"]), "name": row["name"]}
        for row in Label.objects.filter(project=project).order_by("name").values("id", "name")[:50]
    ]
    cycles = [
        {
            "id": str(row["id"]),
            "name": row["name"],
            "start_date": row["start_date"].isoformat() if row["start_date"] else None,
            "end_date": row["end_date"].isoformat() if row["end_date"] else None,
        }
        for row in Cycle.objects.filter(project=project, archived_at__isnull=True)
        .filter(Q(end_date__isnull=True) | Q(end_date__gte=now))
        .order_by("start_date", "created_at")
        .values("id", "name", "start_date", "end_date")[:20]
    ]
    modules = [
        {"id": str(row["id"]), "name": row["name"], "status": row["status"]}
        for row in Module.objects.filter(project=project, archived_at__isnull=True)
        .exclude(status__in=["completed", "cancelled"])
        .order_by("name")
        .values("id", "name", "status")[:20]
    ]
    return {"labels": labels, "cycles": cycles, "modules": modules}


def _sanitize_html(raw_html: str) -> Optional[str]:
    if not raw_html or not isinstance(raw_html, str) or not raw_html.strip():
        return None
    cleaned = clean_github_html(raw_html)
    return cleaned if cleaned and cleaned != EMPTY_HTML else None


def generate_ai_issue_fields(pr: Dict[str, Any], entity: ExternalEntity, project: Project) -> Optional[Dict[str, Any]]:
    """Ask the configured LLM for structured work item fields. Returns None on any failure."""
    config = get_ai_llm_config()
    if config is None:
        return None
    api_key, model, provider, base_url = config
    context = _project_ai_context(project)
    valid_labels = {item["id"] for item in context["labels"]}
    valid_cycles = {item["id"] for item in context["cycles"]}
    valid_modules = {item["id"] for item in context["modules"]}

    pr_summary = {
        "number": pr.get("number") or entity.number,
        "title": (pr.get("title") or entity.title or "")[:500],
        "body": (pr.get("body") or "")[:4000],
        "url": pr.get("html_url") or entity.url,
        "head_branch": (pr.get("head") or {}).get("ref") or entity.data.get("head_ref", ""),
        "base_branch": (pr.get("base") or {}).get("ref") or entity.data.get("base_ref", ""),
        "additions": pr.get("additions", entity.data.get("additions")),
        "deletions": pr.get("deletions", entity.data.get("deletions")),
        "changed_files": pr.get("changed_files", entity.data.get("changed_files")),
        "commits": pr.get("commits", entity.data.get("commits")),
        "pr_labels": [
            label.get("name") for label in (pr.get("labels") or []) if isinstance(label, dict) and label.get("name")
        ],
    }

    system_prompt = (
        "You turn a GitHub pull request into a concise Plane work item. "
        "Respond with a single JSON object with keys: "
        '"title" (string, max 200 chars), '
        '"description_html" (clean semantic HTML using <p>, <ul>, <li>, <code>), '
        '"label_ids" (array of matching label IDs from the project context), '
        '"cycle_id" (matching cycle ID or null), '
        '"module_id" (matching module ID or null). '
        "Only use IDs that appear verbatim in the provided project context."
    )
    user_prompt = json.dumps({"pull_request": pr_summary, "project": context}, ensure_ascii=False)

    try:
        call_model = (
            f"gemini/{model}" if provider == "gemini" and not base_url and not model.startswith("gemini/") else model
        )
        client = OpenAI(api_key=api_key, base_url=base_url, timeout=LLM_TIMEOUT_SECONDS)
        kwargs: Dict[str, Any] = {
            "model": call_model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if provider == "openai":
            kwargs["response_format"] = {"type": "json_object"}
        completion = client.chat.completions.create(**kwargs)
        content = completion.choices[0].message.content or ""
    except Exception:
        logger.warning("AI issue-from-PR generation failed; falling back to non-AI path", exc_info=True)
        return None

    parsed = _extract_json_object(content)
    if parsed is None:
        logger.warning("AI issue-from-PR returned invalid JSON; falling back to non-AI path")
        return None

    raw_title = parsed.get("title")
    title = str(raw_title).strip()[:255] if isinstance(raw_title, str) and raw_title.strip() else None
    description_html = _sanitize_html(parsed.get("description_html") or "")
    raw_labels = parsed.get("label_ids") if isinstance(parsed.get("label_ids"), list) else []
    label_ids = [str(lid) for lid in raw_labels if isinstance(lid, str) and lid in valid_labels]
    raw_cycle = parsed.get("cycle_id")
    cycle_id = raw_cycle if isinstance(raw_cycle, str) and raw_cycle in valid_cycles else None
    raw_module = parsed.get("module_id")
    module_id = raw_module if isinstance(raw_module, str) and raw_module in valid_modules else None

    return {
        "title": title,
        "description_html": description_html,
        "label_ids": label_ids,
        "cycle_id": cycle_id,
        "module_id": module_id,
    }


# --- Work item creation from PR (F2.7 + F2.8) -----------------------------------


def _clean_pr_title(title: str, project_identifier: str) -> str:
    pattern = re.compile(rf"\[?\b{re.escape(project_identifier)}-NEW\b\]?", re.IGNORECASE)
    cleaned = pattern.sub("", title or "")
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" :-[]")
    return cleaned[:255]


def _fallback_description_html(pr: Dict[str, Any], entity: ExternalEntity) -> str:
    body = (pr.get("body") or "").strip()
    parts: List[str] = []
    if body:
        for block in re.split(r"\n{2,}", body):
            text = block.strip()
            if not text:
                continue
            escaped = html.escape(text).replace("\n", "<br/>")
            parts.append(f"<p>{escaped}</p>")
    url = pr.get("html_url") or entity.url
    number = pr.get("number") or entity.number
    if url and number:
        safe_url = html.escape(url, quote=True)
        parts.append(f'<p>Created from pull request <a href="{safe_url}">#{number}</a>.</p>')
    raw_html = "".join(parts) or EMPTY_HTML
    is_valid, _err, sanitized = validate_html_content(raw_html)
    if not is_valid:
        return EMPTY_HTML
    return sanitized if sanitized is not None else raw_html


def _append_pr_reference(description_html: str, pr: Dict[str, Any], entity: ExternalEntity) -> str:
    url = pr.get("html_url") or entity.url
    number = pr.get("number") or entity.number
    if not url or not number or url in description_html:
        return description_html
    safe_url = html.escape(url, quote=True)
    combined = f'{description_html}<p>Created from pull request <a href="{safe_url}">#{number}</a>.</p>'
    is_valid, _err, sanitized = validate_html_content(combined)
    return (sanitized if sanitized is not None else combined) if is_valid else description_html


def _starting_state(project: Project) -> Optional[State]:
    return (
        first_state(project.id, "started")
        or project_default_state(project)
        or State.objects.filter(project=project).order_by("sequence").first()
    )


def create_work_item_from_pr(
    entity: ExternalEntity,
    pr: Dict[str, Any],
    project: Project,
    link_type: str,
    installation,
    *,
    author=None,
    use_ai: bool = True,
) -> Tuple[Optional[Issue], Optional[WorkItemExternalLink]]:
    """Create a work item from a PR once per (entity, project_id) and link it."""
    created_map = dict(entity.data.get("created_from_new") or {})
    project_key = str(project.id)
    if project_key in created_map:
        existing = Issue.issue_objects.filter(pk=created_map[project_key]).first()
        if existing is not None:
            return existing, None

    normalized_link_type = LinkType.CLOSES if link_type == LinkType.CLOSES else LinkType.CONTRIBUTES
    bot_user = installation.bot_user
    ensure_bot_project_member(project, bot_user)

    ai_fields = generate_ai_issue_fields(pr, entity, project) if use_ai else None
    title = (
        (ai_fields or {}).get("title")
        or _clean_pr_title(pr.get("title") or entity.title or "", project.identifier)
        or f"Pull request #{entity.number}"
    )
    if ai_fields and ai_fields.get("description_html"):
        description_html = _append_pr_reference(ai_fields["description_html"], pr, entity)
    else:
        description_html = _fallback_description_html(pr, entity)

    state = _starting_state(project)
    with transaction.atomic():
        issue = Issue(
            name=title[:255],
            description_html=description_html,
            project=project,
            workspace_id=project.workspace_id,
            state=state,
        )
        issue.save(created_by_id=bot_user.id)

        if ai_fields:
            for label_id in ai_fields.get("label_ids") or []:
                IssueLabel.objects.get_or_create(
                    issue=issue, label_id=label_id, defaults={"project": project, "workspace_id": project.workspace_id}
                )
            if ai_fields.get("cycle_id"):
                CycleIssue.objects.get_or_create(
                    issue=issue,
                    cycle_id=ai_fields["cycle_id"],
                    defaults={"project": project, "workspace_id": project.workspace_id},
                )
            if ai_fields.get("module_id"):
                ModuleIssue.objects.get_or_create(
                    issue=issue,
                    module_id=ai_fields["module_id"],
                    defaults={"project": project, "workspace_id": project.workspace_id},
                )

        link = WorkItemExternalLink.objects.create(
            issue=issue,
            entity=entity,
            link_type=normalized_link_type,
            source=LinkSource.AUTO,
            metadata={"created_from_new": True, "ai_generated": bool(ai_fields)},
        )
        created_map[project_key] = str(issue.id)
        entity.data = {**entity.data, "created_from_new": created_map}
        ExternalEntity.objects.filter(pk=entity.pk).update(data=entity.data)

    actor = actor_for(entity, bot_user)
    _activity(issue, "linked", entity, actor, normalized_link_type)
    assign_on_link(issue, entity, author, actor)
    return issue, link


def process_new_item_requests(
    ctx: EventContext, entity: ExternalEntity, pr: Dict[str, Any], author=None
) -> List[WorkItemExternalLink]:
    """Fulfil `PROJ-NEW` tokens recorded on the PR entity."""
    settings = get_settings(entity.workspace_id)
    if not settings["create_from_new_enabled"]:
        return []
    requests = entity.data.get("new_item_requests") or []
    if not requests:
        return []

    # Collapse duplicate project entries, keeping the strongest link type (closes > contributes).
    desired: Dict[str, str] = {}
    for pair in requests:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            continue
        ident = str(pair[0]).upper()
        ltype = LinkType.CLOSES if pair[1] == LinkType.CLOSES else LinkType.CONTRIBUTES
        prev = desired.get(ident)
        if prev is None or STRENGTH.get(ltype, 0) > STRENGTH.get(prev, 0):
            desired[ident] = ltype

    if not desired:
        return []

    projects = {
        project.identifier.upper(): project
        for project in Project.objects.filter(workspace_id=entity.workspace_id, identifier__in=list(desired.keys()))
    }
    created_links: List[WorkItemExternalLink] = []
    use_ai = bool(settings["ai_issue_from_pr_enabled"])
    for ident, ltype in desired.items():
        project = projects.get(ident)
        if project is None:
            continue
        _issue, link = create_work_item_from_pr(
            entity, pr, project, ltype, ctx.installation, author=author, use_ai=use_ai
        )
        if link is not None:
            created_links.append(link)
    return created_links


# --- Auto-link on merge (F2.9) --------------------------------------------------


def _tokenize(text: str) -> Set[str]:
    return {tok for tok in _TOKEN_RE.findall((text or "").lower()) if len(tok) >= 2 and tok not in _STOP_WORDS}


def _trigrams(text: str) -> Set[str]:
    norm = re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]+", " ", (text or "").lower())).strip()
    if len(norm) < 3:
        return {norm} if norm else set()
    return {norm[i : i + 3] for i in range(len(norm) - 2)}


def _jaccard(a: Set[str], b: Set[str]) -> float:
    if not a or not b:
        return 0.0
    union = len(a | b)
    return len(a & b) / union if union else 0.0


def _dice(a: Set[str], b: Set[str]) -> float:
    if not a or not b:
        return 0.0
    return (2.0 * len(a & b)) / (len(a) + len(b))


@dataclass
class ScoredCandidate:
    issue: Issue
    score: float
    reason: str


def score_candidate(
    pr_title: str,
    pr_branch: str,
    pr_body: str,
    issue: Issue,
    *,
    mapped_project_ids: Set[Any],
    author_assigned_ids: Set[Any],
    now,
) -> ScoredCandidate:
    pr_title_tokens = _tokenize(pr_title)
    pr_header_tokens = pr_title_tokens | _tokenize(pr_branch)
    pr_full_tokens = pr_header_tokens | _tokenize(pr_body)

    issue_title_tokens = _tokenize(issue.name)
    issue_full_tokens = issue_title_tokens | _tokenize(issue.description_stripped or "")

    # Blend Jaccard and Dice so minor prefixes/suffixes don't overly penalise close title matches.
    title_overlap = 0.5 * _jaccard(pr_title_tokens, issue_title_tokens) + 0.5 * _dice(
        pr_title_tokens, issue_title_tokens
    )
    header_overlap = _dice(pr_header_tokens, issue_title_tokens)
    trigram_sim = _jaccard(_trigrams(pr_title), _trigrams(issue.name))
    full_overlap = _dice(pr_full_tokens, issue_full_tokens)

    base_score = 0.50 * max(title_overlap, header_overlap * 0.95) + 0.30 * trigram_sim + 0.20 * full_overlap

    reasons: List[str] = []
    if title_overlap >= 0.4 or trigram_sim >= 0.4:
        reasons.append("Title match")
    elif full_overlap >= 0.25:
        reasons.append("Description similarity")
    elif header_overlap >= 0.3:
        reasons.append("Branch name match")

    score = base_score
    if base_score > 0.15:
        if issue.project_id in mapped_project_ids:
            score += 0.08
            reasons.append("mapped repo project")
        if issue.id in author_assigned_ids:
            score += 0.10
            reasons.append("assigned to PR author")
            if issue.updated_at and issue.updated_at >= now - timedelta(days=14):
                score += 0.04

    score = min(1.0, score)
    reason = " · ".join(reasons) if reasons else "Text similarity"
    return ScoredCandidate(issue=issue, score=score, reason=reason)


def _candidate_issues(
    workspace_id,
    mapped_project_ids: Set[Any],
    author_assigned_ids: Set[Any],
    exclude_issue_ids: Set[Any],
) -> List[Issue]:
    base_qs = (
        Issue.issue_objects.filter(
            workspace_id=workspace_id,
            state__group__in=["backlog", "unstarted", "started"],
        )
        .exclude(pk__in=exclude_issue_ids)
        .select_related("project", "workspace", "state")
    )

    seen: Set[Any] = set()
    candidates: List[Issue] = []

    def _collect(qs, limit: int) -> None:
        for issue in qs.order_by("-updated_at")[:limit]:
            if issue.id not in seen:
                seen.add(issue.id)
                candidates.append(issue)

    if author_assigned_ids:
        _collect(base_qs.filter(pk__in=author_assigned_ids), 50)
    if mapped_project_ids:
        _collect(base_qs.filter(project_id__in=mapped_project_ids), 100)
    remaining = MAX_CANDIDATES - len(candidates)
    if remaining > 0:
        _collect(base_qs, remaining)
    return candidates


def _target_project_for_auto_create(entity: ExternalEntity, settings: Dict[str, Any]) -> Optional[Project]:
    configured_id = (settings.get("auto_create_on_merge_project_id") or "").strip()
    if configured_id:
        project = Project.objects.filter(workspace_id=entity.workspace_id, pk=configured_id).first()
        if project is not None:
            return project
    if entity.repository_id:
        mapping = (
            IntegrationRepoProjectMapping.objects.filter(repository_id=entity.repository_id)
            .select_related("project")
            .order_by("created_at")
            .first()
        )
        if mapping is not None:
            return mapping.project
    return None


def auto_link_on_merge(ctx: EventContext, entity: ExternalEntity, pr: Dict[str, Any], author=None) -> Dict[str, Any]:
    """Run F2.9 when a PR is merged without any existing closes/contributes links."""
    has_link = WorkItemExternalLink.objects.filter(
        entity=entity,
        is_skipped=False,
        link_type__in=[LinkType.CLOSES, LinkType.CONTRIBUTES],
    ).exists()
    if has_link:
        return {"skipped": "already-linked"}

    settings = get_settings(entity.workspace_id)
    auto_link_enabled = bool(settings["auto_link_on_merge_enabled"])
    auto_create_enabled = bool(settings["auto_create_on_merge_enabled"])
    if not auto_link_enabled and not auto_create_enabled:
        return {"skipped": "disabled"}

    mapped_project_ids: Set[Any] = set()
    if entity.repository_id:
        mapped_project_ids = set(
            IntegrationRepoProjectMapping.objects.filter(repository_id=entity.repository_id).values_list(
                "project_id", flat=True
            )
        )

    author_assigned_ids: Set[Any] = set()
    if author is not None:
        author_assigned_ids = set(
            IssueAssignee.objects.filter(workspace_id=entity.workspace_id, assignee=author).values_list(
                "issue_id", flat=True
            )
        )

    existing_links = set(WorkItemExternalLink.objects.filter(entity=entity).values_list("issue_id", flat=True))
    existing_suggestions = {
        item["issue_id"]: item
        for item in (entity.data.get("auto_link_suggestions") or [])
        if isinstance(item, dict) and item.get("issue_id")
    }
    dismissed_ids = {issue_id for issue_id, item in existing_suggestions.items() if item.get("status") == "dismissed"}

    scored: List[ScoredCandidate] = []
    if auto_link_enabled:
        now = timezone.now()
        pr_title = pr.get("title") or entity.title or ""
        pr_branch = (pr.get("head") or {}).get("ref") or entity.data.get("head_ref", "")
        pr_body = pr.get("body") or ""
        candidates = _candidate_issues(
            entity.workspace_id,
            mapped_project_ids,
            author_assigned_ids,
            exclude_issue_ids=existing_links,
        )
        for issue in candidates:
            if str(issue.id) in dismissed_ids:
                continue
            scored.append(
                score_candidate(
                    pr_title,
                    pr_branch,
                    pr_body,
                    issue,
                    mapped_project_ids=mapped_project_ids,
                    author_assigned_ids=author_assigned_ids,
                    now=now,
                )
            )
        scored.sort(key=lambda item: item.score, reverse=True)

    bot_user = ctx.installation.bot_user

    # High confidence: auto-link as contributes.
    if scored and scored[0].score >= HIGH_CONFIDENCE_THRESHOLD:
        top = scored[0]
        link = WorkItemExternalLink.objects.create(
            issue=top.issue,
            entity=entity,
            link_type=LinkType.CONTRIBUTES,
            source=LinkSource.AUTO,
            metadata={"auto_link_score": round(top.score, 3), "reason": top.reason},
        )
        actor = actor_for(entity, bot_user)
        _activity(top.issue, "linked", entity, actor, LinkType.CONTRIBUTES)
        assign_on_link(top.issue, entity, author, actor, enabled=settings["auto_assign_author"])
        changes = ctx.shared.get("link_changes")
        if changes is not None:
            changes.created.append(link)
        return {"auto_linked": work_item_key(top.issue), "score": round(top.score, 3)}

    # Medium confidence: store pending suggestions (preserving dismissed/accepted history).
    pending_count = 0
    if auto_link_enabled:
        medium = [item for item in scored if item.score >= MEDIUM_CONFIDENCE_THRESHOLD][:MAX_SUGGESTIONS]
        merged_suggestions: Dict[str, Dict[str, Any]] = {
            issue_id: item
            for issue_id, item in existing_suggestions.items()
            if item.get("status") in ("dismissed", "accepted")
        }
        for item in medium:
            issue_id = str(item.issue.id)
            if issue_id in merged_suggestions:
                continue
            merged_suggestions[issue_id] = {
                "issue_id": issue_id,
                "identifier": work_item_key(item.issue),
                "name": item.issue.name,
                "project_id": str(item.issue.project_id),
                "score": round(item.score, 3),
                "reason": item.reason,
                "status": "pending",
            }
            pending_count += 1
        if merged_suggestions:
            entity.data = {**entity.data, "auto_link_suggestions": list(merged_suggestions.values())}
            ExternalEntity.objects.filter(pk=entity.pk).update(data=entity.data)

    # Optional auto-create closing item on merge when no high-confidence match exists.
    created_key = None
    if auto_create_enabled:
        project = _target_project_for_auto_create(entity, settings)
        if project is not None:
            issue, link = create_work_item_from_pr(
                entity,
                pr,
                project,
                LinkType.CLOSES,
                ctx.installation,
                author=author,
                use_ai=bool(settings["ai_issue_from_pr_enabled"]),
            )
            if link is not None:
                created_key = work_item_key(issue)
                changes = ctx.shared.get("link_changes")
                if changes is not None:
                    changes.created.append(link)

    return {"suggestions": pending_count, "auto_created": created_key}


# --- Webhook handler (registered after pull_requests, before pr_automation) -----


def _is_externally_merged(workspace_id, pr: Dict[str, Any]) -> bool:
    label = (get_settings(workspace_id)["externally_merged_label"] or "").lower()
    names = {(item.get("name") or "").lower() for item in pr.get("labels") or [] if isinstance(item, dict)}
    return bool(label) and label in names


@on(Provider.GITHUB, "pull_request")
@on(Provider.GITHUB_ENTERPRISE, "pull_request")
def handle_pull_request_smart_linking(ctx: EventContext):
    entity = ctx.shared.get("pull_request")
    if entity is None or ctx.shared.get("stale") or ctx.installation is None:
        return "skipped"

    pr = ctx.payload.get("pull_request") or {}
    user = pr.get("user") or {}
    author = find_plane_user(
        ctx.installation.workspace_id,
        provider=ctx.installation.provider,
        host=ctx.installation.host,
        external_user_id=user.get("id"),
        login=user.get("login"),
    )

    new_links = process_new_item_requests(ctx, entity, pr, author=author)
    changes = ctx.shared.get("link_changes")
    if new_links and changes is not None:
        changes.created.extend(new_links)

    merge_result = None
    if ctx.action == "closed" and (bool(pr.get("merged")) or _is_externally_merged(entity.workspace_id, pr)):
        merge_result = auto_link_on_merge(ctx, entity, pr, author=author)

    return {"created_from_new": len(new_links), "merge": merge_result}
