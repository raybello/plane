# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""D1: agent members (bot users), their admin endpoints and identity lookups."""

import pytest

from plane.db.models import (
    APIToken,
    IssueComment,
    Project,
    ProjectMember,
    User,
    Workspace,
    WorkspaceMember,
)
from plane.integrations.agents.identity import get_agent_for_login, get_agent_for_user, is_agent_user
from plane.integrations.agents.members import create_agent
from plane.integrations.agents.tokens import create_agent_token
from plane.integrations.bot import get_or_create_github_bot
from plane.integrations.constants import BOT_TYPE_AGENT
from plane.integrations.models import IntegrationAgent

BASE = "https://plane.example.test"
AGENTS_URL = "/api/integrations/workspaces/test-workspace/agents/"


@pytest.mark.django_db
class TestAgentModel:
    def test_create_agent_makes_bot_member(self, agent_env):
        agent = agent_env["agent"]
        bot = agent.bot_user
        assert agent.slug == "claude"
        assert agent.github_logins == ["claude[bot]", "claude-agent"]
        assert bot.is_bot and bot.bot_type == BOT_TYPE_AGENT
        assert bot.display_name == "Claude" and bot.first_name == "Claude"
        assert bot.email.endswith("@plane.example.test")
        assert not bot.check_password("")
        member = WorkspaceMember.objects.get(workspace=agent_env["workspace"], member=bot)
        assert member.role == 15
        assert ProjectMember.objects.filter(project=agent_env["project"], member=bot, is_active=True, role=15).exists()
        assert not ProjectMember.objects.filter(project=agent_env["other_project"], member=bot).exists()

    def test_slugs_are_unique_per_workspace(self, agent_env):
        second = create_agent(agent_env["workspace"], name="Claude")
        assert second.slug == "claude-2"

    def test_identity_lookups(self, agent_env):
        agent, workspace = agent_env["agent"], agent_env["workspace"]
        assert get_agent_for_login(workspace.id, "CLAUDE") == agent
        assert get_agent_for_login(workspace.id, "claude[bot]") == agent
        assert get_agent_for_login(workspace.id, "@Claude-Agent") == agent
        assert get_agent_for_login(workspace.id, "claude-agent[bot]") == agent
        assert get_agent_for_login(workspace.id, "octocat") is None
        assert get_agent_for_login(workspace.id, "") is None

        other_ws = Workspace.objects.create(name="Other", slug="other-ws", owner=agent_env["user"])
        assert get_agent_for_login(other_ws.id, "claude") is None

        assert is_agent_user(agent.bot_user)
        assert get_agent_for_user(agent.bot_user) == agent
        assert not is_agent_user(agent_env["user"])
        assert get_agent_for_user(agent_env["user"]) is None
        assert not is_agent_user(get_or_create_github_bot(workspace))
        assert not is_agent_user(None)

        agent.is_active = False
        agent.save()
        assert get_agent_for_login(workspace.id, "claude") is None
        assert get_agent_for_user(agent.bot_user) is None


