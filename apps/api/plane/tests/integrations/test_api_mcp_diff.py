# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""K1: Public REST API (F8.1), MCP tools (F8.2), and Read-only PR Diff Viewer (F8.4)."""

import io
import json
import uuid
from unittest.mock import MagicMock, patch

import pytest

from plane.db.models import APIToken, Issue, Project, ProjectMember, State, User, Workspace, WorkspaceMember
from plane.integrations.api.diff import MAX_PATCH_CHARS
from plane.integrations.bot import get_or_create_github_bot
from plane.integrations.constants import EntityKind, LinkSource, LinkType, Provider
from plane.integrations.github.app_setup import set_enabled
from plane.integrations.github.errors import GitHubNotFound, GitHubRequestError
from plane.integrations.mcp import (
    MCPServer,
    PlaneAPIError,
    PlaneDevelopmentClient,
    TOOL_DEFINITIONS,
    call_tool,
    register_with_fastmcp,
)
from plane.integrations.models import (
    ExternalEntity,
    IntegrationInstallation,
    IntegrationRepository,
    WorkItemExternalLink,
)
from plane.integrations.preferences import update_settings
from plane.tests.integrations.test_linking import pr_payload


@pytest.fixture
def k1_env(workspace, create_user):
    set_enabled(True)
    project = Project.objects.create(name="Sandbox", identifier="SBX", workspace=workspace, created_by=create_user)
    ProjectMember.objects.create(project=project, member=create_user, role=20)
    todo = State.objects.create(name="Todo", project=project, group="unstarted")
    issue = Issue.objects.create(name="Add public API", project=project, state=todo)
    installation = IntegrationInstallation.objects.create(
        workspace=workspace,
        external_installation_id=88,
        account_id=600,
        account_login="acme",
        permissions={"pull_requests": "write", "contents": "read"},
        bot_user=get_or_create_github_bot(workspace),
    )
    repository = IntegrationRepository.objects.create(
        installation=installation,
        workspace=workspace,
        external_repo_id=101,
        full_name="acme/web",
        html_url="https://github.com/acme/web",
        default_branch="main",
    )
    token = APIToken.objects.create(user=create_user, workspace=workspace, label="k1-test")
    pr_entity = ExternalEntity.objects.create(
        workspace=workspace,
        provider=Provider.GITHUB,
        repository=repository,
        kind=EntityKind.PULL_REQUEST,
        external_id="PR_42",
        number=42,
        title="SBX-1 Add public API",
        url="https://github.com/acme/web/pull/42",
        state="open",
        author_login="octo",
        data={
            "head_ref": "octo/sbx-1-add-public-api",
            "base_ref": "main",
            "draft": False,
            "additions": 25,
            "deletions": 4,
            "changed_files": 2,
            "reviews": {"reviewer1": {"state": "APPROVED"}},
            "checks": {"state": "success", "total": 2, "failed": 0, "pending": 0, "items": []},
        },
    )
    branch_entity = ExternalEntity.objects.create(
        workspace=workspace,
        provider=Provider.GITHUB,
        repository=repository,
        kind=EntityKind.BRANCH,
        external_id="octo/sbx-1-add-public-api",
        title="octo/sbx-1-add-public-api",
        url="https://github.com/acme/web/tree/octo/sbx-1-add-public-api",
        state="active",
        author_login="octo",
    )
    commit_entity = ExternalEntity.objects.create(
        workspace=workspace,
        provider=Provider.GITHUB,
        repository=repository,
        kind=EntityKind.COMMIT,
        external_id="abcdef1234567890",
        title="Implement endpoint",
        url="https://github.com/acme/web/commit/abcdef1234567890",
        state="pushed",
        author_login="octo",
        data={"message": "Implement endpoint\n\nRefs SBX-1", "branch": "octo/sbx-1-add-public-api"},
    )
    pr_link = WorkItemExternalLink.objects.create(
        issue=issue, entity=pr_entity, link_type=LinkType.CLOSES, source=LinkSource.BODY
    )
    branch_link = WorkItemExternalLink.objects.create(
        issue=issue, entity=branch_entity, link_type=LinkType.CLOSES, source=LinkSource.BRANCH
    )
    commit_link = WorkItemExternalLink.objects.create(
        issue=issue, entity=commit_entity, link_type=LinkType.CONTRIBUTES, source=LinkSource.COMMIT
    )
    return {
        "workspace": workspace,
        "user": create_user,
        "project": project,
        "issue": issue,
        "installation": installation,
        "repository": repository,
        "token": token,
        "pr_entity": pr_entity,
        "branch_entity": branch_entity,
        "commit_entity": commit_entity,
        "pr_link": pr_link,
        "branch_link": branch_link,
        "commit_link": commit_link,
    }


