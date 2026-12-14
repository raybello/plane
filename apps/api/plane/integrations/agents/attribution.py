# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Attribute pull requests, commits and branches to registered agents (AGENT_PLAN D2).

An entity belongs to an agent when, in this order:

1. its GitHub author login is one of the agent's `github_logins` ("via": "login"),
2. its PR description or commit message has a `Plane-Agent: <slug>` trailer ("via": "trailer"),
3. a `Co-authored-by:` trailer names the agent: its name, slug or one of its logins, or a GitHub
   noreply address of one of its logins ("via": "co-author").

The result is stored on the entity as `ExternalEntity.data["agent"] = {id, slug, name, via}` and
recomputed whenever the PR or commit is stored again. Work items linked by an agent's entity are
changed as the agent's bot user, and auto-assign (F2.12) assigns the person who dispatched the agent
instead of the bot (see `assign_on_link`).
"""

import re
from typing import Any, Dict, Iterable, List, Optional

from django.db import IntegrityError, transaction
from django.db.models import Q

from plane.integrations.agents.identity import is_agent_user, normalize_login
from plane.integrations.linking.trailers import parse_trailers
from plane.integrations.models import ExternalEntity, IntegrationAgent

VIA_LOGIN = "login"
VIA_TRAILER = "trailer"
VIA_CO_AUTHOR = "co-author"

_CO_AUTHOR_RE = re.compile(r"^(?P<name>[^<]*?)\s*(?:<(?P<email>[^>]*)>)?\s*$")
_NOREPLY_RE = re.compile(r"^(?:\d+\+)?(?P<login>[^@]+)@users\.noreply\.", re.IGNORECASE)


def _base_login(login: str) -> str:
    login = normalize_login(login)
    return login[: -len("[bot]")] if login.endswith("[bot]") else login


def active_agents(workspace_id) -> List[IntegrationAgent]:
    if workspace_id is None:
        return []
    return list(IntegrationAgent.objects.filter(workspace_id=workspace_id, is_active=True).select_related("bot_user"))


def _agent_logins(agent: IntegrationAgent) -> set:
    return {_base_login(login) for login in agent.github_logins or [] if _base_login(login)}


def _by_login(agents: Iterable[IntegrationAgent], login: str) -> Optional[IntegrationAgent]:
    base = _base_login(login)
    if not base:
        return None
    return next((agent for agent in agents if base in _agent_logins(agent)), None)


def _by_name(agents: Iterable[IntegrationAgent], value: str) -> Optional[IntegrationAgent]:
    """An agent named by slug, name or login (case-insensitive)."""
    value = str(value or "").strip()
    if not value:
        return None
    lowered = value.lower()
    for agent in agents:
        if lowered in (agent.slug.lower(), agent.name.strip().lower()):
            return agent
    return _by_login(agents, value)


def _by_co_author(agents: Iterable[IntegrationAgent], value: str) -> Optional[IntegrationAgent]:
    match = _CO_AUTHOR_RE.match(str(value or "").strip())
    if not match:
        return None
    email = (match.group("email") or "").strip()
    noreply = _NOREPLY_RE.match(email)
    if noreply:
        agent = _by_login(agents, noreply.group("login"))
        if agent is not None:
            return agent
    return _by_name(agents, match.group("name"))


def detect_agent(
    workspace_id,
    *,
    login: str = "",
    texts: Iterable[str] = (),
    agents: Optional[List[IntegrationAgent]] = None,
) -> Optional[Dict[str, Any]]:
    """The attribution `{agent, via}` for an author login and PR/commit texts, or None."""
    agents = active_agents(workspace_id) if agents is None else agents
    if not agents:
        return None
    agent = _by_login(agents, login)
    if agent is not None:
        return {"agent": agent, "via": VIA_LOGIN}
    trailers: Dict[str, List[str]] = {}
    for text in texts:
        for key, values in parse_trailers(text or "").items():
            trailers.setdefault(key, []).extend(values)
    for value in trailers.get("plane-agent", []):
        agent = _by_name(agents, value)
        if agent is not None:
            return {"agent": agent, "via": VIA_TRAILER}
    for value in trailers.get("co-authored-by", []):
        agent = _by_co_author(agents, value)
        if agent is not None:
            return {"agent": agent, "via": VIA_CO_AUTHOR}
    return None


def attribution_data(found: Optional[Dict[str, Any]]) -> Optional[Dict[str, str]]:
    if not found:
        return None
    agent = found["agent"]
    return {"id": str(agent.id), "slug": agent.slug, "name": agent.name, "via": found["via"]}


def with_attribution(data: Dict[str, Any], workspace_id, *, login: str = "", texts: Iterable[str] = ()) -> Dict:
    """`data` with its "agent" key set to the current attribution (or removed when there is none)."""
    attribution = attribution_data(detect_agent(workspace_id, login=login, texts=texts))
    data = {key: value for key, value in (data or {}).items() if key != "agent"}
    if attribution:
        data["agent"] = attribution
    return data


def attribute_entity(entity: ExternalEntity, *, login: str = "", texts: Iterable[str] = ()) -> Optional[Dict]:
    """Recompute and save an entity's attribution. Returns the stored attribution."""
    data = with_attribution(entity.data, entity.workspace_id, login=login, texts=texts)
    if data != (entity.data or {}):
        entity.data = data
        ExternalEntity.objects.filter(pk=entity.pk).update(data=data)
    return data.get("agent")


