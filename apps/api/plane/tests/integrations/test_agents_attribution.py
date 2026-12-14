# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""AGENT_PLAN D2: PRs and commits attributed to agents, auto-assign of the dispatcher, agent actors."""

import time
from unittest.mock import MagicMock, patch

import pytest

from plane.db.models import (
    IssueActivity,
    IssueAssignee,
    IssueLabel,
    Label,
    ProjectMember,
    User,
    WorkspaceMember,
)
from plane.integrations.agents import events
from plane.integrations.agents.attribution import (
    actor_for,
    attributed_agent,
    detect_agent,
    dispatcher_for,
)
from plane.integrations.agents.context import build_work_context
from plane.integrations.agents.members import create_agent, update_agent
from plane.integrations.agents.preview import preview_links
from plane.integrations.agents.start import _draft_body
from plane.integrations.api.public import _serialize_pr
from plane.integrations.constants import EntityKind
from plane.integrations.models import (
    ExternalEntity,
    IntegrationAgentAssignment,
    IntegrationUserAccount,
    WorkItemExternalLink,
)
from plane.integrations.preferences import update_settings

from .test_linking import github_client, pr_payload, run, setup  # noqa: F401 - fixtures


@pytest.fixture(autouse=True)
def quiet(no_queue_task):
    with (
        patch("plane.bgtasks.issue_activities_task.issue_activity.delay") as activity_task,
        patch("plane.integrations.github.pr_automation.GitHubClient.for_installation", return_value=MagicMock()),
        patch("plane.integrations.github.commits.GitHubClient.for_installation", return_value=MagicMock()),
    ):
        yield activity_task


@pytest.fixture
def seen():
    snapshot = events._clear_subscribers_for_tests()
    received = []
    events.subscribe(events.WORK_ITEM_ASSIGNED_TO_AGENT, received.append)
    yield received
    events._restore_subscribers_for_tests(snapshot)


def person(workspace, project, name, role=15):
    user = User.objects.create(email=f"{name}@example.test", username=name, display_name=name, first_name=name)
    WorkspaceMember.objects.create(workspace=workspace, member=user, role=role)
    ProjectMember.objects.create(project=project, member=user, role=role)
    return user


@pytest.fixture
def agents(setup, workspace, create_user):  # noqa: F811
    project = setup["project"]
    owner = person(workspace, project, "owner")
    claude = create_agent(workspace, name="Claude", github_logins=["claude[bot]"], owner=owner, projects=[project])
    codex = create_agent(workspace, name="Codex", github_logins=["codex-agent"], owner=owner, projects=[project])
    return {**setup, "owner": owner, "claude": claude, "codex": codex, "user": create_user}


def assignees(issue):
    return sorted(IssueAssignee.objects.filter(issue=issue).values_list("assignee__username", flat=True))


def dispatched(issue, by, assignee_id, field="assignees"):
    """The activity row Plane's activity task writes when `by` assigns the agent (or adds a label)."""
    return IssueActivity.objects.create(
        issue=issue,
        project_id=issue.project_id,
        workspace_id=issue.workspace_id,
        verb="updated",
        field=field,
        new_identifier=assignee_id,
        actor=by,
        epoch=int(time.time()),
    )


def agent_pr(**kwargs):
    payload = pr_payload(**kwargs)
    payload["pull_request"]["user"] = {"login": "claude[bot]", "id": 999, "avatar_url": ""}
    return payload


def pr_entity():
    return ExternalEntity.objects.get(kind=EntityKind.PULL_REQUEST)


@pytest.mark.django_db
class TestDetection:
    def test_login_trailer_and_co_author(self, agents, workspace):
        claude, codex = agents["claude"], agents["codex"]

        def found(**kwargs):
            result = detect_agent(workspace.id, **kwargs)
            return (result["agent"].slug, result["via"]) if result else None

        assert found(login="claude[bot]") == ("claude", "login")
        assert found(login="CLAUDE") == ("claude", "login")
        assert found(login="@codex-agent[bot]") == ("codex", "login")
        assert found(login="octo", texts=["Fixes SBX-1\n\nPlane-Agent: codex"]) == ("codex", "trailer")
        assert found(login="octo", texts=["Plane-Agent: Claude"]) == ("claude", "trailer")
        assert found(texts=["Body\n\nCo-authored-by: Claude <noreply@example.test>"]) == ("claude", "co-author")
        assert found(texts=["x\n\nCo-authored-by: Bot <41898282+codex-agent[bot]@users.noreply.github.com>"]) == (
            "codex",
            "co-author",
        )
        # The author login wins over trailers.
        assert found(login="claude[bot]", texts=["Plane-Agent: codex"]) == ("claude", "login")
        assert found(login="octo", texts=["Co-authored-by: Alice <alice@example.test>", "Plane-Agent: nobody"]) is None
        assert found(login="octo", texts=["```\nPlane-Agent: claude\n```"]) is None
        assert claude.slug == "claude" and codex.slug == "codex"

    def test_inactive_agents_and_empty_workspaces(self, agents, workspace):
        update_agent(agents["claude"], is_active=False)
        assert detect_agent(workspace.id, login="claude[bot]") is None
        assert detect_agent(None, login="claude[bot]") is None


