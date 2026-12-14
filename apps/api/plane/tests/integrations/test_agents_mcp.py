# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""AGENT_PLAN A2/A3: MCP tools take `work_item`, and the MCP protocol contract over stdio and streamable HTTP."""

import io
import json
from unittest.mock import patch

import pytest

from plane.db.models import APIToken, User
from plane.integrations.mcp import MCPServer, PlaneDevelopmentClient, TOOL_DEFINITIONS, call_tool
from plane.integrations.mcp.server import SUPPORTED_PROTOCOL_VERSIONS
from plane.integrations.mcp.tools import resolve_target

from .test_api_mcp_diff import k1_env  # noqa: F401 - fixture

MCP_URL = "/api/integrations/mcp/"


def stub_client(responder):
    calls = []

    def transport(method, url, headers, body, timeout):
        calls.append((method, url, json.loads(body.decode()) if body else None))
        return responder(method, url)

    client = PlaneDevelopmentClient(host_url="https://plane.example.test", api_key="plane_api_x", transport=transport)
    return client, calls


def ok(method, url):
    return 200, json.dumps({"ok": True, "url": url}).encode()


@pytest.mark.unit
class TestToolArguments:
    def test_work_item_uses_identifier_routes(self):
        client, calls = stub_client(ok)
        call_tool("list_development_items", {"work_item": "mcore-61", "workspace_slug": "acme"}, client=client)
        call_tool("get_branch_name", {"work_item": "MCORE-61"}, client=client, workspace_slug="acme")
        call_tool(
            "link_pr",
            {"work_item": "MCORE-61", "url": "https://github.com/a/b/pull/1"},
            client=client,
            workspace_slug="acme",
        )
        call_tool(
            "get_work_context",
            {"work_item": "MCORE-61", "sections": ["development"], "max_chars": 5000},
            client=client,
            workspace_slug="acme",
        )
        call_tool(
            "start_work",
            {"work_item": "MCORE-61", "draft_pr": True, "repository": "acme/web"},
            client=client,
            workspace_slug="acme",
        )
        call_tool(
            "preview_links", {"title": "MCORE-61 x", "commits": ["Refs MCORE-1"]}, client=client, workspace_slug="acme"
        )
        base = "https://plane.example.test/api/v1/workspaces/acme"
        assert [(method, url) for method, url, _ in calls] == [
            ("GET", f"{base}/work-items/MCORE-61/development/"),
            ("GET", f"{base}/work-items/MCORE-61/development/branch-name/"),
            ("POST", f"{base}/work-items/MCORE-61/development/links/"),
            ("GET", f"{base}/work-items/MCORE-61/context/?sections=development&max_chars=5000"),
            ("POST", f"{base}/work-items/MCORE-61/development/start/"),
            ("POST", f"{base}/development/preview-links/"),
        ]
        assert calls[4][2] == {"repository": "acme/web", "draft_pr": True}
        assert calls[5][2] == {"commits": ["Refs MCORE-1"], "title": "MCORE-61 x"}

    def test_url_supplies_the_workspace(self):
        assert resolve_target({"work_item": "https://plane.example.test/acme/browse/SBX-3/"}) == ("acme", None, "SBX-3")
        assert resolve_target({"workspace_slug": "w", "project_id": "p", "work_item_id": "i"}) == ("w", "p", "i")

    def test_uuid_triple_still_works(self):
        client, calls = stub_client(ok)
        call_tool(
            "list_development_items",
            {"workspace_slug": "acme", "project_id": "p1", "work_item_id": "w1"},
            client=client,
        )
        assert calls[0][1].endswith("/workspaces/acme/projects/p1/work-items/w1/development/")

    def test_actionable_errors(self, monkeypatch):
        monkeypatch.delenv("PLANE_WORKSPACE_SLUG", raising=False)
        client, _ = stub_client(ok)
        with pytest.raises(ValueError, match="pass 'work_item'"):
            call_tool("get_branch_name", {"workspace_slug": "acme"}, client=client)
        with pytest.raises(ValueError, match="Did you mean MCORE-61"):
            call_tool("get_branch_name", {"work_item": "MCORE 61", "workspace_slug": "acme"}, client=client)
        with pytest.raises(ValueError, match="workspace_slug"):
            call_tool("get_branch_name", {"work_item": "MCORE-61"}, client=client)
        monkeypatch.setenv("PLANE_WORKSPACE_SLUG", "envws")
        assert resolve_target({"work_item": "MCORE-61"}) == ("envws", None, "MCORE-61")
        with pytest.raises(ValueError, match="sections"):
            call_tool("get_work_context", {"work_item": "A-1", "sections": ["nope"]}, client=client)
        with pytest.raises(ValueError, match="at least one"):
            call_tool("preview_links", {"workspace_slug": "acme"}, client=client)

    def test_api_suggestions_reach_the_agent(self):
        def not_found(method, url):
            return 404, json.dumps({"error": "No work item MCORE-999.", "suggestions": ["MCORE-99"]}).encode()

        client, _ = stub_client(not_found)
        server = MCPServer(client=client, workspace_slug="acme")
        reply = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "get_work_context", "arguments": {"work_item": "MCORE-999"}},
            }
        )
        assert reply["result"]["isError"] is True
        assert reply["result"]["content"][0]["text"] == "No work item MCORE-999. Suggestions: MCORE-99."


