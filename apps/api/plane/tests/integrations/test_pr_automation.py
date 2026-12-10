# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""A1: PR lifecycle -> work item state automation."""

from unittest.mock import MagicMock, patch

import pytest

from plane.db.models import Issue, Project, ProjectMember, State
from plane.integrations.automation.engine import resolve_rule, save_project_config
from plane.integrations.bot import get_or_create_github_bot
from plane.integrations.constants import PREvent, Provider
from plane.integrations.events.registry import EventContext, dispatch
from plane.integrations.models import IntegrationInstallation, IntegrationRepository, PRAutomationRule

from .test_linking import pr_payload


@pytest.fixture(autouse=True)
def quiet(settings):
    settings.WEB_URL = "https://plane.example.test"
    # State changes go through Plane's activity task; the broker isn't needed here.
    with patch("plane.bgtasks.issue_activities_task.issue_activity.delay"):
        yield


@pytest.fixture
def github_client():
    client = MagicMock()
    client.post.return_value = {"id": 1}
    with (
        patch("plane.integrations.github.pull_requests.GitHubClient.for_installation", return_value=client),
        patch("plane.integrations.github.pr_automation.GitHubClient.for_installation", return_value=client),
    ):
        yield client


@pytest.fixture
def env(workspace, create_user):
    project = Project.objects.create(name="Sandbox", identifier="SBX", workspace=workspace, created_by=create_user)
    ProjectMember.objects.create(project=project, member=create_user, role=20)
    states = {
        name: State.objects.create(name=name, project=project, group=group, sequence=seq)
        for seq, (name, group) in enumerate(
            [
                ("Backlog", "backlog"),
                ("Todo", "unstarted"),
                ("In Progress", "started"),
                ("In Review", "started"),
                ("QA", "started"),
                ("Done", "completed"),
                ("Deployed", "completed"),
                ("Cancelled", "cancelled"),
            ],
            start=1,
        )
    }
    issue = Issue.objects.create(name="Login", project=project, state=states["Todo"])
    installation = IntegrationInstallation.objects.create(
        workspace=workspace,
        external_installation_id=77,
        account_id=500,
        account_login="acme",
        bot_user=get_or_create_github_bot(workspace),
    )
    repository = IntegrationRepository.objects.create(
        installation=installation, workspace=workspace, external_repo_id=1, full_name="acme/web"
    )
    return {"project": project, "states": states, "issue": issue, "installation": installation, "repo": repository}


def fire(env, event, payload):
    ctx = EventContext(
        delivery=None,
        provider=Provider.GITHUB,
        host="github.com",
        event=event,
        action=payload.get("action", ""),
        payload=payload,
        installation=env["installation"],
    )
    assert dispatch(ctx)
    return ctx


def state_of(env):
    return Issue.objects.get(pk=env["issue"].pk).state.name


def rules(env, mapping, **extra):
    for index, (event, state) in enumerate(mapping.items()):
        PRAutomationRule.objects.create(
            project=env["project"],
            event=event,
            target_state=env["states"][state] if state else None,
            sequence=index,
            **extra,
        )


def review_payload(state, login="reviewer", number=12, action="submitted"):
    payload = pr_payload(number=number, title="SBX-1 login")
    payload["action"] = action
    payload["review"] = {
        "state": state,
        "user": {"login": login, "avatar_url": ""},
        "submitted_at": "2026-12-10T10:30:00Z",
    }
    return payload


T = iter(f"2026-12-10T{h:02d}:{m:02d}:00Z" for h in range(10, 24) for m in range(0, 60, 5))


def at():
    return next(T)


@pytest.mark.django_db
class TestDefaults:
    def test_open_then_merge_with_default_rules(self, env, github_client):
        fire(env, "pull_request", pr_payload(title="SBX-1 login", updated_at=at()))
        assert state_of(env) == "In Progress"
        fire(
            env,
            "pull_request",
            pr_payload("closed", title="SBX-1 login", state="closed", merged=True, updated_at=at()),
        )
        assert state_of(env) == "Done"

    def test_relates_links_never_automate(self, env, github_client):
        fire(env, "pull_request", pr_payload(body="related to SBX-1", updated_at=at()))
        assert state_of(env) == "Todo"

    def test_contributes_moves_forward_but_never_completes(self, env, github_client):
        fire(env, "pull_request", pr_payload(body="refs SBX-1", updated_at=at()))
        assert state_of(env) == "In Progress"
        fire(env, "pull_request", pr_payload("closed", body="refs SBX-1", state="closed", merged=True, updated_at=at()))
        assert state_of(env) == "In Progress"

    def test_disabled_project_does_nothing(self, env, github_client):
        save_project_config(env["project"], enabled=False, prevent_backwards=False)
        fire(env, "pull_request", pr_payload(title="SBX-1", updated_at=at()))
        assert state_of(env) == "Todo"


