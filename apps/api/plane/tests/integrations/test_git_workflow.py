# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""E1: branch names, branch/draft PR creation and autolinks."""

from unittest.mock import MagicMock, patch

import pytest

from plane.db.models import Issue, IssueAssignee, Project
from plane.integrations.github import app_setup
from plane.integrations.github.errors import GitHubRequestError
from plane.integrations.github.git_workflow import (
    branch_name,
    create_branch,
    create_draft_pull_request,
    sanitize_ref,
    sync_autolinks,
)
from plane.integrations.models import IntegrationUserAccount
from plane.integrations.preferences import update_settings

from .test_linking import setup  # noqa: F401 - fixture


@pytest.fixture(autouse=True)
def quiet(settings):
    settings.WEB_URL = "https://plane.example.test"
    with patch("plane.bgtasks.issue_activities_task.issue_activity.delay"):
        yield


@pytest.mark.unit
@pytest.mark.parametrize(
    "raw,expected",
    [
        ("ray/sbx-1-fix login", "ray/sbx-1-fix-login"),
        ("a..b~c^d:e?f*g[h", "a.b-c-d-e-f-g-h"),
        ("/lead/.hidden/x.lock/", "lead/hidden/x"),
        ("weird@{ref}", "weird-ref}"),
        ("", "branch"),
    ],
)
def test_sanitize_ref(raw, expected):
    assert sanitize_ref(raw) == expected


@pytest.mark.django_db
class TestBranchNames:
    def test_default_format_uses_github_login_when_connected(self, setup, create_user):  # noqa: F811
        issue = setup["issues"][0]
        Issue.objects.filter(pk=issue.pk).update(name="Fix the login redirect loop on Safari & Chrome!")
        issue.refresh_from_db()
        assert branch_name(issue, create_user).endswith("/sbx-1-fix-the-login-redirect-loop-on-safari")
        IntegrationUserAccount.objects.create(user=create_user, external_user_id=1, login="Octo-Cat")
        assert branch_name(issue, create_user) == "octo-cat/sbx-1-fix-the-login-redirect-loop-on-safari"

    def test_workspace_template_and_personal_override(self, setup, create_user, session_client, workspace):  # noqa: F811
        issue = setup["issues"][0]
        update_settings(workspace.id, {"branch_name_format": "feature/{IDENTIFIER}"})
        assert branch_name(issue, create_user) == "feature/SBX-1"
        url = f"/api/integrations/workspaces/{workspace.slug}/github/my-preferences/"
        session_client.patch(url, {"branch_name_format": "{project}/{number}"}, format="json")
        # A template without the ID still gets it, so the branch links.
        assert branch_name(issue, create_user) == "sbx/1-sbx-1"
        assert session_client.get(url).json() == {"branch_name_format": "{project}/{number}"}

    def test_copy_can_start_and_assign(self, setup, create_user, session_client, workspace):  # noqa: F811
        from plane.db.models import State

        issue = setup["issues"][0]
        url = (
            f"/api/integrations/workspaces/{workspace.slug}/projects/{issue.project_id}"
            f"/issues/{issue.id}/github/branch-copied/"
        )
        assert session_client.post(url).json() == {"started": False, "assigned": False}
        update_settings(workspace.id, {"start_on_branch_copy": True, "assign_on_branch_copy": True})
        assert session_client.post(url).json() == {"started": True, "assigned": True}
        issue.refresh_from_db()
        assert issue.state == State.objects.get(project=issue.project, group="started")
        assert IssueAssignee.objects.filter(issue=issue, assignee=create_user).exists()


