# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Agent members (D1): an IntegrationAgent plus the workspace bot user it acts as.

The bot user is created the same way as the GitHub bot (bot.py): a bot account with an unusable
password that only ever acts through scoped API tokens. It is a plain workspace member (never an
admin) and joins the projects it works in as a member, so work items can be assigned to it.
"""

import uuid
from typing import Iterable, List
from urllib.parse import urlparse

from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.db import transaction
from django.utils.text import slugify

from plane.db.models import APIToken, Project, ProjectMember, User, WorkspaceMember
from plane.integrations.agents.identity import normalize_login
from plane.integrations.bot import MEMBER_ROLE, ensure_bot_project_member
from plane.integrations.constants import BOT_TYPE_AGENT
from plane.integrations.models import IntegrationAgent

RESERVED_SLUGS = {"me", "queue", "tokens"}
MAX_LOGINS = 20


class AgentError(ValueError):
    """A request to create or change an agent that can't be applied; the message says what to fix."""


def _bot_email(agent_id) -> str:
    host = urlparse(settings.WEB_URL or "").hostname or "plane.local"
    return f"agent_{agent_id}@{host}"


def clean_logins(workspace, logins, *, exclude_agent=None) -> List[str]:
    if logins is None:
        return []
    if isinstance(logins, str):
        logins = [part for part in logins.replace(",", " ").split()]
    if not isinstance(logins, (list, tuple)):
        raise AgentError("github_logins must be a list of GitHub logins.")
    cleaned = []
    for login in logins:
        value = normalize_login(login)
        if value and value not in cleaned:
            cleaned.append(value)
    if len(cleaned) > MAX_LOGINS:
        raise AgentError(f"An agent can have at most {MAX_LOGINS} GitHub logins.")
    others = IntegrationAgent.objects.filter(workspace=workspace, is_active=True)
    if exclude_agent is not None:
        others = others.exclude(pk=exclude_agent.pk)
    for other in others:
        taken = set(cleaned) & set(other.github_logins or [])
        if taken:
            raise AgentError(f"GitHub login '{sorted(taken)[0]}' already belongs to the agent '{other.name}'.")
    return cleaned


def clean_slug(workspace, slug: str, name: str) -> str:
    base = slugify(slug or name)[:48].strip("-")
    if not base:
        raise AgentError("Give the agent a name with at least one letter or digit.")
    if base in RESERVED_SLUGS:
        raise AgentError(f"'{base}' is reserved; choose another slug.")
    if slug:
        if IntegrationAgent.objects.filter(workspace=workspace, slug=base).exists():
            raise AgentError(f"An agent with the slug '{base}' already exists; choose another slug.")
        return base
    candidate, n = base, 2
    while IntegrationAgent.objects.filter(workspace=workspace, slug=candidate).exists():
        candidate, n = f"{base}-{n}", n + 1
    return candidate


def workspace_projects(workspace, project_ids: Iterable) -> List[Project]:
    """Projects of the workspace for the given ids; raises AgentError for unknown ones."""
    ids = []
    for value in project_ids or []:
        try:
            ids.append(uuid.UUID(str(value)))
        except (TypeError, ValueError):
            raise AgentError(f"'{value}' is not a project id.")
    projects = list(Project.objects.filter(workspace=workspace, pk__in=ids))
    if len(projects) != len(set(ids)):
        raise AgentError("Some project_ids aren't projects of this workspace.")
    return projects


def agent_project_ids(agent) -> List[str]:
    return [
        str(pid)
        for pid in ProjectMember.objects.filter(
            member_id=agent.bot_user_id, workspace_id=agent.workspace_id, is_active=True
        ).values_list("project_id", flat=True)
    ]


def set_agent_projects(agent, projects: List[Project]) -> None:
    """Make the bot a member of exactly these projects (memberships elsewhere are deactivated)."""
    wanted = {project.id for project in projects}
    for project in projects:
        ensure_bot_project_member(project, agent.bot_user)
    ProjectMember.objects.filter(member_id=agent.bot_user_id, workspace_id=agent.workspace_id, is_active=True).exclude(
        project_id__in=wanted
    ).update(is_active=False)


def _set_bot_names(bot: User, name: str) -> None:
    bot.display_name = name[:255]
    bot.first_name = name[:255]
    bot.last_name = ""


@transaction.atomic
def create_agent(workspace, *, name: str, slug: str = "", github_logins=None, owner=None, projects=()):
    name = str(name or "").strip()
    if not name:
        raise AgentError("name is required.")
    slug = clean_slug(workspace, str(slug or "").strip(), name)
    logins = clean_logins(workspace, github_logins)

    agent_id = uuid.uuid4()
    bot = User(
        username=f"agent_{agent_id.hex}",
        is_bot=True,
        bot_type=BOT_TYPE_AGENT,
        email=_bot_email(agent_id.hex),
        password=make_password(uuid.uuid4().hex),
        is_password_autoset=True,
    )
    _set_bot_names(bot, name)
    bot.save()
    WorkspaceMember.objects.update_or_create(
        workspace=workspace, member=bot, defaults={"role": MEMBER_ROLE, "company_role": "", "is_active": True}
    )
    agent = IntegrationAgent.objects.create(
        id=agent_id,
        workspace=workspace,
        name=name[:255],
        slug=slug,
        bot_user=bot,
        github_logins=logins,
        owner=owner,
    )
    set_agent_projects(agent, list(projects))
    return agent


@transaction.atomic
def update_agent(agent, *, name=None, github_logins=None, owner=None, projects=None, is_active=None):
    bot = agent.bot_user
    if name is not None:
        name = str(name).strip()
        if not name:
            raise AgentError("name can't be empty.")
        agent.name = name[:255]
        _set_bot_names(bot, name)
    if github_logins is not None:
        agent.github_logins = clean_logins(agent.workspace, github_logins, exclude_agent=agent)
    if owner is not None:
        agent.owner = owner
    reactivate = is_active is not None and bool(is_active) and not agent.is_active
    if reactivate:
        # Logins may have been claimed by another agent while this one was inactive.
        agent.github_logins = clean_logins(agent.workspace, agent.github_logins, exclude_agent=agent)
        agent.is_active = True
        bot.is_active = True
        WorkspaceMember.objects.filter(workspace_id=agent.workspace_id, member=bot).update(is_active=True)
    bot.save()
    agent.save()
    if projects is not None:
        set_agent_projects(agent, projects)
    if is_active is not None and not is_active and agent.is_active:
        deactivate_agent(agent)
    return agent


@transaction.atomic
def deactivate_agent(agent) -> None:
    """Stop the agent acting: its bot user can't authenticate and all its tokens are revoked.

    Work items stay assigned and the bot keeps its memberships, so history still reads as the agent
    and reactivating restores it (with new tokens)."""
    agent.is_active = False
    agent.save(update_fields=["is_active", "updated_at"])
    bot = agent.bot_user
    bot.is_active = False
    bot.save(update_fields=["is_active"])
    APIToken.objects.filter(user=bot, is_active=True).update(is_active=False)
