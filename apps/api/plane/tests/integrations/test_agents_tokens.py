# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""D3: scoped, expiring agent tokens and the scope middleware."""

from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.utils import timezone

from plane.db.models import APIToken, Workspace, WorkspaceMember
from plane.integrations.agents.tokens import create_agent_token, project_scope_denial
from plane.integrations.constants import AgentTokenScope
from plane.integrations.models import IntegrationAgentTokenScope
from plane.tests.integrations.test_agents_members import AGENTS_URL

V1 = "/api/v1/workspaces/test-workspace"


def _item_url(issue, suffix=""):
    return f"{V1}/projects/{issue.project_id}/work-items/{issue.id}/{suffix}"


@pytest.fixture
def scoped(agent_env):
    token, scope = create_agent_token(agent_env["agent"], projects=[agent_env["project"]])
    return token


@pytest.mark.django_db
class TestTokenAdminEndpoints:
    def test_create_list_and_revoke(self, session_client, agent_env):
        agent = agent_env["agent"]
        url = f"{AGENTS_URL}{agent.id}/tokens/"
        resp = session_client.post(
            url,
            {"project_ids": [str(agent_env["other_project"].id)], "scopes": ["comments"], "expires_in_days": 7},
            format="json",
        )
        assert resp.status_code == 201, resp.content
        body = resp.json()
        assert body["token"].startswith("plane_api_")
        assert body["scopes"] == ["comments"]
        assert body["status"] == "active" and body["last_used"] is None
        token = APIToken.objects.get(token=body["token"])
        assert token.user_id == agent.bot_user_id and token.user_type == 1
        assert timedelta(days=6) < token.expired_at - timezone.now() <= timedelta(days=7)
        # Creating a token for a project makes the bot a member there.
        assert (
            str(agent_env["other_project"].id) in session_client.get(f"{AGENTS_URL}{agent.id}/").json()["project_ids"]
        )

        listed = session_client.get(url).json()
        assert len(listed) == 1 and "token" not in listed[0]
        assert listed[0]["token_hint"] == f"…{body['token'][-4:]}"

        assert session_client.delete(f"{url}{body['id']}/").status_code == 204
        assert session_client.get(url).json()[0]["status"] == "revoked"

    def test_defaults_and_validation(self, session_client, agent_env):
        url = f"{AGENTS_URL}{agent_env['agent'].id}/tokens/"
        resp = session_client.post(url, {"project_ids": [str(agent_env["project"].id)]}, format="json")
        assert resp.status_code == 201
        assert resp.json()["scopes"] == ["development", "work_items_read", "comments"]
        token = APIToken.objects.get(pk=resp.json()["id"])
        assert timedelta(days=29) < token.expired_at - timezone.now() <= timedelta(days=30)

        assert session_client.post(url, {"project_ids": []}, format="json").status_code == 400
        project = [str(agent_env["project"].id)]
        assert session_client.post(url, {"project_ids": project, "scopes": ["admin"]}, format="json").status_code == 400
        assert session_client.post(url, {"project_ids": project, "scopes": []}, format="json").status_code == 400
        long_lived = {"project_ids": project, "expires_in_days": 1000}
        assert session_client.post(url, long_lived, format="json").status_code == 400

        agent_env["agent"].is_active = False
        agent_env["agent"].save()
        assert session_client.post(url, {"project_ids": project}, format="json").status_code == 400