@pytest.mark.django_db
class TestAgentAdminEndpoints:
    def test_create_list_and_validation(self, session_client, agent_env):
        resp = session_client.post(
            AGENTS_URL,
            {"name": "Codex", "github_logins": ["codex-bot"], "project_ids": [str(agent_env["other_project"].id)]},
            format="json",
        )
        assert resp.status_code == 201, resp.content
        body = resp.json()
        assert body["slug"] == "codex"
        assert body["project_ids"] == [str(agent_env["other_project"].id)]
        assert body["owner_id"] == str(agent_env["user"].id)
        assert body["active_token_count"] == 0

        listed = session_client.get(AGENTS_URL).json()
        assert [a["slug"] for a in listed] == ["claude", "codex"]

        taken = session_client.post(AGENTS_URL, {"name": "Copy", "github_logins": ["CODEX-BOT"]}, format="json")
        assert taken.status_code == 400 and "Codex" in taken.json()["error"]
        reserved = session_client.post(AGENTS_URL, {"name": "Me", "slug": "me"}, format="json")
        assert reserved.status_code == 400
        missing = session_client.post(AGENTS_URL, {"name": ""}, format="json")
        assert missing.status_code == 400
        foreign = Workspace.objects.create(name="Foreign", slug="foreign", owner=agent_env["user"])
        foreign_project = Project.objects.create(name="F", identifier="FOR", workspace=foreign)
        bad = session_client.post(AGENTS_URL, {"name": "Bad", "project_ids": [str(foreign_project.id)]}, format="json")
        assert bad.status_code == 400

    def test_members_cannot_manage_agents(self, api_client, agent_env):
        member = User.objects.create(username="member", email="member@plane.example.test")
        WorkspaceMember.objects.create(workspace=agent_env["workspace"], member=member, role=15)
        api_client.force_authenticate(user=member)
        assert api_client.get(AGENTS_URL).status_code == 403
        assert api_client.post(AGENTS_URL, {"name": "X"}, format="json").status_code == 403
        url = f"{AGENTS_URL}{agent_env['agent'].id}/"
        assert api_client.delete(url).status_code == 403

    def test_update_rename_and_projects(self, session_client, agent_env):
        agent = agent_env["agent"]
        url = f"{AGENTS_URL}{agent.id}/"
        resp = session_client.patch(
            url,
            {"name": "Claude Code", "project_ids": [str(agent_env["other_project"].id)], "github_logins": ["cc"]},
            format="json",
        )
        assert resp.status_code == 200, resp.content
        agent.refresh_from_db()
        agent.bot_user.refresh_from_db()
        assert agent.name == "Claude Code" and agent.slug == "claude"
        assert agent.bot_user.display_name == "Claude Code"
        assert agent.github_logins == ["cc"]
        assert resp.json()["project_ids"] == [str(agent_env["other_project"].id)]
        assert not ProjectMember.objects.get(project=agent_env["project"], member=agent.bot_user).is_active

    def test_deactivate_revokes_tokens_and_reactivate(self, session_client, agent_env):
        agent = agent_env["agent"]
        token, _ = create_agent_token(agent, projects=[agent_env["project"]])
        url = f"{AGENTS_URL}{agent.id}/"
        assert session_client.delete(url).status_code == 204
        agent.refresh_from_db()
        agent.bot_user.refresh_from_db()
        token.refresh_from_db()
        assert not agent.is_active and not agent.bot_user.is_active and not token.is_active

        resp = session_client.patch(url, {"is_active": True}, format="json")
        assert resp.status_code == 200 and resp.json()["is_active"] is True
        agent.bot_user.refresh_from_db()
        token.refresh_from_db()
        assert agent.bot_user.is_active
        assert not token.is_active  # revoked tokens stay revoked

    def test_public_agent_list(self, client, agent_env):
        token = APIToken.objects.create(user=agent_env["user"], workspace=agent_env["workspace"], label="human")
        resp = client.get("/api/v1/workspaces/test-workspace/agents/", HTTP_X_API_KEY=token.token)
        assert resp.status_code == 200
        assert resp.json() == [
            {
                "id": str(agent_env["agent"].id),
                "name": "Claude",
                "slug": "claude",
                "bot_user_id": str(agent_env["agent"].bot_user_id),
                "github_logins": ["claude[bot]", "claude-agent"],
            }
        ]
        outsider = User.objects.create(username="out", email="out@plane.example.test")
        outsider_token = APIToken.objects.create(user=outsider, label="out")
        resp = client.get("/api/v1/workspaces/test-workspace/agents/", HTTP_X_API_KEY=outsider_token.token)
        assert resp.status_code == 403


@pytest.mark.django_db
def test_agent_comment_reads_as_agent(client, agent_env, mock_celery):
    """What an agent token does is attributed to the agent's bot user, named after the agent."""
    agent = agent_env["agent"]
    token, _ = create_agent_token(agent, projects=[agent_env["project"]])
    issue = agent_env["issue"]
    url = f"/api/v1/workspaces/test-workspace/projects/{issue.project_id}/work-items/{issue.id}/comments/"
    resp = client.post(
        url, {"comment_html": "<p>Started</p>"}, content_type="application/json", HTTP_X_API_KEY=token.token
    )
    assert resp.status_code == 201, resp.content
    comment = IssueComment.objects.get(pk=resp.json()["id"])
    assert comment.actor_id == agent.bot_user_id
    assert comment.actor.display_name == "Claude"
    assert IntegrationAgent.objects.get(bot_user=comment.actor) == agent