@pytest.mark.django_db
class TestPullRequests:
    def test_agent_login_attributes_and_acts_as_agent(self, agents, github_client):  # noqa: F811
        issue = agents["issues"][0]
        run(agents, "pull_request", agent_pr(title="SBX-1 login"))

        entity = pr_entity()
        assert entity.data["agent"] == {
            "id": str(agents["claude"].id),
            "slug": "claude",
            "name": "Claude",
            "via": "login",
        }
        assert attributed_agent(entity) == agents["claude"]

        bot = agents["claude"].bot_user
        linked = IssueActivity.objects.get(field="github", verb="linked", issue=issue)
        assert linked.actor == bot
        automated = IssueActivity.objects.get(field="github", verb="automated", issue=issue)
        assert automated.actor == bot and automated.comment == "pull request #12 opened → In Progress"
        issue.refresh_from_db()
        assert issue.state.name == "In Progress"

    def test_dispatcher_is_assigned_not_the_mapped_login(self, agents, github_client, workspace, seen):  # noqa: F811
        issue, claude = agents["issues"][0], agents["claude"]
        # Someone mapped the agent's GitHub login to a person: they must not be assigned.
        mapped = person(workspace, agents["project"], "mapped")
        IntegrationUserAccount.objects.create(user=mapped, external_user_id=999, login="claude[bot]")
        lead = person(workspace, agents["project"], "lead")
        IssueAssignee.objects.create(issue=issue, assignee=claude.bot_user, project_id=issue.project_id)
        dispatched(issue, lead, claude.bot_user_id)

        run(agents, "pull_request", agent_pr(title="SBX-1 login"))

        assert assignees(issue) == sorted([claude.bot_user.username, "lead"])
        assert "mapped" not in assignees(issue)

    def test_owner_when_no_dispatcher_and_agent_bot_assigned_quietly(
        self,
        agents,
        github_client,  # noqa: F811
        seen,
        django_capture_on_commit_callbacks,  # noqa: F811
    ):
        issue, claude = agents["issues"][0], agents["claude"]
        with django_capture_on_commit_callbacks(execute=True):
            run(agents, "pull_request", agent_pr(title="SBX-1 login"))
        assert assignees(issue) == sorted([claude.bot_user.username, "owner"])
        # The agent is now in the queue, without a work_item.assigned_to_agent event (no re-dispatch).
        row = IntegrationAgentAssignment.objects.get(issue=issue, released_at__isnull=True)
        assert row.agent == claude and row.reason == "assignee"
        from plane.integrations.agents.queue import reconcile

        with django_capture_on_commit_callbacks(execute=True):
            assert reconcile(issue.id) == []
        assert seen == []

    def test_nobody_without_dispatcher_owner_or_bot(self, agents, github_client, workspace):  # noqa: F811
        claude = agents["claude"]
        claude.owner = None
        claude.save(update_fields=["owner"])
        update_settings(workspace.id, {"agent_assign_on_pr": False})
        run(agents, "pull_request", agent_pr(title="SBX-1 login"))
        assert assignees(agents["issues"][0]) == []

    def test_existing_person_and_auto_assign_off(self, agents, github_client, workspace):  # noqa: F811
        first, second = agents["issues"][0], agents["issues"][1]
        dev = person(workspace, agents["project"], "dev")
        IssueAssignee.objects.create(issue=first, assignee=dev, project_id=first.project_id)
        update_settings(workspace.id, {"auto_assign_author": False})
        run(agents, "pull_request", agent_pr(title="SBX-1 and SBX-2"))
        # A person is already on SBX-1; auto-assign off keeps people off SBX-2. The agent joins both.
        bot = agents["claude"].bot_user.username
        assert assignees(first) == sorted(["dev", bot])
        assert assignees(second) == [bot]

    def test_other_agent_already_assigned(self, agents, github_client):  # noqa: F811
        issue = agents["issues"][0]
        IssueAssignee.objects.create(issue=issue, assignee=agents["codex"].bot_user, project_id=issue.project_id)
        run(agents, "pull_request", agent_pr(title="SBX-1 login"))
        # The item already has an agent: Claude isn't added, but a person is.
        assert assignees(issue) == sorted([agents["codex"].bot_user.username, "owner"])

    def test_label_dispatch(self, agents, github_client, workspace):  # noqa: F811
        issue = agents["issues"][0]
        lead = person(workspace, agents["project"], "lead")
        label = Label.objects.create(name="agent:ready", project=agents["project"], workspace=workspace)
        IssueLabel.objects.create(issue=issue, label=label, project_id=issue.project_id)
        IntegrationAgentAssignment.objects.create(
            workspace=workspace, project=agents["project"], issue=issue, agent=None, reason="label"
        )
        dispatched(issue, lead, label.id, field="labels")
        assert dispatcher_for(issue, agents["claude"]) == lead

    def test_trailer_from_a_person_account(self, agents, github_client, workspace):  # noqa: F811
        issue = agents["issues"][0]
        IntegrationUserAccount.objects.create(user=agents["user"], external_user_id=321, login="octo")
        run(agents, "pull_request", pr_payload(title="SBX-1 login", body="Plane-Agent: claude"))
        assert pr_entity().data["agent"]["via"] == "trailer"
        # Not the GitHub author (octo -> the test user): the owner who runs the agent.
        assert "owner" in assignees(issue)
        assert agents["user"].username not in assignees(issue)

        # Dropping the trailer drops the attribution on the next event.
        run(
            agents,
            "pull_request",
            pr_payload("edited", title="SBX-1 login", body="", updated_at="2026-12-10T11:00:00Z"),
        )
        assert "agent" not in pr_entity().data
        assert attributed_agent(pr_entity()) is None

    def test_review_moves_as_agent(self, agents, github_client, workspace):  # noqa: F811
        from plane.db.models import State
        from plane.integrations.models import PRAutomationRule

        review = State.objects.create(name="In Review", project=agents["project"], group="started", sequence=99)
        PRAutomationRule.objects.create(project=agents["project"], event="approved", target_state=review)
        run(agents, "pull_request", agent_pr(title="SBX-1 login"))
        payload = agent_pr(title="SBX-1 login")
        payload["action"] = "submitted"
        payload["review"] = {"state": "APPROVED", "user": {"login": "reviewer"}, "submitted_at": "2026-12-10T10:30Z"}
        with patch("plane.integrations.github.pr_automation.check_ready_to_merge"):
            run(agents, "pull_request_review", payload)
        moved = IssueActivity.objects.filter(field="github", verb="automated", comment__contains="approved").get()
        assert moved.actor == agents["claude"].bot_user
        assert "agent" in pr_entity().data  # review payloads keep the attribution

    def test_deactivated_agent_falls_back_to_github_bot(self, agents, github_client):  # noqa: F811
        run(agents, "pull_request", agent_pr(title="SBX-1 login"))
        entity = pr_entity()
        update_agent(agents["claude"], is_active=False)
        entity.refresh_from_db()
        assert attributed_agent(entity) is None
        assert actor_for(entity, agents["installation"].bot_user) == agents["installation"].bot_user


