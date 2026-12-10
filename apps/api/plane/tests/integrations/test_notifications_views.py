# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""F1: inbox notifications, the Reviews view, the project PR list and outgoing webhook events."""

from unittest.mock import MagicMock, patch

import pytest

from plane.db.models import (
    IssueAssignee,
    IssueSubscriber,
    Notification,
    Project,
    ProjectMember,
    User,
    Webhook,
    WorkspaceMember,
)
from plane.integrations.constants import Provider
from plane.integrations.events.registry import EventContext, dispatch
from plane.integrations.models import (
    ExternalEntity,
    ExternalUserMapping,
    IntegrationRepoProjectMapping,
    IntegrationRepository,
    IntegrationUserAccount,
    WorkItemExternalLink,
)
from plane.integrations.preferences import update_settings

from .test_linking import pr_payload, setup  # noqa: F401 - fixture

AUTHOR_ID = 321  # pr_payload's "octo"


@pytest.fixture(autouse=True)
def quiet(settings):
    settings.WEB_URL = "https://plane.example.test"
    with patch("plane.bgtasks.issue_activities_task.issue_activity.delay"):
        yield


@pytest.fixture
def client():
    github = MagicMock()
    github.post.return_value = {"id": 1}
    github.get.side_effect = lambda path, *a, **k: (
        {"statuses": []} if path.endswith("/status") else pr_payload(title="SBX-1 login")["pull_request"]
    )
    with patch("plane.integrations.github.client.GitHubClient.for_installation", return_value=github):
        yield github


@pytest.fixture
def enabled():
    with patch("plane.integrations.api.reviews.is_github_integration_enabled", return_value=True):
        yield


def make_member(workspace, project, email, *, login=None, external_id=None, project_member=True):
    user = User.objects.create(email=email, username=email.split("@")[0], display_name=email.split("@")[0])
    WorkspaceMember.objects.create(workspace=workspace, member=user, role=15)
    if project_member:
        ProjectMember.objects.create(project=project, member=user, role=15)
    if login:
        ExternalUserMapping.objects.create(workspace=workspace, login=login, external_user_id=external_id, user=user)
    return user


@pytest.fixture
def people(setup, workspace, create_user):  # noqa: F811
    # The admin (create_user) is the PR author "octo" through a connected personal account.
    IntegrationUserAccount.objects.create(user=create_user, external_user_id=AUTHOR_ID, login="octo")
    rita = make_member(workspace, setup["project"], "rita@example.test", login="rita", external_id=555)
    mo = make_member(workspace, setup["project"], "mo@example.test", login="mo", external_id=556)
    outsider = make_member(
        workspace, setup["project"], "out@example.test", login="outsider", external_id=557, project_member=False
    )
    return {"author": create_user, "rita": rita, "mo": mo, "outsider": outsider}


def fire(setup, event, payload):  # noqa: F811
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


def inbox(user):
    return list(Notification.objects.filter(receiver=user, sender="in_app:integrations:github").order_by("created_at"))


def review_request(
    login, external_id, *, sender=("octo", AUTHOR_ID), title="SBX-1 login", updated_at="2026-12-10T10:05:00Z", **extra
):
    payload = pr_payload("review_requested", title=title, updated_at=updated_at, **extra)
    payload["requested_reviewer"] = {"login": login, "id": external_id}
    payload["sender"] = {"login": sender[0], "id": sender[1]}
    return payload


def review(state, login, external_id, review_id=1):
    payload = pr_payload("submitted", title="SBX-1 login")
    payload["review"] = {
        "id": review_id,
        "state": state,
        "user": {"login": login, "id": external_id, "avatar_url": ""},
        "submitted_at": f"2026-12-10T10:{10 + review_id:02d}:00Z",
    }
    payload["sender"] = {"login": login, "id": external_id}
    return payload