@pytest.mark.unit
class TestBranchCreation:
    def test_create_branch_tolerates_existing(self):
        client = MagicMock()
        client.get.return_value = {"object": {"sha": "base"}}
        client.post.side_effect = GitHubRequestError("Reference already exists", status=422)
        assert create_branch(client, "acme/web", "x", "main") == {"sha": "base", "name": "x"}

    def test_draft_pr_adds_an_empty_commit_when_needed(self):
        client = MagicMock()
        refs = {"/repos/acme/web/git/ref/heads/x": "base", "/repos/acme/web/git/ref/heads/main": "base"}

        def get(path):
            if path in refs:
                return {"object": {"sha": refs[path]}}
            return {"tree": {"sha": "tree"}}

        client.get.side_effect = get
        client.post.side_effect = [{"sha": "empty"}, {"html_url": "https://github.com/acme/web/pull/9"}]
        pr = create_draft_pull_request(client, "acme/web", "x", "main", "SBX-1 Fix", "Closes SBX-1")
        assert pr["html_url"].endswith("/pull/9")
        commit_call, pr_call = client.post.call_args_list
        assert commit_call.kwargs["json"] == {"message": "Start SBX-1 Fix", "tree": "tree", "parents": ["base"]}
        assert pr_call.kwargs["json"]["draft"] is True and pr_call.kwargs["json"]["body"] == "Closes SBX-1"
        client.patch.assert_called_once_with("/repos/acme/web/git/refs/heads/x", json={"sha": "empty", "force": False})


@pytest.mark.django_db
class TestCreateBranchEndpoint:
    def test_creates_branch_and_draft_pr(self, setup, session_client, workspace):  # noqa: F811
        issue = setup["issues"][0]
        url = (
            f"/api/integrations/workspaces/{workspace.slug}/projects/{issue.project_id}"
            f"/issues/{issue.id}/github/create-branch/"
        )
        with (
            patch("plane.integrations.api.development.create_branch") as create,
            patch(
                "plane.integrations.api.development.create_draft_pull_request",
                return_value={"html_url": "https://github.com/acme/web/pull/3"},
            ),
            patch("plane.integrations.api.development.GitHubClient.for_installation"),
        ):
            response = session_client.post(
                url, {"repository_id": str(setup["repository"].id), "draft_pr": True}, format="json"
            )
        assert response.status_code == 201
        body = response.json()
        assert body["branch"].endswith("sbx-1-item-1")
        assert body["branch_url"] == f"https://github.com/acme/web/tree/{body['branch']}"
        assert body["pull_request_url"].endswith("/pull/3")
        assert create.call_args.args[1:] == ("acme/web", body["branch"], "main")

    def test_permission_hint_on_403(self, setup, session_client, workspace):  # noqa: F811
        issue = setup["issues"][0]
        url = (
            f"/api/integrations/workspaces/{workspace.slug}/projects/{issue.project_id}"
            f"/issues/{issue.id}/github/create-branch/"
        )
        with (
            patch(
                "plane.integrations.api.development.create_branch",
                side_effect=GitHubRequestError("Resource not accessible", status=403),
            ),
            patch("plane.integrations.api.development.GitHubClient.for_installation"),
        ):
            response = session_client.post(url, {"repository_id": str(setup["repository"].id)}, format="json")
        assert response.status_code == 502 and "write access" in response.json()["error"]


@pytest.mark.django_db
class TestAutolinks:
    def test_sync_creates_updates_and_removes(self, setup, workspace):  # noqa: F811
        Project.objects.create(name="Web", identifier="WEB", workspace=workspace)
        base = "https://plane.example.test/test-workspace/browse/"
        client = MagicMock()
        client.get.return_value = [
            {"id": 1, "key_prefix": "SBX-", "url_template": f"{base}SBX-<num>/"},  # already correct
            {"id": 2, "key_prefix": "OLD-", "url_template": f"{base}OLD-<num>/"},  # project gone
            {"id": 3, "key_prefix": "JIRA-", "url_template": "https://jira.example/browse/JIRA-<num>"},  # not ours
        ]
        result = sync_autolinks(setup["installation"], client)
        assert result == {"created": 1, "removed": 1}
        client.post.assert_called_once_with(
            "/repos/acme/web/autolinks",
            json={"key_prefix": "WEB-", "url_template": f"{base}WEB-<num>/", "is_alphanumeric": False},
        )
        client.delete.assert_called_once_with("/repos/acme/web/autolinks/2")

    def test_manifest_permissions_are_opt_in(self):
        assert app_setup.build_manifest("x")["default_permissions"]["contents"] == "read"
        assert app_setup.build_manifest("x", allow_branches=True)["default_permissions"]["contents"] == "write"
