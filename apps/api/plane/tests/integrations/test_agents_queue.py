# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""D4 backend: queueing work items for agents (assignment or agent:ready label) and the queue endpoints."""

from unittest.mock import MagicMock, patch

import pytest

from plane.db.models import APIToken, IssueAssignee, IssueLabel, Label, ProjectMember, User, WorkspaceMember
from plane.integrations.agents import events
from plane.integrations.agents.members import create_agent
from plane.integrations.agents.queue import reconcile, schedule_reconcile
from plane.integrations.agents.tokens import create_agent_token
from plane.integrations.constants import EntityKind, LinkSource, LinkType, Provider
from plane.integrations.models import (
    ExternalEntity,
    IntegrationAgentAssignment,
    IntegrationInstallation,
    IntegrationRepository,
    WorkItemExternalLink,
)
from plane.integrations.preferences import update_settings
from plane.tests.integrations.test_agents_members import AGENTS_URL


@pytest.fixture
def seen():
    snapshot = events._clear_subscribers_for_tests()
    received = []
    events.subscribe(events.WORK_ITEM_ASSIGNED_TO_AGENT, received.append)
    yield received
    events._restore_subscribers_for_tests(snapshot)


def assign(issue, user):
    return IssueAssignee.objects.create(issue=issue, assignee=user, project_id=issue.project_id)


def add_label(issue, name):
    label, _ = Label.objects.get_or_create(
        name=name, project_id=issue.project_id, defaults={"workspace_id": issue.workspace_id}
    )
    return IssueLabel.objects.create(issue=issue, label=label, project_id=issue.project_id)


def run(issue, capture):
    with capture(execute=True):
        return reconcile(issue.id)


@pytest.mark.django_db
class TestReconcile:
    def test_assignment_fires_once(self, agent_env, seen, django_capture_on_commit_callbacks):
        issue, agent = agent_env["issue"], agent_env["agent"]
        assign(issue, agent.bot_user)
        created = run(issue, django_capture_on_commit_callbacks)
        assert len(created) == 1 and created[0].reason == "assignee"
        assert len(seen) == 1
        event = seen[0]
        assert event.agent == agent and event.issue == issue
        assert event.data["work_item"] == f"CORE-{issue.sequence_id}" and event.data["reason"] == "assignee"

        # Further saves don't fire again.
        assert run(issue, django_capture_on_commit_callbacks) == []
        assert len(seen) == 1

        # Unassign releases; assigning again is a new assignment.
        IssueAssignee.objects.filter(issue=issue).delete()
        run(issue, django_capture_on_commit_callbacks)
        assert IntegrationAgentAssignment.objects.get().released_at is not None
        assign(issue, agent.bot_user)
        run(issue, django_capture_on_commit_callbacks)
        assert len(seen) == 2
        assert IntegrationAgentAssignment.objects.filter(released_at__isnull=True).count() == 1

    def test_people_and_inactive_agents_are_ignored(self, agent_env, seen, django_capture_on_commit_callbacks):
        issue, agent = agent_env["issue"], agent_env["agent"]
        assign(issue, agent_env["user"])
        assert run(issue, django_capture_on_commit_callbacks) == []
        agent.is_active = False
        agent.save()
        assign(issue, agent.bot_user)
        assert run(issue, django_capture_on_commit_callbacks) == []
        assert seen == []

    def test_agent_ready_label(self, agent_env, seen, django_capture_on_commit_callbacks):
        issue, agent = agent_env["issue"], agent_env["agent"]
        add_label(issue, "Agent:Ready")
        created = run(issue, django_capture_on_commit_callbacks)
        assert len(created) == 1 and created[0].agent is None and created[0].reason == "label"
        assert len(seen) == 1 and seen[0].agent is None
        assert run(issue, django_capture_on_commit_callbacks) == []

        # Assigning an agent hands the label entry over to that agent.
        assign(issue, agent.bot_user)
        run(issue, django_capture_on_commit_callbacks)
        assert len(seen) == 2 and seen[1].agent == agent
        open_rows = IntegrationAgentAssignment.objects.filter(released_at__isnull=True)
        assert [(row.agent_id, row.reason) for row in open_rows] == [(agent.id, "assignee")]

    def test_label_setting(self, agent_env, seen, django_capture_on_commit_callbacks):
        issue = agent_env["issue"]
        workspace_id = agent_env["workspace"].id
        update_settings(workspace_id, {"agent_ready_label": "ai-please"})
        add_label(issue, "agent:ready")
        assert run(issue, django_capture_on_commit_callbacks) == []
        add_label(issue, "ai-please")
        assert len(run(issue, django_capture_on_commit_callbacks)) == 1
        update_settings(workspace_id, {"agent_ready_label_enabled": False})
        run(issue, django_capture_on_commit_callbacks)
        assert not IntegrationAgentAssignment.objects.filter(released_at__isnull=True).exists()

    def test_deleted_work_item_releases(self, agent_env, django_capture_on_commit_callbacks):
        issue = agent_env["issue"]
        assign(issue, agent_env["agent"].bot_user)
        run(issue, django_capture_on_commit_callbacks)
        issue_id = issue.id
        issue.delete(soft=False)
        assert reconcile(issue_id) == []