@pytest.mark.django_db
class TestHumanRegression:
    @pytest.mark.parametrize("mode", ["linear", "plane"])
    def test_human_pr_unchanged(self, agents, github_client, workspace, mode):  # noqa: F811
        update_settings(workspace.id, {"magic_word_mode": mode})
        IntegrationUserAccount.objects.create(user=agents["user"], external_user_id=321, login="octo")
        title = "SBX-1 login" if mode == "linear" else "[SBX-1] login"
        run(agents, "pull_request", pr_payload(title=title))

        entity = pr_entity()
        assert "agent" not in entity.data
        issue = agents["issues"][0]
        bot = agents["installation"].bot_user
        assert IssueActivity.objects.get(field="github", verb="linked", issue=issue).actor == bot
        assert IssueActivity.objects.get(field="github", verb="automated", issue=issue).actor == bot
        assert assignees(issue) == [agents["user"].username]
        assert IntegrationAgentAssignment.objects.count() == 0
        assert _serialize_pr(WorkItemExternalLink.objects.get())["agent"] is None

    def test_human_author_assigned_only_when_unassigned(self, agents, github_client, workspace):  # noqa: F811
        IntegrationUserAccount.objects.create(user=agents["user"], external_user_id=321, login="octo")
        issue = agents["issues"][0]
        IssueAssignee.objects.create(issue=issue, assignee=agents["claude"].bot_user, project_id=issue.project_id)
        run(agents, "pull_request", pr_payload(title="SBX-1 login"))
        # As before D2: an item with any assignee is left alone.
        assert assignees(issue) == [agents["claude"].bot_user.username]


