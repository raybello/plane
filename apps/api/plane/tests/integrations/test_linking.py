# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""PR-3: PR/branch webhooks -> entities, links, auto-assign, activity, linkback comment, development API."""

from unittest.mock import MagicMock, patch

import pytest

from plane.db.models import Issue, IssueActivity, IssueAssignee, Project, ProjectMember, State, User, WorkspaceMember
from plane.integrations.constants import EntityKind, Provider
from plane.integrations.events.registry import EventContext, dispatch
from plane.integrations.github.errors import GitHubNotFound
from plane.integrations.models import (
    ExternalEntity,
    IntegrationInstallation,
    IntegrationRepository,
    IntegrationUserAccount,
    WorkItemExternalLink,
)
from plane.integrations.preferences import update_settings
from plane.integrations.bot import get_or_create_github_bot

BASE = "https://plane.example.test"


@pytest.fixture(autouse=True)
def web_url(settings):
    settings.WEB_URL = BASE


@pytest.fixture
def github_client():
    """Stand-in for the installation client used for linkback comments."""
    client = MagicMock()
    client.post.return_value = {"id": 9001}
    with (
        patch("plane.integrations.github.pull_requests.GitHubClient.for_installation", return_value=client),
        patch("plane.integrations.api.development.GitHubClient.for_installation", return_value=client),
    ):
        yield client


@pytest.fixture
def setup(workspace, create_user):
    project = Project.objects.create(name="Sandbox", identifier="SBX", workspace=workspace, created_by=create_user)
    ProjectMember.objects.create(project=project, member=create_user, role=20)
    todo = State.objects.create(name="Todo", project=project, group="unstarted")
    State.objects.create(name="In Progress", project=project, group="started")
    issues = [Issue.objects.create(name=f"Item {n}", project=project, state=todo) for n in range(1, 5)]
    installation = IntegrationInstallation.objects.create(
        workspace=workspace,
        external_installation_id=77,
        account_id=500,
        account_login="acme",
        bot_user=get_or_create_github_bot(workspace),
    )
    repository = IntegrationRepository.objects.create(
        installation=installation,
        workspace=workspace,
        external_repo_id=1,
        full_name="acme/web",
        html_url="https://github.com/acme/web",
        default_branch="main",
    )
    return {"project": project, "issues": issues, "installation": installation, "repository": repository}


def pr_payload(action="opened", *, number=12, title="Improve login", body="", branch="feature", user_id=321, **extra):
    pr = {
        "id": 1000 + number,
        "node_id": f"PR_{number}",
        "number": number,
        "title": title,
        "body": body,
        "state": "open",
        "draft": False,
        "merged": False,
        "html_url": f"https://github.com/acme/web/pull/{number}",
        "user": {"login": "octo", "id": user_id, "avatar_url": ""},
        "head": {"ref": branch, "sha": "abc123"},
        "base": {"ref": "main"},
        "updated_at": extra.pop("updated_at", "2026-12-10T10:00:00Z"),
        "additions": 10,
        "deletions": 2,
        **extra,
    }
    return {
        "action": action,
        "pull_request": pr,
        "repository": {"id": 1, "full_name": "acme/web"},
        "installation": {"id": 77},
    }


def run(setup, event, payload):
    ctx = EventContext(
        delivery=None,
        provider=Provider.GITHUB,
        host="github.com",
        event=event,
        action=payload.get("action", ""),
        payload=payload,
        installation=setup["installation"],
    )
    assert dispatch(ctx)
    return ctx


def linked_keys(issue_ids=None):
    links = WorkItemExternalLink.objects.filter(is_skipped=False).select_related("issue__project")
    return sorted(f"{link.issue.project.identifier}-{link.issue.sequence_id}:{link.link_type}" for link in links)