@pytest.mark.django_db
class TestFullLifecycle:
    def test_scripted_lifecycle(self, env, github_client):
        rules(
            env,
            {
                PREvent.DRAFT_OPENED: "In Progress",
                PREvent.READY_FOR_REVIEW: "In Review",
                PREvent.REVIEW_REQUESTED: "In Review",
                PREvent.CHANGES_REQUESTED: "In Progress",
                PREvent.APPROVED: "In Review",
                PREvent.READY_TO_MERGE: "QA",
                PREvent.MERGED: "Done",
                PREvent.CLOSED: "Cancelled",
            },
        )
        fire(env, "pull_request", pr_payload(title="SBX-1 login", draft=True, updated_at=at()))
        assert state_of(env) == "In Progress"
        fire(env, "pull_request", pr_payload("ready_for_review", title="SBX-1 login", updated_at=at()))
        assert state_of(env) == "In Review"
        fire(env, "pull_request_review", review_payload("changes_requested"))
        assert state_of(env) == "In Progress"
        fire(env, "pull_request", pr_payload("review_requested", title="SBX-1 login", updated_at=at()))
        assert state_of(env) == "In Review"

        # Approval: GitHub reports the PR as clean, so it is also ready to merge.
        github_client.get.return_value = {
            **pr_payload(title="SBX-1 login", updated_at=at())["pull_request"],
            "mergeable_state": "clean",
        }
        fire(env, "pull_request_review", review_payload("approved"))
        assert state_of(env) == "QA"
        fire(
            env, "pull_request", pr_payload("closed", title="SBX-1 login", state="closed", merged=True, updated_at=at())
        )
        assert state_of(env) == "Done"

    def test_closed_without_merge(self, env, github_client):
        rules(env, {PREvent.OPENED: "In Progress", PREvent.CLOSED: "Cancelled"})
        fire(env, "pull_request", pr_payload(title="SBX-1", updated_at=at()))
        fire(env, "pull_request", pr_payload("closed", title="SBX-1", state="closed", updated_at=at()))
        assert state_of(env) == "Cancelled"

    def test_reopened_falls_back_to_opened_rule(self, env, github_client):
        rules(env, {PREvent.OPENED: "In Progress"})
        fire(env, "pull_request", pr_payload("reopened", title="SBX-1", updated_at=at()))
        assert state_of(env) == "In Progress"

    def test_blocked_checks_are_not_ready(self, env, github_client):
        rules(env, {PREvent.READY_TO_MERGE: "QA"})
        fire(env, "pull_request", pr_payload(title="SBX-1", updated_at=at()))
        github_client.get.return_value = {
            **pr_payload(title="SBX-1", updated_at=at())["pull_request"],
            "mergeable_state": "unstable",
        }
        fire(
            env,
            "check_suite",
            {"action": "completed", "check_suite": {"pull_requests": [{"number": 12}]}, "repository": {"id": 1}},
        )
        assert state_of(env) == "Todo"
        github_client.get.return_value = {
            **pr_payload(title="SBX-1", updated_at=at())["pull_request"],
            "mergeable_state": "clean",
        }
        fire(
            env,
            "check_suite",
            {"action": "completed", "check_suite": {"pull_requests": [{"number": 12}]}, "repository": {"id": 1}},
        )
        assert state_of(env) == "QA"

    def test_link_added_later_catches_up(self, env, github_client):
        fire(env, "pull_request", pr_payload(title="no ref", updated_at=at()))
        assert state_of(env) == "Todo"
        fire(env, "pull_request", pr_payload("edited", title="SBX-1 now", updated_at=at()))
        assert state_of(env) == "In Progress"


@pytest.mark.django_db
class TestMultiplePullRequests:
    def test_merge_waits_for_the_last_closing_pr(self, env, github_client):
        fire(env, "pull_request", pr_payload(number=1, title="SBX-1 part one", updated_at=at()))
        fire(env, "pull_request", pr_payload(number=2, title="SBX-1 part two", updated_at=at()))
        fire(
            env,
            "pull_request",
            pr_payload("closed", number=1, title="SBX-1 part one", state="closed", merged=True, updated_at=at()),
        )
        assert state_of(env) == "In Progress"
        fire(
            env,
            "pull_request",
            pr_payload("closed", number=2, title="SBX-1 part two", state="closed", merged=True, updated_at=at()),
        )
        assert state_of(env) == "Done"

    def test_abandoned_pr_does_not_cancel_while_another_is_open(self, env, github_client):
        rules(env, {PREvent.OPENED: "In Progress", PREvent.CLOSED: "Cancelled", PREvent.MERGED: "Done"})
        fire(env, "pull_request", pr_payload(number=1, title="SBX-1 a", updated_at=at()))
        fire(env, "pull_request", pr_payload(number=2, title="SBX-1 b", updated_at=at()))
        fire(env, "pull_request", pr_payload("closed", number=1, title="SBX-1 a", state="closed", updated_at=at()))
        assert state_of(env) == "In Progress"
        # The abandoned PR no longer holds the item back.
        fire(
            env,
            "pull_request",
            pr_payload("closed", number=2, title="SBX-1 b", state="closed", merged=True, updated_at=at()),
        )
        assert state_of(env) == "Done"