def _v1_base(env):
    return (
        f"/api/v1/workspaces/{env['workspace'].slug}/projects/{env['project'].id}"
        f"/work-items/{env['issue'].id}/development"
    )


# ---------------------------------------------------------------------------
# F8.1: Public REST API endpoints
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestPublicDevelopmentAPI:
    def test_requires_api_key(self, client, k1_env):
        resp = client.get(f"{_v1_base(k1_env)}/")
        assert resp.status_code == 401

    def test_rejects_non_member_and_unknown_work_item(self, client, k1_env):
        outsider = User.objects.create(username="outsider", email="outsider@plane.example.test")
        outsider_token = APIToken.objects.create(user=outsider, label="outsider")
        resp = client.get(f"{_v1_base(k1_env)}/", HTTP_X_API_KEY=outsider_token.token)
        assert resp.status_code == 403

        # Workspace member who is not a project member (non-admin) -> 403
        ws_only = User.objects.create(username="wsonly", email="wsonly@plane.example.test")
        WorkspaceMember.objects.create(workspace=k1_env["workspace"], member=ws_only, role=15)
        ws_only_token = APIToken.objects.create(user=ws_only, workspace=k1_env["workspace"], label="wsonly")
        resp = client.get(f"{_v1_base(k1_env)}/", HTTP_X_API_KEY=ws_only_token.token)
        assert resp.status_code == 403

        # Unknown work item -> 404
        missing_url = (
            f"/api/v1/workspaces/{k1_env['workspace'].slug}/projects/{k1_env['project'].id}"
            f"/work-items/{uuid.uuid4()}/development/"
        )
        resp = client.get(missing_url, HTTP_X_API_KEY=k1_env["token"].token)
        assert resp.status_code == 404

    def test_get_development_returns_prs_branches_and_commits(self, client, k1_env):
        # Deleted branch should be excluded
        deleted_branch = ExternalEntity.objects.create(
            workspace=k1_env["workspace"],
            provider=Provider.GITHUB,
            repository=k1_env["repository"],
            kind=EntityKind.BRANCH,
            external_id="old-branch",
            state="deleted",
        )
        WorkItemExternalLink.objects.create(
            issue=k1_env["issue"], entity=deleted_branch, link_type=LinkType.CLOSES, source=LinkSource.BRANCH
        )

        resp = client.get(f"{_v1_base(k1_env)}/", HTTP_X_API_KEY=k1_env["token"].token)
        assert resp.status_code == 200
        body = resp.json()
        assert body["enabled"] is True
        assert body["identifier"] == f"SBX-{k1_env['issue'].sequence_id}"
        assert len(body["pull_requests"]) == 1
        pr = body["pull_requests"][0]
        assert pr["number"] == 42
        assert pr["repository"] == "acme/web"
        assert pr["state"] == "open"
        assert pr["head_ref"] == "octo/sbx-1-add-public-api"
        assert pr["base_ref"] == "main"
        assert pr["additions"] == 25
        assert pr["deletions"] == 4
        assert pr["reviews"] == {"reviewer1": {"state": "APPROVED"}}
        assert pr["checks"]["state"] == "success"
        assert pr["link_type"] == "closes"

        assert len(body["branches"]) == 1
        assert body["branches"][0]["name"] == "octo/sbx-1-add-public-api"

        assert len(body["commits"]) == 1
        assert body["commits"][0]["sha"] == "abcdef1234567890"

    def test_post_link_pr_by_url_and_by_repo_number_and_delete(self, client, k1_env):
        gh = MagicMock()
        gh.get.return_value = pr_payload(number=99, title="Fix edge case")["pull_request"]
        gh.post.return_value = {"id": 500}

        with patch("plane.integrations.api.public.GitHubClient.for_installation", return_value=gh):
            # Link by URL
            resp = client.post(
                f"{_v1_base(k1_env)}/links/",
                data=json.dumps({"url": "https://github.com/acme/web/pull/99"}),
                content_type="application/json",
                HTTP_X_API_KEY=k1_env["token"].token,
            )
            assert resp.status_code == 201
            created = resp.json()
            assert created["link_type"] == "closes"
            assert created["entity"]["number"] == 99

            # Link by repository + number
            gh.get.return_value = pr_payload(number=100, title="Second PR")["pull_request"]
            resp2 = client.post(
                f"{_v1_base(k1_env)}/links/",
                data=json.dumps({"repository": "acme/web", "number": 100, "link_type": "contributes"}),
                content_type="application/json",
                HTTP_X_API_KEY=k1_env["token"].token,
            )
            assert resp2.status_code == 201
            created2 = resp2.json()
            assert created2["link_type"] == "contributes"
            assert created2["entity"]["number"] == 100

            # Delete link
            del_resp = client.delete(
                f"{_v1_base(k1_env)}/links/{created2['id']}/",
                HTTP_X_API_KEY=k1_env["token"].token,
            )
            assert del_resp.status_code == 204
            assert WorkItemExternalLink.objects.get(pk=created2["id"]).is_skipped is True

            # Deleting non-existent link returns 404
            missing_del = client.delete(
                f"{_v1_base(k1_env)}/links/{uuid.uuid4()}/",
                HTTP_X_API_KEY=k1_env["token"].token,
            )
            assert missing_del.status_code == 404

    def test_post_link_branch_and_validation_errors(self, client, k1_env):
        resp = client.post(
            f"{_v1_base(k1_env)}/links/",
            data=json.dumps({"repository": "acme/web", "branch": "feat/sbx-1-extra", "link_type": "relates"}),
            content_type="application/json",
            HTTP_X_API_KEY=k1_env["token"].token,
        )
        assert resp.status_code == 201
        assert resp.json()["entity"]["kind"] == "branch"
        assert resp.json()["entity"]["external_id"] == "feat/sbx-1-extra"

        # Invalid link_type
        bad = client.post(
            f"{_v1_base(k1_env)}/links/",
            data=json.dumps({"url": "https://github.com/acme/web/pull/99", "link_type": "invalid"}),
            content_type="application/json",
            HTTP_X_API_KEY=k1_env["token"].token,
        )
        assert bad.status_code == 400

        # Guest cannot link
        guest = User.objects.create(username="guest", email="guest@plane.example.test")
        WorkspaceMember.objects.create(workspace=k1_env["workspace"], member=guest, role=5)
        ProjectMember.objects.create(project=k1_env["project"], member=guest, role=5)
        guest_token = APIToken.objects.create(user=guest, workspace=k1_env["workspace"], label="guest")
        forbidden_resp = client.post(
            f"{_v1_base(k1_env)}/links/",
            data=json.dumps({"repository": "acme/web", "branch": "feat/nope"}),
            content_type="application/json",
            HTTP_X_API_KEY=guest_token.token,
        )
        assert forbidden_resp.status_code == 403

    def test_get_branch_name(self, client, k1_env):
        update_settings(k1_env["workspace"].id, {"branch_name_format": "feat/{identifier}-{title}"})
        resp = client.get(f"{_v1_base(k1_env)}/branch-name/", HTTP_X_API_KEY=k1_env["token"].token)
        assert resp.status_code == 200
        body = resp.json()
        assert body["template"] == "feat/{identifier}-{title}"
        assert body["branch_name"].startswith(f"feat/sbx-{k1_env['issue'].sequence_id}-")
        assert body["identifier"] == f"SBX-{k1_env['issue'].sequence_id}"