@pytest.mark.django_db
class TestPullRequestLinking:
    def test_opened_pr_links_from_branch_title_and_body(self, setup, github_client):
        run(setup, "pull_request", pr_payload(branch="ray/sbx-1-login", title="SBX-2 login", body="refs SBX-3"))

        entity = ExternalEntity.objects.get(kind=EntityKind.PULL_REQUEST)
        assert (entity.number, entity.state, entity.data["head_ref"]) == (12, "open", "ray/sbx-1-login")
        assert linked_keys() == ["SBX-1:closes", "SBX-2:closes", "SBX-3:contributes"]

        activity = IssueActivity.objects.filter(field="github", verb="linked", issue=setup["issues"][0]).get()
        assert activity.comment == "linked pull request #12 in acme/web (closes)"
        assert activity.actor == setup["installation"].bot_user

    def test_editing_the_description_relinks(self, setup, github_client):
        run(setup, "pull_request", pr_payload(body="fixes SBX-1 and SBX-2"))
        run(setup, "pull_request", pr_payload("edited", body="fixes SBX-2", updated_at="2026-12-10T11:00:00Z"))
        assert linked_keys() == ["SBX-2:closes"]
        assert IssueActivity.objects.filter(field="github", verb="unlinked", issue=setup["issues"][0]).exists()

    def test_skip_keeps_link_off_until_removed(self, setup, github_client):
        run(setup, "pull_request", pr_payload(branch="sbx-1-x", body="skip SBX-1"))
        assert linked_keys() == []
        run(setup, "pull_request", pr_payload("synchronize", branch="sbx-1-x", body="skip SBX-1"))
        assert linked_keys() == []
        run(setup, "pull_request", pr_payload("edited", branch="sbx-1-x", body="", updated_at="2026-12-10T12:00:00Z"))
        assert linked_keys() == ["SBX-1:closes"]

    def test_late_older_event_is_ignored(self, setup, github_client):
        run(setup, "pull_request", pr_payload(body="fixes SBX-1", updated_at="2026-12-10T12:00:00Z"))
        run(setup, "pull_request", pr_payload("edited", body="fixes SBX-2", updated_at="2026-12-10T09:00:00Z"))
        assert linked_keys() == ["SBX-1:closes"]

    def test_merged_and_draft_states(self, setup, github_client):
        run(setup, "pull_request", pr_payload("converted_to_draft", draft=True))
        assert ExternalEntity.objects.get().state == "draft"
        run(
            setup,
            "pull_request",
            pr_payload(
                "closed",
                state="closed",
                merged=True,
                merged_at="2026-12-10T13:00:00Z",
                updated_at="2026-12-10T13:00:00Z",
            ),
        )
        assert ExternalEntity.objects.get().state == "merged"

    def test_author_is_auto_assigned_when_unassigned(self, setup, github_client, create_user):
        IntegrationUserAccount.objects.create(user=create_user, external_user_id=321, login="octo")
        with patch("plane.bgtasks.issue_activities_task.issue_activity.delay") as activity_task:
            run(setup, "pull_request", pr_payload(title="SBX-1 work"))
        issue = setup["issues"][0]
        assert list(IssueAssignee.objects.filter(issue=issue).values_list("assignee_id", flat=True)) == [create_user.id]
        assert activity_task.call_args.kwargs["type"] == "issue.activity.updated"

    def test_assigned_items_and_disabled_setting_are_left_alone(self, setup, github_client, create_user, workspace):
        other = User.objects.create(email="dev@example.test", username="dev")
        WorkspaceMember.objects.create(workspace=workspace, member=other, role=15)
        IntegrationUserAccount.objects.create(user=create_user, external_user_id=321, login="octo")
        IssueAssignee.objects.create(issue=setup["issues"][0], assignee=other, project=setup["project"])
        update_settings(workspace.id, {"auto_assign_author": False})
        run(setup, "pull_request", pr_payload(title="SBX-1 and SBX-2"))
        assert IssueAssignee.objects.filter(issue=setup["issues"][1]).count() == 0
        assert list(IssueAssignee.objects.filter(issue=setup["issues"][0]).values_list("assignee_id", flat=True)) == [
            other.id
        ]

    def test_plane_mode(self, setup, github_client, workspace):
        update_settings(workspace.id, {"magic_word_mode": "plane"})
        run(setup, "pull_request", pr_payload(title="[SBX-1] login", body="see SBX-2"))
        assert linked_keys() == ["SBX-1:closes", "SBX-2:relates"]

    def test_new_item_requests_are_recorded(self, setup, github_client):
        run(setup, "pull_request", pr_payload(body="Fixes SBX-NEW"))
        assert ExternalEntity.objects.get().data["new_item_requests"] == [["SBX", "closes"]]

    def test_unknown_repository_is_registered(self, setup, github_client):
        payload = pr_payload(title="SBX-1")
        payload["repository"] = {"id": 2, "full_name": "acme/api", "private": True}
        run(setup, "pull_request", payload)
        assert IntegrationRepository.objects.filter(full_name="acme/api").exists()
        assert linked_keys() == ["SBX-1:closes"]


@pytest.mark.django_db
class TestLinkback:
    def test_comment_created_once_then_edited(self, setup, github_client):
        run(setup, "pull_request", pr_payload(title="SBX-1 login"))
        github_client.post.assert_called_once()
        path, kwargs = github_client.post.call_args.args[0], github_client.post.call_args.kwargs
        assert path == "/repos/acme/web/issues/12/comments"
        body = kwargs["json"]["body"]
        assert (
            "[SBX-1](https://plane.example.test/test-workspace/browse/SBX-1/) Item 1 · In Progress · closes" in body
        )  # state after automation
        assert body.startswith("<!-- plane-linkback -->")

        # Same links: no GitHub call. New link: the existing comment is edited.
        run(setup, "pull_request", pr_payload("synchronize", title="SBX-1 login"))
        github_client.patch.assert_not_called()
        run(setup, "pull_request", pr_payload("edited", title="SBX-1 login", body="refs SBX-2"))
        github_client.patch.assert_called_once()
        assert github_client.patch.call_args.args[0] == "/repos/acme/web/issues/comments/9001"
        assert github_client.post.call_count == 1

    def test_no_comment_without_links_or_when_disabled(self, setup, github_client, workspace):
        run(setup, "pull_request", pr_payload(title="no refs"))
        github_client.post.assert_not_called()
        update_settings(workspace.id, {"linkback_enabled": False})
        run(setup, "pull_request", pr_payload("edited", title="SBX-1", updated_at="2026-12-10T11:00:00Z"))
        github_client.post.assert_not_called()

    def test_deleted_comment_is_recreated(self, setup, github_client):
        run(setup, "pull_request", pr_payload(title="SBX-1"))
        github_client.patch.side_effect = GitHubNotFound("gone")
        github_client.post.return_value = {"id": 9002}
        run(setup, "pull_request", pr_payload("edited", title="SBX-1", body="refs SBX-2"))
        assert ExternalEntity.objects.get().data["linkback_comment_id"] == 9002

    def test_secret_project_titles_are_hidden(self, setup, github_client):
        Project.objects.filter(pk=setup["project"].pk).update(network=0)
        run(setup, "pull_request", pr_payload(title="SBX-1"))
        body = github_client.post.call_args.kwargs["json"]["body"]
        assert "Item 1" not in body and "[SBX-1]" in body