@pytest.mark.unit
class TestProtocolContract:
    """JSON-RPC behaviour shared by the stdio and HTTP transports."""

    server = MCPServer(client=stub_client(ok)[0], workspace_slug="acme")

    def test_initialize_negotiates_version(self):
        for version in SUPPORTED_PROTOCOL_VERSIONS:
            reply = self.server.handle_message(
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": version}}
            )
            assert reply["result"]["protocolVersion"] == version
        reply = self.server.handle_message(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "1999-01-01"}}
        )
        assert reply["result"]["protocolVersion"] == SUPPORTED_PROTOCOL_VERSIONS[0]
        assert reply["result"]["capabilities"] == {"tools": {"listChanged": False}}
        assert "work_item" in reply["result"]["instructions"]

    def test_notifications_and_responses_get_no_reply(self):
        for message in (
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 1}},
            {"jsonrpc": "2.0", "method": "some/unknown_notification"},
            {"jsonrpc": "2.0", "id": 5, "result": {}},
        ):
            assert self.server.handle_message(message) is None

    def test_errors(self):
        assert self.server.handle_message({"id": 1, "method": "ping"})["error"]["code"] == -32600
        assert self.server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "nope"})["error"]["code"] == -32601
        reply = self.server.handle_message(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "nope"}}
        )
        assert reply["error"]["code"] == -32602 and "Available tools" in reply["error"]["message"]
        assert self.server.handle_payload([])["error"]["code"] == -32600

    def test_tool_schemas(self):
        tools = self.server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
        names = [tool["name"] for tool in tools]
        assert names == [
            "list_development_items",
            "link_pr",
            "get_branch_name",
            "get_work_context",
            "preview_links",
            "start_work",
        ]
        for tool in tools:
            assert tool["description"] and tool["inputSchema"]["type"] == "object"
            assert set(tool["inputSchema"]["required"]) <= set(tool["inputSchema"]["properties"])
        assert TOOL_DEFINITIONS == tools

    def test_batch_and_stdio(self):
        batch = [
            {"jsonrpc": "2.0", "id": 1, "method": "ping"},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        ]
        replies = self.server.handle_payload(batch)
        assert [reply["id"] for reply in replies] == [1, 2]
        assert self.server.handle_payload([{"jsonrpc": "2.0", "method": "notifications/initialized"}]) is None

        stdin = io.StringIO(
            "\n".join(
                [
                    json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
                    json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                    "not json",
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": 3,
                            "method": "tools/call",
                            "params": {"name": "get_branch_name", "arguments": {"work_item": "SBX-1"}},
                        }
                    ),
                ]
            )
            + "\n"
        )
        stdout = io.StringIO()
        self.server.serve_stdio(stdin=stdin, stdout=stdout)
        lines = [json.loads(line) for line in stdout.getvalue().splitlines()]
        assert [line.get("id") for line in lines] == [1, None, 3]
        assert lines[1]["error"]["code"] == -32700
        called = json.loads(lines[2]["result"]["content"][0]["text"])
        assert called["url"].endswith("/workspaces/acme/work-items/SBX-1/development/branch-name/")


def rpc(method, params=None, msg_id=1):
    message = {"jsonrpc": "2.0", "method": method}
    if msg_id is not None:
        message["id"] = msg_id
    if params is not None:
        message["params"] = params
    return message