@pytest.mark.django_db
class TestScheduling:
    def test_saves_schedule_a_debounced_check(self, agent_env, django_capture_on_commit_callbacks):
        redis = MagicMock()
        redis.set.return_value = True
        with (
            patch("plane.integrations.agents.queue._redis", return_value=redis),
            patch("plane.integrations.agents.queue.reconcile_agent_assignments.apply_async") as apply_async,
        ):
            with django_capture_on_commit_callbacks(execute=True):
                assign(agent_env["issue"], agent_env["agent"].bot_user)
            apply_async.assert_called_once_with(args=[str(agent_env["issue"].id)], countdown=3)

    def test_no_agents_no_work(self, agent_env, django_capture_on_commit_callbacks):
        agent_env["agent"].is_active = False
        agent_env["agent"].save()
        with django_capture_on_commit_callbacks() as callbacks:
            schedule_reconcile(agent_env["issue"].id, agent_env["workspace"].id)
        assert callbacks == []

    def test_broker_errors_are_swallowed(self, agent_env, django_capture_on_commit_callbacks):
        with patch("plane.integrations.agents.queue._redis", side_effect=ConnectionError("down")):
            with django_capture_on_commit_callbacks(execute=True):
                schedule_reconcile(agent_env["issue"].id, agent_env["workspace"].id)


@pytest.fixture
def queued(agent_env, django_capture_on_commit_callbacks):
    """CORE item assigned to Claude with an open PR, a done item, and an OTH item labelled agent:ready."""
    issue, agent = agent_env["issue"], agent_env["agent"]
    installation = IntegrationInstallation.objects.create(
        workspace=agent_env["workspace"], external_installation_id=91, account_id=91, account_login="acme"
    )
    repository = IntegrationRepository.objects.create(
        installation=installation, workspace=agent_env["workspace"], external_repo_id=9, full_name="acme/core"
    )
    pr = ExternalEntity.objects.create(
        workspace=agent_env["workspace"],
        provider=Provider.GITHUB,
        repository=repository,
        kind=EntityKind.PULL_REQUEST,
        external_id="PR_7",
        number=7,
        title="Build the thing",
        url="https://github.com/acme/core/pull/7",
        state="open",
        author_login="claude[bot]",
        data={"draft": True, "checks": {"state": "failure"}},
    )
    WorkItemExternalLink.objects.create(issue=issue, entity=pr, link_type=LinkType.CLOSES, source=LinkSource.BRANCH)
    assign(issue, agent.bot_user)
    run(issue, django_capture_on_commit_callbacks)

    from plane.db.models import Issue

    done = Issue.objects.create(name="Finished", project=agent_env["project"], state=agent_env["done"])
    assign(done, agent.bot_user)
    run(done, django_capture_on_commit_callbacks)

    add_label(agent_env["other_issue"], "agent:ready")
    run(agent_env["other_issue"], django_capture_on_commit_callbacks)
    return {**agent_env, "pr": pr, "done": done}


