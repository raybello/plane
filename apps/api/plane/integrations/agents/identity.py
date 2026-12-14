# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Look up registered agents (D1) by GitHub login or by their Plane bot user."""

from typing import Optional

from plane.integrations.constants import BOT_TYPE_AGENT
from plane.integrations.models import IntegrationAgent


def normalize_login(login: str) -> str:
    return str(login or "").strip().lstrip("@").lower()


def _login_variants(login: str) -> list:
    login = normalize_login(login)
    if not login:
        return []
    base = login[: -len("[bot]")] if login.endswith("[bot]") else login
    return [base, f"{base}[bot]"]


def get_agent_for_login(workspace_id, github_login: str) -> Optional[IntegrationAgent]:
    """The active agent in the workspace that uses this GitHub login.

    Matching ignores case, a leading "@" and the "[bot]" suffix of GitHub App bot accounts."""
    variants = _login_variants(github_login)
    if not variants or workspace_id is None:
        return None
    agents = IntegrationAgent.objects.filter(workspace_id=workspace_id, is_active=True).select_related("bot_user")
    for variant in variants:
        agent = agents.filter(github_logins__contains=[variant]).first()
        if agent is not None:
            return agent
    return None


def is_agent_user(user) -> bool:
    """True for the bot user of a registered agent (active or not). Needs no query."""
    return bool(
        user is not None
        and getattr(user, "is_authenticated", False)
        and getattr(user, "is_bot", False)
        and getattr(user, "bot_type", None) == BOT_TYPE_AGENT
    )


def get_agent_for_user(user) -> Optional[IntegrationAgent]:
    """The active agent whose bot user this is, or None for people and other bots."""
    if not is_agent_user(user):
        return None
    return IntegrationAgent.objects.filter(bot_user=user, is_active=True).select_related("workspace").first()