def attributed_agent(entity: Optional[ExternalEntity]) -> Optional[IntegrationAgent]:
    """The active agent an entity is attributed to, or None (also for deactivated agents)."""
    attribution = (getattr(entity, "data", None) or {}).get("agent") if entity is not None else None
    if not isinstance(attribution, dict) or not attribution.get("id"):
        return None
    cached = getattr(entity, "_attributed_agent", None)
    if cached is not None and str(cached.id) == attribution["id"]:
        return cached
    agent = (
        IntegrationAgent.objects.filter(workspace_id=entity.workspace_id, pk=attribution["id"], is_active=True)
        .select_related("bot_user")
        .first()
    )
    if agent is not None:
        entity._attributed_agent = agent
    return agent


def actor_for(entity: Optional[ExternalEntity], default):
    """Who changes made because of `entity` are recorded as: its agent's bot user, else `default`."""
    agent = attributed_agent(entity)
    return agent.bot_user if agent is not None else default


# --- auto-assign (F2.12) for agent work -----------------------------------------------


def _assignable(issue, user) -> bool:
    from plane.db.models import ProjectMember

    return bool(
        user is not None
        and user.is_active
        and ProjectMember.objects.filter(
            project_id=issue.project_id, member=user, is_active=True, role__gte=15
        ).exists()
    )


def _person(user) -> bool:
    return user is not None and not getattr(user, "is_bot", False)


def dispatcher_for(issue, agent: IntegrationAgent):
    """The person who handed `issue` to `agent`: who assigned it to the agent's bot user, or who added the
    agent-ready label (track D's assignment record says which), newest first. None if unknown."""
    from plane.db.models import IssueActivity, IssueAssignee, IssueLabel
    from plane.integrations.models import IntegrationAgentAssignment
    from plane.integrations.preferences import get_settings

    rows = IntegrationAgentAssignment.objects.filter(
        Q(agent=agent) | Q(agent__isnull=True), issue_id=issue.id, released_at__isnull=True
    ).order_by("-created_at")
    reasons = []
    for row in rows:
        reason = "assignee" if row.agent_id else "label"
        if reason not in reasons:
            reasons.append(reason)
    # The queue check runs a few seconds after the change; an assignment it hasn't recorded yet still counts.
    if "assignee" not in reasons and IssueAssignee.objects.filter(issue_id=issue.id, assignee=agent.bot_user).exists():
        reasons.insert(0, "assignee")

    activities = IssueActivity.objects.filter(issue_id=issue.id, actor__isnull=False, actor__is_bot=False)
    for reason in reasons:
        if reason == "assignee":
            activity = (
                activities.filter(field="assignees", new_identifier=agent.bot_user_id)
                .select_related("actor")
                .order_by("-created_at")
                .first()
            )
            if activity is not None:
                return activity.actor
            # Assigned while creating the work item: the creator did it.
            row = IssueAssignee.objects.filter(issue_id=issue.id, assignee=agent.bot_user).first()
            creator = getattr(row, "created_by", None) if row else None
            if _person(creator):
                return creator
        else:
            label_name = str(get_settings(issue.workspace_id).get("agent_ready_label") or "").strip()
            if not label_name:
                continue
            label_ids = list(
                IssueLabel.objects.filter(issue_id=issue.id, label__name__iexact=label_name).values_list(
                    "label_id", flat=True
                )
            )
            activity = (
                activities.filter(field="labels", new_identifier__in=label_ids)
                .select_related("actor")
                .order_by("-created_at")
                .first()
            )
            if activity is not None:
                return activity.actor
            row = IssueLabel.objects.filter(issue_id=issue.id, label_id__in=label_ids).first()
            creator = getattr(row, "created_by", None) if row else None
            if _person(creator):
                return creator
    return None