@pytest.mark.django_db
class TestReviewRequested:
    def test_reviewer_is_notified_on_the_linked_item_once(self, setup, people, client):  # noqa: F811
        fire(setup, "pull_request", pr_payload(title="SBX-1 login"))
        fire(setup, "pull_request", review_request("rita", 555))
        fire(setup, "pull_request", review_request("rita", 555))  # redelivery

        [notification] = inbox(people["rita"])
        issue = setup["issues"][0]
        assert notification.entity_name == "issue"
        assert notification.entity_identifier == issue.id
        assert notification.project_id == setup["project"].id
        assert notification.triggered_by == people["author"]  # the requester is a mapped Plane user
        activity = notification.data["issue_activity"]
        assert activity["field"] == "github" and activity["verb"] == "updated"
        assert activity["new_value"] == "requested your review on"
        assert activity["old_value"] == "acme/web#12"
        assert notification.data["issue"]["sequence_id"] == issue.sequence_id
        assert notification.data["github"]["kind"] == "review_requested"
        assert "requested your review on acme/web#12" in notification.title

    def test_rerequest_after_a_review_notifies_again(self, setup, people, client):  # noqa: F811
        fire(setup, "pull_request", pr_payload(title="SBX-1 login"))
        fire(setup, "pull_request", review_request("rita", 555))
        fire(setup, "pull_request_review", review("commented", "rita", 555))
        fire(setup, "pull_request", review_request("rita", 555, updated_at="2026-12-10T10:30:00Z"))
        assert len(inbox(people["rita"])) == 2

    def test_unmapped_requester_comes_from_the_bot_and_is_named(self, setup, people, client):  # noqa: F811
        fire(setup, "pull_request", pr_payload(title="SBX-1 login"))
        fire(setup, "pull_request", review_request("rita", 555, sender=("ghost", 999)))
        [notification] = inbox(people["rita"])
        assert notification.triggered_by == setup["installation"].bot_user
        assert notification.data["issue_activity"]["new_value"] == "@ghost requested your review on"

    def test_unmapped_reviewers_and_non_members_are_skipped(self, setup, people, client):  # noqa: F811
        fire(setup, "pull_request", pr_payload(title="SBX-1 login"))
        fire(setup, "pull_request", review_request("stranger", 4242))
        fire(setup, "pull_request", review_request("outsider", 557))
        assert Notification.objects.count() == 0

    def test_unlinked_pr_does_not_notify(self, setup, people, client):  # noqa: F811
        fire(setup, "pull_request", pr_payload(title="No item"))
        fire(setup, "pull_request", review_request("rita", 555, title="No item"))
        assert inbox(people["rita"]) == []

    def test_workspace_setting_turns_notifications_off(self, setup, people, workspace, client):  # noqa: F811
        update_settings(workspace.id, {"pr_notifications": False})
        fire(setup, "pull_request", pr_payload(title="SBX-1 login"))
        fire(setup, "pull_request", review_request("rita", 555))
        assert inbox(people["rita"]) == []


@pytest.mark.django_db
class TestReviews:
    def test_author_hears_about_approval_and_change_requests(self, setup, people, client):  # noqa: F811
        fire(setup, "pull_request", pr_payload(title="SBX-1 login"))
        fire(setup, "pull_request_review", review("changes_requested", "rita", 555, review_id=1))
        fire(setup, "pull_request_review", review("changes_requested", "rita", 555, review_id=1))  # redelivery
        fire(setup, "pull_request_review", review("commented", "mo", 556, review_id=2))
        fire(setup, "pull_request_review", review("approved", "rita", 555, review_id=3))

        notifications = inbox(people["author"])
        assert [n.data["github"]["kind"] for n in notifications] == ["changes_requested", "approved"]
        assert notifications[0].data["issue_activity"]["new_value"] == "requested changes on your pull request"
        assert notifications[1].data["issue_activity"]["new_value"] == "approved your pull request"
        assert all(n.triggered_by == people["rita"] for n in notifications)

    def test_reviewer_who_is_the_author_is_not_notified(self, setup, people, client):  # noqa: F811
        fire(setup, "pull_request", pr_payload(title="SBX-1 login"))
        fire(setup, "pull_request_review", review("approved", "octo", AUTHOR_ID))
        assert inbox(people["author"]) == []