@pytest.mark.django_db
class TestScopeEnforcement:
    def test_allowed_project_and_groups(self, client, agent_env, scoped, mock_celery):
        issue = agent_env["issue"]
        key = {"HTTP_X_API_KEY": scoped.token}
        assert client.get(_item_url(issue), **key).status_code == 200
        assert client.get(f"{V1}/work-items/CORE-{issue.sequence_id}/", **key).status_code == 200
        assert client.get(_item_url(issue, "comments/"), **key).status_code == 200
        assert client.get(_item_url(issue, "development/"), **key).status_code == 200
        assert client.get("/api/v1/users/me/", **key).status_code == 200
        resp = client.post(
            _item_url(issue, "comments/"), {"comment_html": "<p>hi</p>"}, content_type="application/json", **key
        )
        assert resp.status_code == 201
        scoped.refresh_from_db()
        assert scoped.last_used is not None

    def test_denied_outside_scope(self, client, agent_env, scoped):
        key = {"HTTP_X_API_KEY": scoped.token}
        issue, other = agent_env["issue"], agent_env["other_issue"]
        # Other project, by UUID route and by identifier route.
        resp = client.get(_item_url(other), **key)
        assert resp.status_code == 403 and "project" in resp.json()["error"]
        assert client.get(f"{V1}/work-items/OTH-{other.sequence_id}/", **key).status_code == 403
        assert client.get(f"{V1}/work-items/NOPE-1/", **key).status_code == 403
        assert client.get(_item_url(other, "development/"), **key).status_code == 403
        # Endpoints outside the groups.
        assert client.get(f"{V1}/projects/", **key).status_code == 403
        assert client.get(f"{V1}/work-items/search/?search=x", **key).status_code == 403
        assert client.get(f"{V1}/projects/{issue.project_id}/states/", **key).status_code == 403
        # Writes the read group doesn't allow.
        patch_resp = client.patch(_item_url(issue), {"name": "x"}, content_type="application/json", **key)
        assert patch_resp.status_code == 403
        assert client.delete(_item_url(issue), **key).status_code == 403
        # Another workspace.
        Workspace.objects.create(name="Other", slug="other-ws", owner=agent_env["user"])
        assert client.get("/api/v1/workspaces/other-ws/agents/", **key).status_code == 403
        # Session app endpoints.
        assert client.get("/api/integrations/workspaces/test-workspace/agents/", **key).status_code in (401, 403)

    def test_missing_scope_group(self, client, agent_env):
        token, _ = create_agent_token(
            agent_env["agent"], projects=[agent_env["project"]], scopes=[AgentTokenScope.WORK_ITEMS_READ]
        )
        key = {"HTTP_X_API_KEY": token.token}
        issue = agent_env["issue"]
        assert client.get(_item_url(issue), **key).status_code == 200
        resp = client.get(_item_url(issue, "comments/"), **key)
        assert resp.status_code == 403 and "comments" in resp.json()["error"]
        assert client.get(_item_url(issue, "development/"), **key).status_code == 403

    def test_expired_and_revoked_tokens_fail(self, client, agent_env, scoped):
        """Upstream authentication still decides validity (it answers 403 "not valid")."""
        key = {"HTTP_X_API_KEY": scoped.token}
        scoped.expired_at = timezone.now() - timedelta(minutes=1)
        scoped.save()
        resp = client.get(_item_url(agent_env["issue"]), **key)
        assert resp.status_code in (401, 403) and "not valid" in resp.json()["detail"]
        scoped.expired_at = None
        scoped.is_active = False
        scoped.save()
        resp = client.get(_item_url(agent_env["issue"]), **key)
        assert resp.status_code in (401, 403) and "not valid" in resp.json()["detail"]

    def test_never_acts_as_workspace_admin(self, client, agent_env, scoped):
        WorkspaceMember.objects.filter(member=agent_env["agent"].bot_user).update(role=20)
        resp = client.get(_item_url(agent_env["issue"]), HTTP_X_API_KEY=scoped.token)
        assert resp.status_code == 403 and "admin" in resp.json()["error"]

    def test_unscoped_token_behaves_as_before(self, client, agent_env):
        """Regression: an API key without a scope row is untouched by the middleware."""
        token = APIToken.objects.create(user=agent_env["user"], workspace=agent_env["workspace"], label="human")
        assert not IntegrationAgentTokenScope.objects.filter(token=token).exists()
        key = {"HTTP_X_API_KEY": token.token}
        other = agent_env["other_issue"]
        assert client.get(f"{V1}/projects/", **key).status_code == 200
        assert client.get(_item_url(other), **key).status_code == 200
        assert client.get(f"{V1}/work-items/search/?search=x", **key).status_code == 200
        assert client.get(f"{V1}/projects/{other.project_id}/states/", **key).status_code == 200
        # Same for an unscoped key owned by the agent's bot user.
        bot_token = APIToken.objects.create(user=agent_env["agent"].bot_user, label="plain")
        assert client.get(f"{V1}/projects/", HTTP_X_API_KEY=bot_token.token).status_code == 200
        # And requests without a key are unaffected.
        assert client.get(f"{V1}/projects/").status_code == 401


@pytest.mark.django_db
def test_project_scope_denial_helper(agent_env, scoped):
    scope = IntegrationAgentTokenScope.objects.get(token=scoped)
    request = SimpleNamespace(agent_token_scope=scope)
    assert project_scope_denial(request, agent_env["project"].id) is None
    assert "project" in project_scope_denial(request, agent_env["other_project"].id)
    assert project_scope_denial(SimpleNamespace(), agent_env["other_project"].id) is None