# ---------------------------------------------------------------------------
# F8.2: MCP Tools & JSON-RPC Server
# ---------------------------------------------------------------------------


class TestMCPTools:
    def _stub_client(self, responder):
        calls = []

        def transport(method, url, headers, body, timeout):
            calls.append((method, url, headers, json.loads(body.decode()) if body else None))
            return responder(method, url, headers, body)

        api = PlaneDevelopmentClient(
            host_url="https://plane.example.test",
            api_key="plane_api_test123",
            transport=transport,
        )
        return api, calls

    def test_client_and_tool_dispatch(self):
        def responder(method, url, headers, body):
            assert headers["X-API-Key"] == "plane_api_test123"
            if url.endswith("/development/"):
                return 200, json.dumps({"pull_requests": [{"number": 42}], "branches": [], "commits": []}).encode()
            if url.endswith("/development/links/"):
                return 201, json.dumps({"id": "link-1", "link_type": "closes"}).encode()
            if url.endswith("/development/branch-name/"):
                return 200, json.dumps({"branch_name": "me/sbx-1-test", "template": "{username}/{identifier}"}).encode()
            return 404, json.dumps({"error": "Not found"}).encode()

        api, calls = self._stub_client(responder)

        res1 = call_tool(
            "list_development_items",
            {"workspace_slug": "acme", "project_id": "p1", "work_item_id": "w1"},
            client=api,
        )
        assert res1["pull_requests"][0]["number"] == 42

        res2 = call_tool(
            "link_pr",
            {
                "workspace_slug": "acme",
                "project_id": "p1",
                "work_item_id": "w1",
                "repository": "acme/web",
                "number": 42,
                "link_type": "closes",
            },
            client=api,
        )
        assert res2["id"] == "link-1"
        assert calls[1][0] == "POST"
        assert calls[1][3] == {"link_type": "closes", "repository": "acme/web", "number": 42}

        res3 = call_tool(
            "get_branch_name",
            {"workspace_slug": "acme", "project_id": "p1", "work_item_id": "w1"},
            client=api,
        )
        assert res3["branch_name"] == "me/sbx-1-test"

    def test_mcp_jsonrpc_server_and_error_handling(self):
        def responder(method, url, headers, body):
            if "fail" in url:
                return 403, json.dumps({"error": "Forbidden"}).encode()
            return 200, json.dumps({"branch_name": "me/sbx-1-demo", "template": "{username}/{identifier}"}).encode()

        api, _ = self._stub_client(responder)
        server = MCPServer(client=api)

        init = server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        assert init["result"]["serverInfo"]["name"] == "plane-development-mcp"

        assert server.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None

        listed = server.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tool_names = [t["name"] for t in listed["result"]["tools"]]
        assert tool_names[:3] == ["list_development_items", "link_pr", "get_branch_name"]
        assert set(tool_names) == {t["name"] for t in TOOL_DEFINITIONS}

        ok = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "get_branch_name",
                    "arguments": {"workspace_slug": "acme", "project_id": "p1", "work_item_id": "w1"},
                },
            }
        )
        assert ok["result"]["isError"] is False
        assert json.loads(ok["result"]["content"][0]["text"])["branch_name"] == "me/sbx-1-demo"

        api_err = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "get_branch_name",
                    "arguments": {"workspace_slug": "fail", "project_id": "p1", "work_item_id": "w1"},
                },
            }
        )
        assert api_err["result"]["isError"] is True
        assert "Forbidden" in api_err["result"]["content"][0]["text"]

        val_err = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "link_pr",
                    "arguments": {"workspace_slug": "acme", "project_id": "p1", "work_item_id": "w1"},
                },
            }
        )
        assert val_err["result"]["isError"] is True

        unknown = server.handle_message({"jsonrpc": "2.0", "id": 6, "method": "unknown/method"})
        assert unknown["error"]["code"] == -32601

        # Stdio loop round-trip
        stdin = io.StringIO(json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping"}) + "\n")
        stdout = io.StringIO()
        server.serve_stdio(stdin=stdin, stdout=stdout)
        assert json.loads(stdout.getvalue().strip()) == {"jsonrpc": "2.0", "id": 7, "result": {}}

    def test_client_missing_config_and_fastmcp_registration(self):
        unconfigured = PlaneDevelopmentClient(host_url="", api_key="")
        with pytest.raises(PlaneAPIError):
            unconfigured.get_branch_name("acme", "p1", "w1")

        registered = {}

        class FakeFastMCP:
            def tool(self, name=None, description=None):
                def decorator(fn):
                    registered[name or fn.__name__] = fn
                    return fn

                return decorator

        api, _ = self._stub_client(lambda *a: (200, json.dumps({"branch_name": "x/sbx-1"}).encode()))
        register_with_fastmcp(FakeFastMCP(), client=api)
        assert set(registered) == {t["name"] for t in TOOL_DEFINITIONS}
        assert registered["get_branch_name"]("acme", "p1", "w1")["branch_name"] == "x/sbx-1"


# ---------------------------------------------------------------------------
# F8.4: Read-only PR Diff Viewer API
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestPullRequestDiffAPI:
    def _issue_diff_url(self, env):
        return (
            f"/api/integrations/workspaces/{env['workspace'].slug}/projects/{env['project'].id}"
            f"/issues/{env['issue'].id}/development/prs/{env['pr_entity'].id}/diff/"
        )

    def _ws_diff_url(self, env):
        return f"/api/integrations/workspaces/{env['workspace'].slug}/github/pull-requests/{env['pr_entity'].id}/diff/"

    def test_returns_diff_with_binary_renamed_and_truncated_files(self, client, k1_env):
        client.force_login(k1_env["user"])
        huge_patch = "+" + ("a" * (MAX_PATCH_CHARS + 50))
        gh_files = [
            {
                "filename": "src/api.py",
                "status": "modified",
                "additions": 3,
                "deletions": 1,
                "changes": 4,
                "patch": "@@ -1,2 +1,4 @@\n-old\n+new\n",
                "blob_url": "https://github.com/acme/web/blob/abc/src/api.py",
            },
            {
                "filename": "assets/logo.png",
                "status": "added",
                "additions": 0,
                "deletions": 0,
                "changes": 0,
                "patch": None,
            },
            {
                "filename": "dist/bundle.js",
                "status": "modified",
                "additions": 5000,
                "deletions": 100,
                "changes": 5100,
                "patch": None,
            },
            {
                "filename": "src/new_name.py",
                "previous_filename": "src/old_name.py",
                "status": "renamed",
                "additions": 1,
                "deletions": 1,
                "changes": 2,
                "patch": huge_patch,
            },
        ]
        gh = MagicMock()
        gh.get.return_value = gh_files

        with patch("plane.integrations.api.diff.GitHubClient.for_installation", return_value=gh):
            resp = client.get(f"{self._issue_diff_url(k1_env)}?page=1&per_page=250")

        assert resp.status_code == 200
        # per_page must be capped at 100
        gh.get.assert_called_once_with("/repos/acme/web/pulls/42/files", params={"page": 1, "per_page": 100})
        body = resp.json()
        assert body["pull_request"]["number"] == 42
        assert body["pull_request"]["repo"] == "acme/web"
        assert body["pull_request"]["head_ref"] == "octo/sbx-1-add-public-api"
        assert body["pull_request"]["base_ref"] == "main"
        assert body["per_page"] == 100
        assert len(body["files"]) == 4

        f_mod, f_bin, f_large, f_huge = body["files"]
        assert f_mod["is_binary"] is False and f_mod["truncated"] is False
        assert f_bin["is_binary"] is True and f_bin["truncated"] is False
        assert f_large["is_binary"] is False and f_large["truncated"] is True
        assert f_huge["previous_filename"] == "src/old_name.py"
        assert f_huge["truncated"] is True and len(f_huge["patch"]) == MAX_PATCH_CHARS

    def test_code_access_disabled_or_missing_returns_403_code(self, client, k1_env):
        client.force_login(k1_env["user"])

        # 1) Disabled via workspace preference
        update_settings(k1_env["workspace"].id, {"code_access_enabled": False})
        resp = client.get(self._issue_diff_url(k1_env))
        assert resp.status_code == 403
        assert resp.json()["code"] == "code_access_required"

        # Re-enable preference, remove contents permission on installation
        update_settings(k1_env["workspace"].id, {"code_access_enabled": True})
        k1_env["installation"].permissions = {"pull_requests": "write"}
        k1_env["installation"].save(update_fields=["permissions"])
        resp2 = client.get(self._issue_diff_url(k1_env))
        assert resp2.status_code == 403
        assert resp2.json()["code"] == "code_access_required"

        # Restore permissions, simulate GitHub 403 and 404
        k1_env["installation"].permissions = {"pull_requests": "write", "contents": "read"}
        k1_env["installation"].save(update_fields=["permissions"])
        gh = MagicMock()
        gh.get.side_effect = GitHubRequestError("Resource not accessible by integration", status=403)
        with patch("plane.integrations.api.diff.GitHubClient.for_installation", return_value=gh):
            resp3 = client.get(self._issue_diff_url(k1_env))
        assert resp3.status_code == 403
        assert resp3.json()["code"] == "code_access_required"

        gh.get.side_effect = GitHubNotFound("Not Found", status=404)
        with patch("plane.integrations.api.diff.GitHubClient.for_installation", return_value=gh):
            resp4 = client.get(self._issue_diff_url(k1_env))
        assert resp4.status_code == 403
        assert resp4.json()["code"] == "code_access_required"

    def test_workspace_diff_endpoint_and_permissions(self, client, k1_env):
        # Non-member cannot access
        outsider = User.objects.create(username="diffout", email="diffout@plane.example.test")
        client.force_login(outsider)
        assert client.get(self._issue_diff_url(k1_env)).status_code == 403
        assert client.get(self._ws_diff_url(k1_env)).status_code == 403

        # Workspace member can access workspace-level PR diff endpoint
        client.force_login(k1_env["user"])
        gh = MagicMock()
        gh.get.return_value = [
            {
                "filename": "README.md",
                "status": "modified",
                "additions": 1,
                "deletions": 0,
                "changes": 1,
                "patch": "+hi",
            }
        ]
        with patch("plane.integrations.api.diff.GitHubClient.for_installation", return_value=gh):
            resp = client.get(self._ws_diff_url(k1_env))
        assert resp.status_code == 200
        assert resp.json()["files"][0]["filename"] == "README.md"

        # PR belonging to another workspace -> 404
        other_ws = Workspace.objects.create(name="Other", slug="other-ws", owner=k1_env["user"])
        WorkspaceMember.objects.create(workspace=other_ws, member=k1_env["user"], role=20)
        other_resp = client.get(
            f"/api/integrations/workspaces/{other_ws.slug}/github/pull-requests/{k1_env['pr_entity'].id}/diff/"
        )
        assert other_resp.status_code == 404