@pytest.mark.django_db
class TestFailingChecks:
    def check_run(self, setup):  # noqa: F811
        return {
            "action": "completed",
            "check_run": {"head_sha": "abc123"},
            "repository": {"id": 1, "full_name": "acme/web"},
        }

    def test_author_notified_once_per_head_commit(self, setup, people, client):  # noqa: F811
        fire(setup, "pull_request", pr_payload(title="SBX-1 login"))
        client.paginate.side_effect = lambda *a, **k: iter(
            [{"name": "build", "status": "completed", "conclusion": "failure"}]
        )
        client.get.return_value = {"statuses": []}
        fire(setup, "check_run", self.check_run(setup))
        fire(setup, "check_run", self.check_run(setup))
        [notification] = inbox(people["author"])
        assert notification.data["github"]["kind"] == "checks_failed"
        assert notification.triggered_by == setup["installation"].bot_user
        assert notification.data["issue_activity"]["new_value"] == "reports failing checks on your pull request"

        # A new head commit that fails again is a new notification.
        payload = pr_payload("synchronize", title="SBX-1 login", updated_at="2026-12-10T11:00:00Z")
        payload["pull_request"]["head"]["sha"] = "def456"
        fire(setup, "pull_request", payload)
        fire(setup, "status", {"sha": "def456", "state": "failure", "repository": {"id": 1}})
        assert len(inbox(people["author"])) == 2

    def test_passing_checks_do_not_notify(self, setup, people, client):  # noqa: F811
        fire(setup, "pull_request", pr_payload(title="SBX-1 login"))
        client.paginate.side_effect = lambda *a, **k: iter(
            [{"name": "build", "status": "completed", "conclusion": "success"}]
        )
        client.get.return_value = {"statuses": []}
        fire(setup, "check_run", self.check_run(setup))
        assert inbox(people["author"]) == []


@pytest.mark.django_db
class TestMerged:
    def merge(self, setup, merged_by=("rita", 555)):  # noqa: F811
        payload = pr_payload(
            "closed", title="SBX-1 login", state="closed", merged=True, updated_at="2026-12-10T12:00:00Z"
        )
        payload["pull_request"]["merged_by"] = {"login": merged_by[0], "id": merged_by[1]}
        payload["sender"] = {"login": merged_by[0], "id": merged_by[1]}
        return payload

    def test_assignees_and_subscribers_notified_except_the_merger(self, setup, people, client):  # noqa: F811
        issue = setup["issues"][0]
        fire(setup, "pull_request", pr_payload(title="SBX-1 login"))
        IssueAssignee.objects.create(issue=issue, assignee=people["mo"], project=setup["project"])
        IssueAssignee.objects.create(issue=issue, assignee=people["rita"], project=setup["project"])
        IssueSubscriber.objects.create(issue=issue, subscriber=people["author"], project=setup["project"])
        IssueSubscriber.objects.create(issue=issue, subscriber=people["outsider"], project=setup["project"])

        fire(setup, "pull_request", self.merge(setup))
        fire(setup, "pull_request", self.merge(setup))  # redelivery

        assert [n.data["github"]["kind"] for n in inbox(people["mo"])] == ["merged"]
        assert len(inbox(people["author"])) == 1
        assert inbox(people["rita"]) == []  # she merged it
        assert inbox(people["outsider"]) == []  # not a project member
        notification = inbox(people["mo"])[0]
        assert notification.triggered_by == people["rita"]
        assert notification.data["issue_activity"]["new_value"] == "merged pull request"


