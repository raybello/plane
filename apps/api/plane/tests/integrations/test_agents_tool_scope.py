# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Scoped agent tokens (D3) on the A/B agent tools: identifier routes, context, start, preview and HTTP MCP."""

import json
from unittest.mock import patch

import pytest

from plane.integrations.agents.tokens import create_agent_token


@pytest.fixture
def scoped(agent_env):
    token, _scope = create_agent_token(agent_env["agent"], projects=[agent_env["project"]])
    return token


def v1(env):
    return f"/api/v1/workspaces/{env['workspace'].slug}"


@pytest.mark.django_db
class TestScopedTokens:
    def test_identifier_routes_hold_the_token_to_its_projects(self, client, agent_env, scoped):
        key = {"HTTP_X_API_KEY": scoped.token}
        assert client.get(f"{v1(agent_env)}/work-items/CORE-1/development/", **key).status_code == 200
        response = client.get(f"{v1(agent_env)}/work-items/OTH-1/development/", **key)
        assert response.status_code == 403 and "isn't allowed to access that project" in response.json()["error"]
        assert client.get(f"{v1(agent_env)}/work-items/OTH-1/development/branch-name/", **key).status_code == 403
        with patch("plane.integrations.agents.context.fetch_review_threads", return_value=[]):
            assert client.get(f"{v1(agent_env)}/work-items/CORE-1/context/", **key).status_code == 200
            assert client.get(f"{v1(agent_env)}/work-items/OTH-1/context/", **key).status_code == 403
        response = client.post(
            f"{v1(agent_env)}/work-items/OTH-1/development/start/", {}, content_type="application/json", **key
        )
        assert response.status_code == 403

    def test_preview_hides_other_projects(self, client, agent_env, scoped):
        response = client.post(
            f"{v1(agent_env)}/development/preview-links/",
            {"title": "CORE-1 and OTH-1"},
            content_type="application/json",
            HTTP_X_API_KEY=scoped.token,
        )
        assert response.status_code == 200
        items = {item["work_item"]: item for item in response.json()["pull_request"]["links"]}
        assert items["CORE-1"]["title"] == "Build the thing"
        assert "title" not in items["OTH-1"]

    @pytest.mark.parametrize("auth", ["x-api-key", "bearer"])
    def test_mcp_http_applies_the_scope(self, client, agent_env, scoped, auth):
        headers = {"HTTP_X_WORKSPACE_SLUG": agent_env["workspace"].slug}
        if auth == "bearer":
            headers["HTTP_AUTHORIZATION"] = f"Bearer {scoped.token}"
        else:
            headers["HTTP_X_API_KEY"] = scoped.token

        def call(work_item):
            message = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "list_development_items", "arguments": {"work_item": work_item}},
            }
            response = client.post(
                "/api/integrations/mcp/", json.dumps(message), content_type="application/json", **headers
            )
            assert response.status_code == 200
            return response.json()["result"]

        allowed = call("CORE-1")
        assert allowed["isError"] is False and json.loads(allowed["content"][0]["text"])["identifier"] == "CORE-1"
        denied = call("OTH-1")
        assert denied["isError"] is True and "isn't allowed to access that project" in denied["content"][0]["text"]