@pytest.mark.django_db
class TestCommits:
    def test_co_authored_commit(self, agents, github_client):  # noqa: F811
        from .test_commits import commit, push

        message = "Fix login\n\nFixes SBX-1\n\nCo-authored-by: Claude <noreply@example.test>"
        push(agents, "feature", [commit("a" * 40, message)])
        entity = ExternalEntity.objects.get(kind=EntityKind.COMMIT)
        assert entity.data["agent"]["via"] == "co-author"
        issue = agents["issues"][0]
        bot = agents["claude"].bot_user
        assert IssueActivity.objects.get(field="github", verb="linked", issue=issue).actor == bot
        assert IssueActivity.objects.get(field="github", verb="automated", issue=issue).actor == bot
        assert "owner" in assignees(issue)

    def test_human_commit_unchanged(self, agents, github_client):  # noqa: F811
        from .test_commits import commit, push

        push(agents, "feature", [commit("b" * 40, "Fixes SBX-1")])
        assert "agent" not in ExternalEntity.objects.get(kind=EntityKind.COMMIT).data
        issue = agents["issues"][0]
        assert IssueActivity.objects.get(field="github", verb="linked", issue=issue).actor == (
            agents["installation"].bot_user
        )


@pytest.mark.django_db
class TestResponses:
    def test_development_api_public_and_context(self, agents, github_client, session_client, workspace):  # noqa: F811
        run(agents, "pull_request", agent_pr(title="SBX-1 login"))
        issue = agents["issues"][0]
        expected = {"id": str(agents["claude"].id), "slug": "claude", "name": "Claude", "via": "login"}

        base = f"/api/integrations/workspaces/{workspace.slug}/projects/{issue.project_id}"
        url = f"{base}/issues/{issue.id}/development/"
        with patch("plane.integrations.api.development.is_github_integration_enabled", return_value=True):
            body = session_client.get(url).json()
        assert body["links"][0]["entity"]["agent"] == expected

        assert _serialize_pr(WorkItemExternalLink.objects.get())["agent"] == expected

        with patch("plane.integrations.agents.context.is_github_integration_enabled", return_value=True):
            bundle = build_work_context(issue, sections={"development"}, review_threads=False)
        assert bundle["development"]["pull_requests"][0]["agent"] == expected


@pytest.mark.django_db
class TestPreview:
    def test_reports_attribution_and_assignment(self, agents, workspace, create_user):
        result = preview_links(
            workspace, create_user, title="SBX-1 login", body="Plane-Agent: claude", commits=["Fixes SBX-2"]
        )
        agent = result["pull_request"]["agent"]
        assert (agent["slug"], agent["via"]) == ("claude", "trailer") and "Claude" in agent["effect"]
        assert result["pull_request"]["links"][0]["assign"] == {"person": "owner", "agent": True}
        assert result["commits"][0]["agent"] is None
        assert "assign" not in result["commits"][0]["links"][0]

        by_login = preview_links(workspace, create_user, title="SBX-1", author="claude[bot]")
        assert by_login["pull_request"]["agent"]["via"] == "login"

    def test_human_preview_has_no_attribution(self, agents, workspace, create_user):
        result = preview_links(workspace, create_user, title="SBX-1 login", author="octo")
        assert result["pull_request"]["agent"] is None
        assert "assign" not in result["pull_request"]["links"][0]
        assert not any("attribut" in warning for warning in result["warnings"])

    def test_agent_caller_without_attribution_is_warned(self, agents, workspace):
        bot = agents["claude"].bot_user
        result = preview_links(workspace, bot, title="SBX-1 login", author="octo")
        assert any("Plane-Agent: claude" in warning for warning in result["warnings"])
        ok = preview_links(workspace, bot, title="SBX-1 login", author="claude[bot]")
        assert not any("Plane-Agent" in warning for warning in ok["warnings"])


@pytest.mark.django_db
def test_agent_draft_pr_carries_trailer(agents):
    assert _draft_body("SBX-1", agents["claude"].bot_user) == "Plane: closes SBX-1\nPlane-Agent: claude"
    assert _draft_body("SBX-1", agents["user"]) == "Plane: closes SBX-1"
