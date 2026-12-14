# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""AGENT_PLAN B3: start_work starts, assigns, creates the branch and draft PR, and is idempotent."""

from unittest.mock import MagicMock, patch

import pytest

from plane.db.models import APIToken, IssueAssignee, ProjectMember, User, WorkspaceMember
from plane.integrations.agents.start import StartWorkError, start_work
from plane.integrations.constants import EntityKind
from plane.integrations.github.app_setup import set_enabled
from plane.integrations.github.errors import GitHubNotFound, GitHubRequestError
from plane.integrations.models import IntegrationRepository, WorkItemExternalLink

from .test_linking import pr_payload, setup  # noqa: F401 - fixture


@pytest.fixture(autouse=True)
def quiet(db):
    set_enabled(True)
    with patch("plane.bgtasks.issue_activities_task.issue_activity.delay"):
        yield


class FakeGitHub:
    """Patches the GitHub calls start_work makes; remembers created branches."""

    def __init__(self):
        self.branches = set()
        self.client = MagicMock()
        self.client.get.side_effect = self.get
        self.create_branch = MagicMock(side_effect=lambda client, repo, name, base: self.branches.add(name))
        self.create_draft = MagicMock(side_effect=self.draft)

    def get(self, path, **kwargs):
        if "/git/ref/heads/" in path:
            if path.rsplit("/git/ref/heads/", 1)[1] in self.branches:
                return {"object": {"sha": "abc"}}
            raise GitHubNotFound("Not Found", status=404)
        if path.endswith("/pulls"):
            return []
        raise AssertionError(path)

    def draft(self, client, repo, branch, base, title, body):
        payload = pr_payload(number=7, title=title, body=body, branch=branch, draft=True)["pull_request"]
        return payload

    def __enter__(self):
        self._patches = [
            patch("plane.integrations.agents.start.GitHubClient.for_installation", return_value=self.client),
            patch("plane.integrations.agents.start.create_branch", self.create_branch),
            patch("plane.integrations.agents.start.create_draft_pull_request", self.create_draft),
        ]
        for item in self._patches:
            item.start()
        return self

    def __exit__(self, *exc):
        for item in self._patches:
            item.stop()