@pytest.mark.django_db
class TestQueueEndpoints:
    def test_session_queue(self, session_client, queued):
        body = session_client.get(f"{AGENTS_URL}queue/").json()
        assert [a["slug"] for a in body["agents"]] == ["claude"]
        identifiers = {item["work_item"]["identifier"]: item for item in body["items"]}
        assert set(identifiers) == {f"CORE-{queued['issue'].sequence_id}", f"OTH-{queued['other_issue'].sequence_id}"}
        core = identifiers[f"CORE-{queued['issue'].sequence_id}"]
        assert core["agent"]["slug"] == "claude" and core["reason"] == "assignee"
        assert core["work_item"]["state"]["group"] == "unstarted"
        assert core["pull_requests"] == [
            {
                **core["pull_requests"][0],
                "repository": "acme/core",
                "number": 7,
                "state": "open",
                "draft": True,
                "checks": {"state": "failure"},
            }
        ]
        assert identifiers[f"OTH-{queued['other_issue'].sequence_id}"]["agent"] is None

        closed = session_client.get(f"{AGENTS_URL}queue/?include_closed=true").json()
        assert len(closed["items"]) == 3
        only_core = session_client.get(f"{AGENTS_URL}queue/?project_id={queued['project'].id}").json()
        assert len(only_core["items"]) == 1
        by_agent = session_client.get(f"{AGENTS_URL}queue/?agent_id={queued['agent'].id}").json()
        assert [item["agent"]["slug"] for item in by_agent["items"]] == ["claude"]
        assert session_client.get(f"{AGENTS_URL}queue/?agent_id=nope").status_code == 400

    def test_session_queue_respects_project_membership(self, api_client, queued):
        member = User.objects.create(username="dev", email="dev@plane.example.test")
        WorkspaceMember.objects.create(workspace=queued["workspace"], member=member, role=15)
        ProjectMember.objects.create(project=queued["other_project"], member=member, role=15)
        api_client.force_authenticate(user=member)
        body = api_client.get(f"{AGENTS_URL}queue/").json()
        assert [item["work_item"]["project_id"] for item in body["items"]] == [str(queued["other_project"].id)]
        assert api_client.get(f"{AGENTS_URL}queue/?project_id={queued['project'].id}").status_code == 403

    def test_public_queue_for_me_and_by_slug(self, client, queued):
        token, _ = create_agent_token(queued["agent"], projects=[queued["project"]])
        url = "/api/v1/workspaces/test-workspace/agents/{}/queue/"
        body = client.get(url.format("me"), HTTP_X_API_KEY=token.token).json()
        assert body["agent"]["slug"] == "claude"
        assert [item["work_item"]["identifier"] for item in body["items"]] == [f"CORE-{queued['issue'].sequence_id}"]
        # The token's project scope also limits label entries.
        scoped = client.get(url.format("me") + "?include_unassigned=true", HTTP_X_API_KEY=token.token).json()
        assert len(scoped["items"]) == 1

        human = APIToken.objects.create(user=queued["user"], workspace=queued["workspace"], label="human")
        key = {"HTTP_X_API_KEY": human.token}
        assert len(client.get(url.format("claude"), **key).json()["items"]) == 1
        assert len(client.get(url.format(queued["agent"].id) + "?include_unassigned=1", **key).json()["items"]) == 2
        missing = client.get(url.format("gpt"), **key)
        assert missing.status_code == 404 and "claude" in missing.json()["error"]
        assert client.get(url.format("me"), **key).status_code == 400

    def test_second_agent_has_its_own_queue(self, client, queued):
        other = create_agent(queued["workspace"], name="Codex", projects=[queued["project"]])
        human = APIToken.objects.create(user=queued["user"], workspace=queued["workspace"], label="human")
        resp = client.get("/api/v1/workspaces/test-workspace/agents/codex/queue/", HTTP_X_API_KEY=human.token)
        assert resp.status_code == 200 and resp.json()["items"] == []
        assert other.slug == "codex"