@pytest.mark.django_db
class TestBranches:
    def test_branch_create_links_and_delete_hides(self, setup, session_client, workspace, github_client):
        payload = {
            "ref": "ray/sbx-4-cleanup",
            "ref_type": "branch",
            "repository": {"id": 1, "full_name": "acme/web"},
            "sender": {"login": "octo", "id": 321},
            "installation": {"id": 77},
        }
        run(setup, "create", payload)
        assert linked_keys() == ["SBX-4:closes"]
        issue = setup["issues"][3]
        url = (
            f"/api/integrations/workspaces/{workspace.slug}/projects/{issue.project_id}/issues/{issue.id}/development/"
        )
        with patch("plane.integrations.api.development.is_github_integration_enabled", return_value=True):
            assert [link["entity"]["kind"] for link in session_client.get(url).json()["links"]] == ["branch"]

            run(setup, "delete", {**payload, "action": ""})
            assert ExternalEntity.objects.get(kind=EntityKind.BRANCH).state == "deleted"
            assert session_client.get(url).json()["links"] == []


@pytest.mark.django_db
class TestDevelopmentApi:
    def url(self, workspace, issue, suffix=""):
        base = f"/api/integrations/workspaces/{workspace.slug}/projects/{issue.project_id}"
        return f"{base}/issues/{issue.id}/development/{suffix}"

    def test_lists_links_when_enabled(self, setup, session_client, workspace, github_client):
        run(setup, "pull_request", pr_payload(title="SBX-1"))
        with patch("plane.integrations.api.development.is_github_integration_enabled", return_value=True):
            body = session_client.get(self.url(workspace, setup["issues"][0])).json()
        assert body["enabled"] and body["can_edit"]
        link = body["links"][0]
        assert link["link_type"] == "closes"
        assert link["entity"]["repository"] == "acme/web"
        assert link["entity"]["data"]["additions"] == 10

    def test_disabled_integration_hides_panel(self, setup, session_client, workspace):
        with patch("plane.integrations.api.development.is_github_integration_enabled", return_value=False):
            assert session_client.get(self.url(workspace, setup["issues"][0])).json()["enabled"] is False

    def test_manual_link_and_unlink(self, setup, session_client, workspace, github_client):
        issue = setup["issues"][0]
        github_client.get.return_value = pr_payload(number=55, title="Unrelated title")["pull_request"]
        response = session_client.post(
            self.url(workspace, issue),
            {"url": "https://github.com/acme/web/pull/55", "link_type": "closes"},
            format="json",
        )
        assert response.status_code == 201
        link_id = response.json()["id"]
        assert linked_keys() == ["SBX-1:closes"]
        github_client.post.assert_called_once()  # linkback posted

        # A later PR event without the ID in its text keeps the manual link.
        run(
            setup,
            "pull_request",
            pr_payload("edited", number=55, title="Unrelated title", updated_at="2026-12-10T11:00:00Z"),
        )
        assert linked_keys() == ["SBX-1:closes"]

        assert session_client.delete(self.url(workspace, issue, f"{link_id}/")).status_code == 204
        assert linked_keys() == []
        # A manual unlink sticks even if the PR text mentions the item later.
        run(setup, "pull_request", pr_payload("edited", number=55, title="SBX-1", updated_at="2026-12-10T12:00:00Z"))
        assert linked_keys() == []

    def test_rejects_unknown_repository_and_bad_url(self, setup, session_client, workspace, github_client):
        issue = setup["issues"][0]
        bad = session_client.post(self.url(workspace, issue), {"url": "https://example.com/x"}, format="json")
        assert bad.status_code == 400
        other = session_client.post(
            self.url(workspace, issue), {"url": "https://github.com/other/repo/pull/1"}, format="json"
        )
        assert other.status_code == 400

    def test_settings_endpoint(self, session_client, workspace):
        url = f"/api/integrations/workspaces/{workspace.slug}/github/settings/"
        assert session_client.get(url).json()["magic_word_mode"] == "linear"
        assert (
            session_client.patch(url, {"magic_word_mode": "plane"}, format="json").json()["magic_word_mode"] == "plane"
        )
        assert session_client.patch(url, {"magic_word_mode": "bogus"}, format="json").status_code == 400