@pytest.mark.django_db
class TestOutgoingWebhooks:
    @pytest.fixture
    def hooks(self, workspace):
        Webhook.objects.create(workspace=workspace, url="https://hooks.example.test/a", issue=True)
        Webhook.objects.create(workspace=workspace, url="https://hooks.example.test/b", issue=False)
        with patch("plane.bgtasks.webhook_task.webhook_send_task.delay") as delay:
            yield delay

    def events(self, delay):
        return [(c.kwargs["event"], c.kwargs["action"]) for c in delay.call_args_list]

    def test_link_state_change_and_unlink(
        self,
        setup,  # noqa: F811
        people,
        hooks,
        client,
        django_capture_on_commit_callbacks,
    ):
        with django_capture_on_commit_callbacks(execute=True):
            fire(setup, "pull_request", pr_payload(title="SBX-1 login"))
        assert self.events(hooks) == [("work_item.pr_linked", "linked")]
        call = hooks.call_args.kwargs
        assert call["event_data"]["work_item"]["identifier"] == "SBX-1"
        assert call["event_data"]["pull_request"]["number"] == 12
        assert call["event_data"]["pull_request"]["repository"] == "acme/web"
        assert call["event_data"]["link"]["link_type"] == "closes"
        assert call["slug"] == setup["project"].workspace.slug

        hooks.reset_mock()
        with django_capture_on_commit_callbacks(execute=True):
            fire(
                setup,
                "pull_request",
                pr_payload(
                    "closed", title="SBX-1 login", state="closed", merged=True, updated_at="2026-12-10T11:00:00Z"
                ),
            )
        assert self.events(hooks) == [("work_item.pr_state_changed", "updated")]
        activity = hooks.call_args.kwargs["activity"]
        assert (activity["old_value"], activity["new_value"]) == ("open", "merged")

        hooks.reset_mock()
        with django_capture_on_commit_callbacks(execute=True):
            fire(
                setup,
                "pull_request",
                pr_payload("edited", title="no ids", state="closed", merged=True, updated_at="2026-12-10T12:00:00Z"),
            )
        assert self.events(hooks) == [("work_item.pr_unlinked", "unlinked")]
        assert hooks.call_args.kwargs["event_data"]["link"]["id"] is None  # the row is gone

    def test_redelivery_does_not_repeat_state_change(self, setup, people, hooks, client):  # noqa: F811
        fire(setup, "pull_request", pr_payload(title="SBX-1 login"))
        closed = pr_payload("closed", title="SBX-1 login", state="closed", updated_at="2026-12-10T11:00:00Z")
        from django.db import transaction

        with patch.object(transaction, "on_commit", side_effect=lambda fn: fn()):
            fire(setup, "pull_request", closed)
            fire(setup, "pull_request", closed)
        assert self.events(hooks) == [("work_item.pr_state_changed", "updated")]

    def test_manual_unlink_is_sent(self, setup, people, hooks, client, django_capture_on_commit_callbacks):  # noqa: F811
        from plane.integrations.linking.service import unlink_manually

        fire(setup, "pull_request", pr_payload(title="SBX-1 login"))
        link = WorkItemExternalLink.objects.get()
        with django_capture_on_commit_callbacks(execute=True):
            unlink_manually(link, people["author"])
        assert self.events(hooks) == [("work_item.pr_unlinked", "unlinked")]
        assert hooks.call_args.kwargs["activity"]["actor"]["id"] == str(people["author"].id)

    def test_setting_off_and_branches_are_silent(
        self,
        setup,  # noqa: F811
        workspace,
        people,
        hooks,
        client,
        django_capture_on_commit_callbacks,
    ):
        with django_capture_on_commit_callbacks(execute=True):
            fire(
                setup,
                "create",
                {"ref_type": "branch", "ref": "sbx-2-thing", "repository": {"id": 1}, "sender": {"login": "octo"}},
            )
        assert hooks.call_count == 0  # branch links are not PR events
        update_settings(workspace.id, {"pr_webhook_events": False})
        with django_capture_on_commit_callbacks(execute=True):
            fire(setup, "pull_request", pr_payload(title="SBX-1 login"))
        assert hooks.call_count == 0


def stored_pr(setup, number, *, state="open", author=("octo", AUTHOR_ID), reviewers=(), **data):  # noqa: F811
    return ExternalEntity.objects.create(
        workspace=setup["project"].workspace,
        repository=setup["repository"],
        kind="pull_request",
        external_id=f"PR_{number}",
        number=number,
        title=f"PR {number}",
        url=f"https://github.com/acme/web/pull/{number}",
        state=state,
        author_login=author[0],
        external_updated_at=data.pop("external_updated_at", "2026-12-10T10:00:00Z"),
        data={"author": {"login": author[0], "id": author[1]}, "requested_reviewers": list(reviewers), **data},
    )


@pytest.mark.django_db
class TestReviewsView:
    def url(self, workspace):
        return f"/api/integrations/workspaces/{workspace.slug}/github/reviews/"

    def test_sections(self, setup, people, session_client, workspace, enabled):  # noqa: F811
        from django.utils import timezone

        now = timezone.now()
        mine = stored_pr(setup, 1, reviews={"rita": {"state": "APPROVED"}}, checks={"state": "failure", "total": 2})
        stored_pr(setup, 2, state="draft")
        awaiting = stored_pr(setup, 3, author=("rita", 555), reviewers=["OCTO"])
        stored_pr(setup, 4, state="draft", author=("rita", 555), reviewers=["octo"])  # drafts aren't waiting
        stored_pr(setup, 5, author=("rita", 555), reviewers=["mo"])
        stored_pr(setup, 6, state="merged", merged_at=now.isoformat(), external_updated_at=now)
        stored_pr(
            setup,
            7,
            state="merged",
            merged_at="2020-01-01T00:00:00Z",
            external_updated_at=now.replace(year=2020),
        )
        WorkItemExternalLink.objects.create(issue=setup["issues"][0], entity=mine)

        body = session_client.get(self.url(workspace)).json()
        assert body["enabled"] and body["logins"] == ["octo"]
        assert [pr["number"] for pr in body["awaiting_review"]] == [awaiting.number]
        assert sorted(pr["number"] for pr in body["my_open"]) == [1, 2]
        assert [pr["number"] for pr in body["recently_merged"]] == [6]
        first = next(pr for pr in body["my_open"] if pr["number"] == 1)
        assert first["review_summary"]["approved"] == 1
        assert first["checks"]["state"] == "failure"
        assert first["work_items"][0]["identifier"] == "SBX-1"

    def test_without_identity_is_empty(self, setup, session_client, workspace, enabled):  # noqa: F811
        stored_pr(setup, 1)
        body = session_client.get(self.url(workspace)).json()
        assert body["logins"] == [] and body["my_open"] == []

    def test_disabled(self, session_client, workspace):
        with patch("plane.integrations.api.reviews.is_github_integration_enabled", return_value=False):
            assert session_client.get(self.url(workspace)).json() == {"enabled": False}

    def test_work_items_hidden_from_non_members(self, setup, people, api_client, workspace, enabled):  # noqa: F811
        outsider = people["outsider"]
        IntegrationUserAccount.objects.create(user=outsider, external_user_id=9001, login="out")
        pr = stored_pr(setup, 1, author=("out", 9001))
        WorkItemExternalLink.objects.create(issue=setup["issues"][0], entity=pr)
        api_client.force_authenticate(user=outsider)
        body = api_client.get(self.url(workspace)).json()
        assert body["my_open"][0]["work_items"] == []