@pytest.mark.django_db
class TestStreamableHTTP:
    def headers(self, env, **extra):
        return {
            "HTTP_X_API_KEY": env["token"].token,
            "HTTP_X_WORKSPACE_SLUG": env["workspace"].slug,
            "HTTP_ACCEPT": "application/json, text/event-stream",
            **extra,
        }

    def post(self, client, payload, **headers):
        return client.post(MCP_URL, json.dumps(payload), content_type="application/json", **headers)

    def test_session_flow(self, client, k1_env):  # noqa: F811
        headers = self.headers(k1_env)
        init = self.post(client, rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}}), **headers)
        assert init.status_code == 200 and init["Content-Type"].startswith("application/json")
        assert init.json()["result"]["protocolVersion"] == "2025-03-26"

        note = self.post(client, rpc("notifications/initialized", msg_id=None), **headers)
        assert note.status_code == 202 and note.content == b""

        headers["HTTP_MCP_PROTOCOL_VERSION"] = "2025-03-26"
        tools = self.post(client, rpc("tools/list", msg_id=2), **headers).json()["result"]["tools"]
        assert "start_work" in [tool["name"] for tool in tools]

        # A real tool call, dispatched in-process to the /api/v1/ identifier route.
        reply = self.post(
            client,
            rpc("tools/call", {"name": "list_development_items", "arguments": {"work_item": "sbx-1"}}, 3),
            **headers,
        ).json()
        assert reply["result"]["isError"] is False, reply
        body = json.loads(reply["result"]["content"][0]["text"])
        assert body["identifier"] == "SBX-1" and body["pull_requests"][0]["number"] == 42

        reply = self.post(
            client, rpc("tools/call", {"name": "get_branch_name", "arguments": {"work_item": "SBX-11"}}, 4), **headers
        ).json()
        assert reply["result"]["isError"] is True
        assert "Did you mean SBX-1" in reply["result"]["content"][0]["text"]

        with patch("plane.integrations.agents.context.fetch_review_threads", return_value=[]):
            reply = self.post(
                client,
                rpc("tools/call", {"name": "get_work_context", "arguments": {"work_item": "SBX-1"}}, 5),
                **headers,
            ).json()
        assert json.loads(reply["result"]["content"][0]["text"])["work_item"]["identifier"] == "SBX-1"

        reply = self.post(
            client,
            rpc(
                "tools/call",
                {"name": "preview_links", "arguments": {"title": "SBX-1 tidy", "repository": "acme/web"}},
                6,
            ),
            **headers,
        ).json()
        assert json.loads(reply["result"]["content"][0]["text"])["would_link"] == ["SBX-1"]

    def test_bearer_auth_and_batch(self, client, k1_env):  # noqa: F811
        headers = self.headers(k1_env, HTTP_AUTHORIZATION=f"Bearer {k1_env['token'].token}")
        headers.pop("HTTP_X_API_KEY")
        replies = self.post(client, [rpc("ping", msg_id=1), rpc("tools/list", msg_id=2)], **headers).json()
        assert [reply["id"] for reply in replies] == [1, 2]

    def test_auth_and_workspace_errors(self, client, k1_env):  # noqa: F811
        headers = self.headers(k1_env)
        no_key = {k: v for k, v in headers.items() if k != "HTTP_X_API_KEY"}
        response = self.post(client, rpc("ping"), **no_key)
        assert response.status_code == 401 and response["WWW-Authenticate"].startswith("Bearer")
        assert "X-API-Key" in response.json()["error"]["message"]

        response = self.post(client, rpc("ping"), **{**headers, "HTTP_X_API_KEY": "plane_api_bogus"})
        assert response.status_code == 401

        no_ws = {k: v for k, v in headers.items() if k != "HTTP_X_WORKSPACE_SLUG"}
        response = self.post(client, rpc("ping"), **no_ws)
        assert response.status_code == 400 and "X-Workspace-Slug" in response.json()["error"]["message"]
        assert (
            client.post(
                f"{MCP_URL}?workspace={k1_env['workspace'].slug}",
                json.dumps(rpc("ping")),
                content_type="application/json",
                **no_ws,
            ).status_code
            == 200
        )

        outsider = User.objects.create(username="outsider", email="outsider@plane.example.test")
        token = APIToken.objects.create(user=outsider, label="outsider")
        response = self.post(client, rpc("ping"), **{**headers, "HTTP_X_API_KEY": token.token})
        assert response.status_code == 403

    def test_transport_errors(self, client, k1_env):  # noqa: F811
        headers = self.headers(k1_env)
        response = client.get(MCP_URL, **headers)
        assert response.status_code == 405 and response["Allow"] == "POST"
        assert client.delete(MCP_URL, **headers).status_code == 405
        response = client.post(MCP_URL, "{not json", content_type="application/json", **headers)
        assert response.status_code == 400 and response.json()["error"]["code"] == -32700
        response = self.post(client, rpc("ping"), **{**headers, "HTTP_MCP_PROTOCOL_VERSION": "1999-01-01"})
        assert response.status_code == 400
        response = self.post(client, rpc("ping"), **{**headers, "HTTP_ORIGIN": "https://evil.example.test"})
        assert response.status_code == 403
        assert (
            client.post(
                "/api/integrations/mcp", json.dumps(rpc("ping")), content_type="application/json", **headers
            ).status_code
            == 200
        )