@pytest.mark.django_db
class TestStartWork:
    def test_branch_name_only(self, setup, create_user):  # noqa: F811
        issue = setup["issues"][0]
        result = start_work(issue, create_user, create_branch_on_github=False)
        assert "sbx-1-item-1" in result["branch_name"]
        assert (result["started"], result["assigned"]) == (True, True)
        assert result["work_item"]["state"] == "In Progress" and result["branch"] is None
        assert IssueAssignee.objects.filter(issue=issue, assignee=create_user).exists()
        assert result["next_steps"][0] == f"git switch -c {result['branch_name']}"

    def test_ambiguous_repository_lists_choices(self, setup, create_user):  # noqa: F811
        IntegrationRepository.objects.create(
            installation=setup["installation"],
            workspace=setup["installation"].workspace,
            external_repo_id=2,
            full_name="acme/api",
            default_branch="develop",
        )
        result = start_work(setup["issues"][0], create_user)
        assert result["repository"] is None
        assert [repo["full_name"] for repo in result["repositories"]] == ["acme/api", "acme/web"]
        with pytest.raises(StartWorkError, match="Choose one of: acme/api, acme/web"):
            start_work(setup["issues"][0], create_user, draft_pr=True)
        with pytest.raises(StartWorkError, match="acme/nope isn't connected"):
            start_work(setup["issues"][0], create_user, repository="acme/nope")

    def test_creates_branch_and_draft_pr_idempotently(self, setup, create_user):  # noqa: F811
        issue = setup["issues"][0]
        with FakeGitHub() as github:
            first = start_work(issue, create_user, draft_pr=True)
            second = start_work(issue, create_user, draft_pr=True)

        assert first["repository"] == "acme/web" and first["base_branch"] == "main"
        assert first["branch"]["created"] is True and second["branch"]["created"] is False
        assert first["pull_request"]["created"] is True and second["pull_request"]["created"] is False
        assert first["pull_request"]["number"] == second["pull_request"]["number"] == 7
        assert first["pull_request"]["draft"] is True
        assert first["branch_name"] == second["branch_name"]
        assert (second["started"], second["assigned"]) == (False, False)
        assert github.create_branch.call_count == 1 and github.create_draft.call_count == 1
        _client, repo, branch, base = github.create_draft.call_args.args
        assert (repo, branch, base) == ("acme/web", first["branch_name"], "main")
        assert github.create_draft.call_args.kwargs["body"] == "Plane: closes SBX-1"

        pr_link = WorkItemExternalLink.objects.get(entity__kind=EntityKind.PULL_REQUEST)
        assert (pr_link.issue_id, pr_link.link_type) == (issue.id, "closes")
        branch_link = WorkItemExternalLink.objects.get(entity__kind=EntityKind.BRANCH)
        assert (branch_link.issue_id, branch_link.source) == (issue.id, "branch")
        assert WorkItemExternalLink.objects.count() == 2

    def test_open_pr_on_github_is_reused(self, setup, create_user):  # noqa: F811
        with FakeGitHub() as github:
            github.client.get.side_effect = lambda path, **kw: (
                [pr_payload(number=9, branch="x", body="")["pull_request"]]
                if path.endswith("/pulls")
                else {"object": {"sha": "abc"}}
            )
            result = start_work(setup["issues"][0], create_user, branch="x", draft_pr=True)
        assert result["branch_name"] == "x-sbx-1"  # the ID is added so the branch links
        assert result["pull_request"] == {
            "number": 9,
            "url": "https://github.com/acme/web/pull/9",
            "state": "open",
            "draft": False,
            "created": False,
        }
        assert github.create_draft.call_count == 0

    def test_start_and_assign_can_be_turned_off(self, setup, create_user):  # noqa: F811
        result = start_work(setup["issues"][1], create_user, create_branch_on_github=False, start=False, assign=False)
        assert (result["started"], result["assigned"]) == (False, False)
        assert result["work_item"]["state"] == "Todo"


@pytest.mark.django_db
class TestStartEndpoint:
    def url(self, workspace, ident="SBX-1"):
        return f"/api/v1/workspaces/{workspace.slug}/work-items/{ident}/development/start/"

    def test_endpoint(self, client, setup, workspace, create_user):  # noqa: F811
        token = APIToken.objects.create(user=create_user, workspace=workspace, label="agent")
        with FakeGitHub():
            response = client.post(
                self.url(workspace, "sbx-1"),
                {"repository": "acme/web", "create_branch": True},
                content_type="application/json",
                HTTP_X_API_KEY=token.token,
            )
        assert response.status_code == 200, response.content
        body = response.json()
        assert body["branch"]["created"] is True and body["work_item"]["identifier"] == "SBX-1"

    def test_github_error_is_actionable(self, client, setup, workspace, create_user):  # noqa: F811
        token = APIToken.objects.create(user=create_user, workspace=workspace, label="agent")
        with FakeGitHub() as github:
            github.create_branch.side_effect = GitHubRequestError("Resource not accessible", status=403)
            response = client.post(self.url(workspace), {}, content_type="application/json", HTTP_X_API_KEY=token.token)
        assert response.status_code == 502 and "write access" in response.json()["error"]

    def test_guest_cannot_start(self, client, setup, workspace):  # noqa: F811
        guest = User.objects.create(username="guest", email="guest@plane.example.test")
        WorkspaceMember.objects.create(workspace=workspace, member=guest, role=5)
        ProjectMember.objects.create(project=setup["project"], member=guest, role=5)
        token = APIToken.objects.create(user=guest, label="guest")
        response = client.post(self.url(workspace), {}, content_type="application/json", HTTP_X_API_KEY=token.token)
        assert response.status_code == 403
        response = client.post(
            self.url(workspace, "SBX-40"), {}, content_type="application/json", HTTP_X_API_KEY=token.token
        )
        assert response.status_code == 404