@pytest.mark.django_db
class TestBranchRulesAndBackwards:
    def test_target_branch_rules(self, env, github_client):
        rules(env, {PREvent.MERGED: "Done"})
        PRAutomationRule.objects.create(
            project=env["project"],
            event=PREvent.MERGED,
            base_branch_pattern="staging",
            target_state=env["states"]["QA"],
        )
        PRAutomationRule.objects.create(
            project=env["project"],
            event=PREvent.MERGED,
            base_branch_pattern=r"release/.*",
            is_regex=True,
            target_state=env["states"]["Deployed"],
        )
        PRAutomationRule.objects.create(
            project=env["project"], event=PREvent.MERGED, base_branch_pattern="sandbox", target_state=None
        )
        decide = lambda ref: resolve_rule(env["project"], PREvent.MERGED, env["repo"].id, ref)  # noqa: E731
        assert decide("main").state.name == "Done"
        assert decide("staging").state.name == "QA"
        assert decide("release/1.2").state.name == "Deployed"
        sandbox = decide("sandbox")
        assert sandbox.matched and sandbox.state is None  # explicit no action

    def test_repository_specific_rule_wins(self, env):
        rules(env, {PREvent.OPENED: "In Progress"})
        PRAutomationRule.objects.create(
            project=env["project"],
            event=PREvent.OPENED,
            repository=env["repo"],
            target_state=env["states"]["In Review"],
        )
        assert resolve_rule(env["project"], PREvent.OPENED, env["repo"].id, "main").state.name == "In Review"
        assert resolve_rule(env["project"], PREvent.OPENED, None, "main").state.name == "In Progress"

    def test_prevent_moving_backwards(self, env, github_client):
        Issue.objects.filter(pk=env["issue"].pk).update(state=env["states"]["Done"])
        fire(env, "pull_request", pr_payload(title="SBX-1", updated_at=at()))
        assert state_of(env) == "In Progress"  # allowed by default

        Issue.objects.filter(pk=env["issue"].pk).update(state=env["states"]["Done"])
        save_project_config(env["project"], enabled=True, prevent_backwards=True)
        fire(env, "pull_request", pr_payload("reopened", title="SBX-1", updated_at=at()))
        assert state_of(env) == "Done"


@pytest.mark.django_db
class TestAutomationApi:
    def url(self, workspace, project):
        return f"/api/integrations/workspaces/{workspace.slug}/projects/{project.id}/github/automation/"

    def test_get_shows_defaults(self, env, session_client, workspace):
        body = session_client.get(self.url(workspace, env["project"])).json()
        assert body["using_defaults"] and body["enabled"] and not body["prevent_backwards"]
        assert body["defaults"]["opened"] == str(env["states"]["In Progress"].id)
        assert {event["value"] for event in body["events"]} >= {"opened", "merged", "ready_to_merge"}

    def test_put_replaces_rules_and_validates(self, env, session_client, workspace):
        url = self.url(workspace, env["project"])
        payload = {
            "enabled": True,
            "prevent_backwards": True,
            "rules": [
                {"event": "opened", "target_state_id": str(env["states"]["In Progress"].id)},
                {"event": "merged", "target_state_id": None, "base_branch_pattern": "sandbox"},
            ],
        }
        body = session_client.put(url, payload, format="json").json()
        assert len(body["rules"]) == 2 and body["prevent_backwards"] and not body["using_defaults"]

        assert session_client.put(url, {"rules": [{"event": "nope"}]}, format="json").status_code == 400
        assert (
            session_client.put(
                url, {"rules": [{"event": "merged", "target_state_id": None}]}, format="json"
            ).status_code
            == 400
        )
        bad_regex = {"event": "merged", "target_state_id": None, "base_branch_pattern": "(", "is_regex": True}
        assert session_client.put(url, {"rules": [bad_regex]}, format="json").status_code == 400

    def test_summary_lists_projects(self, env, session_client, workspace):
        body = session_client.get(f"/api/integrations/workspaces/{workspace.slug}/github/automation/").json()
        assert body[0]["identifier"] == "SBX" and body[0]["rule_count"] == 0