@pytest.mark.django_db
class TestProjectPullRequests:
    def url(self, workspace, project, query=""):
        return f"/api/integrations/workspaces/{workspace.slug}/projects/{project.id}/github/pull-requests/{query}"

    @pytest.fixture
    def prs(self, setup, people):  # noqa: F811
        linked = stored_pr(setup, 1, checks={"state": "failure"})
        stored_pr(setup, 2, state="draft", author=("rita", 555))
        stored_pr(setup, 3, state="merged", author=("rita", 555))
        stored_pr(setup, 4, state="closed")
        WorkItemExternalLink.objects.create(issue=setup["issues"][0], entity=linked)
        # A repository the project never uses stays out.
        other = IntegrationRepository.objects.create(
            installation=setup["installation"],
            workspace=setup["project"].workspace,
            external_repo_id=2,
            full_name="acme/api",
        )
        ExternalEntity.objects.create(
            workspace=setup["project"].workspace, repository=other, kind="pull_request", external_id="X", number=9
        )
        return linked

    def numbers(self, client, workspace, project, query=""):
        return sorted(pr["number"] for pr in client.get(self.url(workspace, project, query)).json()["results"])

    def test_lists_and_filters(self, setup, prs, session_client, workspace, enabled):  # noqa: F811
        project = setup["project"]
        body = session_client.get(self.url(workspace, project)).json()
        assert body["total"] == 4
        assert body["authors"] == ["octo", "rita"]
        assert [repo["full_name"] for repo in body["repositories"]] == ["acme/web"]
        linked = next(pr for pr in body["results"] if pr["number"] == 1)
        assert linked["work_items"][0]["identifier"] == "SBX-1"

        assert self.numbers(session_client, workspace, project, "?state=open,draft") == [1, 2]
        assert self.numbers(session_client, workspace, project, "?author=RITA") == [2, 3]
        assert self.numbers(session_client, workspace, project, "?failing=1") == [1]
        assert self.numbers(session_client, workspace, project, "?linked=linked") == [1]
        assert self.numbers(session_client, workspace, project, "?linked=unlinked") == [2, 3, 4]
        assert self.numbers(session_client, workspace, project, "?q=%233") == [3]
        page = session_client.get(self.url(workspace, project, "?limit=2&offset=2")).json()
        assert (page["total"], len(page["results"])) == (4, 2)

    def test_mapped_repository_counts_without_links(self, setup, session_client, workspace, enabled):  # noqa: F811
        stored_pr(setup, 7)
        project = setup["project"]
        assert self.numbers(session_client, workspace, project) == []
        IntegrationRepoProjectMapping.objects.create(repository=setup["repository"], project=project)
        assert self.numbers(session_client, workspace, project) == [7]

    def test_requires_project_access(self, setup, prs, people, api_client, workspace, enabled):  # noqa: F811
        api_client.force_authenticate(user=people["outsider"])
        assert api_client.get(self.url(workspace, setup["project"])).status_code == 403
        other = Project.objects.create(name="Other", identifier="OTH", workspace=workspace)
        api_client.force_authenticate(user=people["rita"])
        assert api_client.get(self.url(workspace, other)).status_code == 403