def _record_agent_assignment(issue, agent: IntegrationAgent) -> None:
    """Record the bot assignment in the agent queue without announcing it: the agent is already on the work,
    so work_item.assigned_to_agent must not dispatch it again."""
    from plane.integrations.constants import AgentAssignmentReason
    from plane.integrations.models import IntegrationAgentAssignment

    try:
        with transaction.atomic():
            IntegrationAgentAssignment.objects.get_or_create(
                issue=issue,
                agent=agent,
                released_at=None,
                defaults={
                    "workspace_id": issue.workspace_id,
                    "project_id": issue.project_id,
                    "reason": AgentAssignmentReason.ASSIGNEE,
                },
            )
    except IntegrityError:
        pass


def assign_for_agent(issue, agent: IntegrationAgent, *, assign_person: bool = True, assign_agent: bool = True):
    """Auto-assign for a work item linked by an agent's PR or commit.

    - Never the bot, nor the GitHub account mapped to the agent's login.
    - When no person is assigned: the person who dispatched the agent, else the agent's owner.
    - When no agent is assigned and `assign_agent` is on: the agent's bot user too (recorded in the agent
      queue without firing work_item.assigned_to_agent).

    Returns {"person": user or None, "agent": bool}."""
    from plane.db.models import IssueAssignee
    from plane.integrations.workitems import add_assignees

    current = list(IssueAssignee.objects.filter(issue=issue).select_related("assignee"))
    users = [row.assignee for row in current]
    added = []
    person = None
    if assign_person and not any(_person(user) for user in users):
        for candidate in (dispatcher_for(issue, agent), agent.owner):
            if _person(candidate) and _assignable(issue, candidate):
                person = candidate
                break
        if person is not None:
            added.append(person)
    agent_added = False
    if assign_agent and not any(is_agent_user(user) for user in users) and _assignable(issue, agent.bot_user):
        added.append(agent.bot_user)
        agent_added = True
    if added:
        add_assignees(issue, added, agent.bot_user, current=users)
        if agent_added:
            _record_agent_assignment(issue, agent)
    return {"person": person, "agent": agent_added}


def assign_on_link(issue, entity: ExternalEntity, author, actor, *, enabled: bool = True) -> None:
    """F2.12 auto-assign when `entity` links `issue`.

    People's PRs behave as before: assign the author when nobody is assigned. An agent's PR assigns
    the person who dispatched the agent instead (see `assign_for_agent`)."""
    from plane.integrations.preferences import get_settings
    from plane.integrations.workitems import assign_if_unassigned

    agent = attributed_agent(entity)
    if agent is None and is_agent_user(author):
        from plane.integrations.agents.identity import get_agent_for_user

        agent = get_agent_for_user(author)
        if agent is None:
            return  # a deactivated agent's bot is never assigned
    if agent is None:
        if enabled and author is not None:
            assign_if_unassigned(issue, author, actor)
        return
    assign_for_agent(
        issue,
        agent,
        assign_person=enabled,
        assign_agent=bool(get_settings(issue.workspace_id).get("agent_assign_on_pr", True)),
    )


def describe(entity: Optional[ExternalEntity]) -> Optional[Dict[str, str]]:
    """The stored attribution for API responses ({id, slug, name, via}), or None."""
    attribution = (getattr(entity, "data", None) or {}).get("agent") if entity is not None else None
    return dict(attribution) if isinstance(attribution, dict) else None


def planned_assignment(issue, agent: IntegrationAgent, settings: Dict[str, Any]) -> Dict[str, Any]:
    """What `assign_for_agent` would do for `issue` right now (read-only, for preview_links)."""
    from plane.db.models import IssueAssignee

    users = [row.assignee for row in IssueAssignee.objects.filter(issue=issue).select_related("assignee")]
    person = None
    if settings.get("auto_assign_author", True) and not any(_person(user) for user in users):
        for candidate in (dispatcher_for(issue, agent), agent.owner):
            if _person(candidate) and _assignable(issue, candidate):
                person = candidate
                break
    agent_added = bool(
        settings.get("agent_assign_on_pr", True)
        and not any(is_agent_user(user) for user in users)
        and _assignable(issue, agent.bot_user)
    )
    return {"person": person.display_name if person else None, "agent": agent_added}
