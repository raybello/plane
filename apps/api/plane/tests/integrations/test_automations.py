# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""G1: Project-scoped automation rules engine and execution log (F7.1, F7.2)."""

from unittest.mock import MagicMock, patch

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from plane.db.models import (
    Cycle,
    CycleIssue,
    Issue,
    IssueActivity,
    IssueAssignee,
    IssueComment,
    IssueLabel,
    Label,
    Module,
    ModuleIssue,
    Project,
    ProjectMember,
    State,
    User,
    WorkspaceMember,
)
from plane.integrations.bot import get_or_create_github_bot
from plane.integrations.constants import (
    AutomationActionType,
    AutomationExecutionStatus,
    AutomationTrigger,
    EntityKind,
    LinkType,
    Provider,
)
from plane.integrations.events.registry import EventContext, dispatch
from plane.integrations.models import (
    ExternalEntity,
    ExternalUserMapping,
    IntegrationAutomationExecution,
    IntegrationAutomationRule,
    IntegrationInstallation,
    IntegrationRepository,
    WorkItemExternalLink,
)

from .test_linking import pr_payload
from .test_pr_automation import at, fire, review_payload


@pytest.fixture(autouse=True)
def quiet(settings):
    settings.WEB_URL = "https://plane.example.test"
    with patch("plane.bgtasks.issue_activities_task.issue_activity.delay"):
        yield


@pytest.fixture
def github_client():
    client = MagicMock()
    client.post.return_value = {"id": 1}
    client.paginate.return_value = []

    def fake_get(path, **_kwargs):
        if "/pulls/" in path:
            number = int(path.rstrip("/").split("/")[-1])
            return {
                "id": 1000 + number,
                "node_id": f"PR_{number}",
                "number": number,
                "state": "open",
                "draft": False,
                "head": {"ref": "feat/AUT-1-pay", "sha": f"sha{number:04d}"},
                "base": {"ref": "main"},
                "mergeable_state": "blocked",
            }
        return {}

    client.get.side_effect = fake_get
    with (
        patch("plane.integrations.github.pull_requests.GitHubClient.for_installation", return_value=client),
        patch("plane.integrations.github.pr_automation.GitHubClient.for_installation", return_value=client),
        patch("plane.integrations.github.checks.GitHubClient.for_installation", return_value=client),
    ):
        yield client


@pytest.fixture
def env(workspace, create_user):
    project = Project.objects.create(name="Automations", identifier="AUT", workspace=workspace, created_by=create_user)
    ProjectMember.objects.create(project=project, member=create_user, role=20)
    states = {
        name: State.objects.create(name=name, project=project, group=group, sequence=seq)
        for seq, (name, group) in enumerate(
            [
                ("Todo", "unstarted"),
                ("In Progress", "started"),
                ("In Review", "started"),
                ("QA", "started"),
                ("Done", "completed"),
                ("Cancelled", "cancelled"),
            ],
            start=1,
        )
    }
    label_bug = Label.objects.create(name="bug", color="#ff0000", project=project, workspace=workspace)
    label_qa = Label.objects.create(name="needs-qa", color="#00aa00", project=project, workspace=workspace)
    cycle = Cycle.objects.create(
        name="Sprint 1", project=project, workspace=workspace, owned_by=create_user, start_date=timezone.now()
    )
    module = Module.objects.create(name="Checkout", project=project, workspace=workspace)
    issue = Issue.objects.create(name="Payment flow", project=project, state=states["Todo"])
    installation = IntegrationInstallation.objects.create(
        workspace=workspace,
        external_installation_id=88,
        account_id=600,
        account_login="acme",
        bot_user=get_or_create_github_bot(workspace),
    )
    repository = IntegrationRepository.objects.create(
        installation=installation,
        workspace=workspace,
        external_repo_id=1,
        full_name="acme/web",
        html_url="https://github.com/acme/web",
    )
    other_repo = IntegrationRepository.objects.create(
        installation=installation,
        workspace=workspace,
        external_repo_id=2,
        full_name="acme/mobile",
        html_url="https://github.com/acme/mobile",
    )
    return {
        "workspace": workspace,
        "user": create_user,
        "project": project,
        "states": states,
        "labels": {"bug": label_bug, "needs-qa": label_qa},
        "cycle": cycle,
        "module": module,
        "issue": issue,
        "installation": installation,
        "repo": repository,
        "other_repo": other_repo,
    }


def _open_linked_pr(
    env, *, number=42, branch="feat/AUT-1-pay", base="main", draft=False, labels=None, author="octocat"
):
    payload = pr_payload(
        action="opened",
        number=number,
        title="AUT-1 Payment flow",
        body="Fixes AUT-1",
        branch=branch,
        draft=draft,
        updated_at=at(),
    )
    payload["pull_request"]["base"] = {"ref": base}
    payload["pull_request"]["user"] = {"login": author, "id": 99, "avatar_url": ""}
    payload["pull_request"]["labels"] = [{"name": name} for name in (labels or [])]
    payload["pull_request"]["head"]["sha"] = f"sha{number:04d}"
    fire(env, "pull_request", payload)
    return ExternalEntity.objects.get(repository=env["repo"], kind=EntityKind.PULL_REQUEST, number=number)


@pytest.mark.django_db
class TestAutomationTriggersAndActions:
    def test_pr_opened_all_actions_and_template_comment(self, env, github_client):
        ExternalUserMapping.objects.create(
            workspace=env["workspace"],
            provider=Provider.GITHUB,
            host="github.com",
            external_user_id=99,
            login="octocat",
            user=env["user"],
        )
        rule = IntegrationAutomationRule.objects.create(
            project=env["project"],
            name="PR opened full workflow",
            trigger_type=AutomationTrigger.PR_OPENED,
            actions=[
                {"type": AutomationActionType.SET_STATE, "state_id": str(env["states"]["In Review"].id)},
                {"type": AutomationActionType.ADD_LABEL, "label_id": str(env["labels"]["needs-qa"].id)},
                {"type": AutomationActionType.ADD_LABEL, "label_name": "auto-created"},
                {"type": AutomationActionType.ASSIGN, "assignee_id": "pr_author"},
                {"type": AutomationActionType.ADD_TO_CYCLE, "cycle_id": str(env["cycle"].id)},
                {"type": AutomationActionType.ADD_TO_MODULE, "module_id": str(env["module"].id)},
                {
                    "type": AutomationActionType.COMMENT,
                    "body": "PR #{pr_number} ({pr_title}) by @{author} in {repo} -> {base_branch}\n{pr_url}",
                },
            ],
        )

        entity = _open_linked_pr(env, number=42, base="main", author="octocat")
        issue = Issue.objects.get(pk=env["issue"].pk)

        assert issue.state_id == env["states"]["In Review"].id
        assert IssueLabel.objects.filter(issue=issue, label=env["labels"]["needs-qa"]).exists()
        assert IssueLabel.objects.filter(issue=issue, label__name="auto-created").exists()
        assert IssueAssignee.objects.filter(issue=issue, assignee=env["user"]).exists()
        assert CycleIssue.objects.filter(issue=issue, cycle=env["cycle"]).exists()
        assert ModuleIssue.objects.filter(issue=issue, module=env["module"]).exists()

        comments = list(IssueComment.objects.filter(issue=issue))
        assert len(comments) == 1
        assert comments[0].actor_id == env["installation"].bot_user_id
        assert "PR #42 (AUT-1 Payment flow) by @octocat in acme/web -&gt; main" in comments[0].comment_html
        assert entity.url in comments[0].comment_html

        exec_log = IntegrationAutomationExecution.objects.get(rule=rule, issue=issue)
        assert exec_log.status == AutomationExecutionStatus.SUCCEEDED
        assert exec_log.trigger_event == AutomationTrigger.PR_OPENED
        assert len(exec_log.actions_applied) == 7
        assert exec_log.error == ""
        assert IssueActivity.objects.filter(issue=issue, verb="automated").exists()

    def test_pr_lifecycle_triggers(self, env, github_client):
        triggers_to_labels = {
            AutomationTrigger.PR_DRAFT_OPENED: "t-draft",
            AutomationTrigger.PR_READY_FOR_REVIEW: "t-ready",
            AutomationTrigger.REVIEW_REQUESTED: "t-rev-req",
            AutomationTrigger.REVIEW_CHANGES_REQUESTED: "t-changes",
            AutomationTrigger.REVIEW_APPROVED: "t-approved",
            AutomationTrigger.PR_CLOSED: "t-closed",
            AutomationTrigger.PR_REOPENED: "t-reopened",
            AutomationTrigger.PR_MERGED: "t-merged",
        }
        for trigger, lbl in triggers_to_labels.items():
            IntegrationAutomationRule.objects.create(
                project=env["project"],
                name=f"Rule {trigger}",
                trigger_type=trigger,
                actions=[{"type": AutomationActionType.ADD_LABEL, "label_name": lbl}],
            )

        _open_linked_pr(env, number=50, draft=True)
        for action, extra in [
            ("ready_for_review", {"draft": False}),
            ("review_requested", {"draft": False}),
        ]:
            payload = pr_payload(
                action=action, number=50, title="AUT-1 Payment flow", body="Fixes AUT-1", updated_at=at(), **extra
            )
            fire(env, "pull_request", payload)

        rev_changes = review_payload("changes_requested", number=50)
        rev_changes["pull_request"]["title"] = "AUT-1 Payment flow"
        rev_changes["pull_request"]["body"] = "Fixes AUT-1"
        rev_changes["pull_request"]["updated_at"] = at()
        fire(env, "pull_request_review", rev_changes)

        rev_approved = review_payload("approved", number=50)
        rev_approved["pull_request"]["title"] = "AUT-1 Payment flow"
        rev_approved["pull_request"]["body"] = "Fixes AUT-1"
        rev_approved["pull_request"]["updated_at"] = at()
        fire(env, "pull_request_review", rev_approved)

        fire(
            env,
            "pull_request",
            pr_payload(
                action="closed",
                number=50,
                title="AUT-1 Payment flow",
                body="Fixes AUT-1",
                state="closed",
                merged=False,
                updated_at=at(),
            ),
        )
        fire(
            env,
            "pull_request",
            pr_payload(
                action="reopened",
                number=50,
                title="AUT-1 Payment flow",
                body="Fixes AUT-1",
                state="open",
                updated_at=at(),
            ),
        )
        fire(
            env,
            "pull_request",
            pr_payload(
                action="closed",
                number=50,
                title="AUT-1 Payment flow",
                body="Fixes AUT-1",
                state="closed",
                merged=True,
                updated_at=at(),
            ),
        )

        applied_labels = set(IssueLabel.objects.filter(issue=env["issue"]).values_list("label__name", flat=True))
        assert set(triggers_to_labels.values()).issubset(applied_labels)

    def test_pr_label_added_and_removed_triggers(self, env, github_client):
        IntegrationAutomationRule.objects.create(
            project=env["project"],
            name="On urgent label added",
            trigger_type=AutomationTrigger.PR_LABEL_ADDED,
            conditions={"label_name": "urgent"},
            actions=[{"type": AutomationActionType.ADD_LABEL, "label_id": str(env["labels"]["bug"].id)}],
        )
        IntegrationAutomationRule.objects.create(
            project=env["project"],
            name="On urgent label removed",
            trigger_type=AutomationTrigger.PR_LABEL_REMOVED,
            conditions={"label_name": "urgent"},
            actions=[{"type": AutomationActionType.COMMENT, "body": "Removed label {label} from #{pr_number}"}],
        )

        _open_linked_pr(env, number=60)

        # Unrelated label should not match
        other_lbl_payload = pr_payload(
            action="labeled", number=60, title="AUT-1 Payment flow", body="Fixes AUT-1", updated_at=at()
        )
        other_lbl_payload["label"] = {"name": "docs"}
        fire(env, "pull_request", other_lbl_payload)
        assert not IssueLabel.objects.filter(issue=env["issue"], label=env["labels"]["bug"]).exists()

        # Matching label added
        add_payload = pr_payload(
            action="labeled", number=60, title="AUT-1 Payment flow", body="Fixes AUT-1", updated_at=at()
        )
        add_payload["label"] = {"name": "Urgent"}
        add_payload["pull_request"]["labels"] = [{"name": "Urgent"}]
        fire(env, "pull_request", add_payload)
        assert IssueLabel.objects.filter(issue=env["issue"], label=env["labels"]["bug"]).exists()

        # Matching label removed
        rem_payload = pr_payload(
            action="unlabeled", number=60, title="AUT-1 Payment flow", body="Fixes AUT-1", updated_at=at()
        )
        rem_payload["label"] = {"name": "urgent"}
        rem_payload["pull_request"]["labels"] = []
        fire(env, "pull_request", rem_payload)
        comment = IssueComment.objects.filter(issue=env["issue"]).first()
        assert comment is not None
        assert "Removed label urgent from #60" in comment.comment_html

    def test_check_passed_and_failed_triggers(self, env, github_client):
        IntegrationAutomationRule.objects.create(
            project=env["project"],
            name="Checks passed -> QA",
            trigger_type=AutomationTrigger.CHECK_PASSED,
            actions=[{"type": AutomationActionType.SET_STATE, "state_id": str(env["states"]["QA"].id)}],
        )
        IntegrationAutomationRule.objects.create(
            project=env["project"],
            name="Checks failed -> label",
            trigger_type=AutomationTrigger.CHECK_FAILED,
            actions=[{"type": AutomationActionType.ADD_LABEL, "label_name": "ci-failed"}],
        )

        entity = _open_linked_pr(env, number=70)
        sha = entity.data["head_sha"]

        # check_run failure (via check_run.completed)
        github_client.paginate.return_value = [{"name": "pytest", "status": "completed", "conclusion": "failure"}]
        fire(
            env,
            "check_run",
            {
                "action": "completed",
                "repository": {"id": env["repo"].external_repo_id, "full_name": env["repo"].full_name},
                "check_run": {"head_sha": sha, "conclusion": "failure", "pull_requests": [{"number": 70}]},
            },
        )
        assert IssueLabel.objects.filter(issue=env["issue"], label__name="ci-failed").exists()

        # check_suite success
        github_client.paginate.return_value = [{"name": "pytest", "status": "completed", "conclusion": "success"}]
        fire(
            env,
            "check_suite",
            {
                "action": "completed",
                "repository": {"id": env["repo"].external_repo_id, "full_name": env["repo"].full_name},
                "check_suite": {"head_sha": sha, "conclusion": "success", "pull_requests": [{"number": 70}]},
            },
        )
        assert Issue.objects.get(pk=env["issue"].pk).state_id == env["states"]["QA"].id

        # status event failure
        IntegrationAutomationRule.objects.create(
            project=env["project"],
            name="Status failed -> comment",
            trigger_type=AutomationTrigger.CHECK_FAILED,
            actions=[{"type": AutomationActionType.COMMENT, "body": "CI failed on #{pr_number}"}],
        )
        github_client.paginate.return_value = []
        github_client.get.side_effect = lambda path, **_kw: (
            {"statuses": [{"context": "ci/build", "state": "failure"}]} if path.endswith("/status") else {}
        )
        fire(
            env,
            "status",
            {
                "sha": sha,
                "state": "failure",
                "context": "ci/build",
                "repository": {"id": env["repo"].external_repo_id, "full_name": env["repo"].full_name},
            },
        )
        assert IssueComment.objects.filter(issue=env["issue"], comment_html__contains="CI failed on #70").exists()


@pytest.mark.django_db
class TestAutomationConditionsAndResilience:
    def test_conditions_repo_branch_regex_labels_author(self, env, github_client):
        # Exact base branch + repo + author + PR labels
        IntegrationAutomationRule.objects.create(
            project=env["project"],
            name="Release branch rule",
            trigger_type=AutomationTrigger.PR_OPENED,
            conditions={
                "repository_id": str(env["repo"].id),
                "base_branch": r"release/.*",
                "base_branch_is_regex": True,
                "labels": ["hotfix"],
                "author_login": "release-bot",
            },
            actions=[{"type": AutomationActionType.ADD_LABEL, "label_name": "matched-release"}],
        )
        # Non-matching repo
        IntegrationAutomationRule.objects.create(
            project=env["project"],
            name="Other repo rule",
            trigger_type=AutomationTrigger.PR_OPENED,
            conditions={"repository_full_name": "acme/mobile"},
            actions=[{"type": AutomationActionType.ADD_LABEL, "label_name": "wrong-repo"}],
        )
        # Disabled rule
        IntegrationAutomationRule.objects.create(
            project=env["project"],
            name="Disabled rule",
            enabled=False,
            trigger_type=AutomationTrigger.PR_OPENED,
            actions=[{"type": AutomationActionType.ADD_LABEL, "label_name": "disabled-lbl"}],
        )

        # Does not match (wrong branch)
        _open_linked_pr(env, number=80, base="main", labels=["hotfix"], author="release-bot")
        assert not IssueLabel.objects.filter(issue=env["issue"], label__name="matched-release").exists()

        # Matches all conditions
        _open_linked_pr(env, number=81, base="release/1.2", labels=["Hotfix", "backend"], author="Release-Bot")
        names = set(IssueLabel.objects.filter(issue=env["issue"]).values_list("label__name", flat=True))
        assert "matched-release" in names
        assert "wrong-repo" not in names
        assert "disabled-lbl" not in names

    def test_relates_and_skipped_links_do_not_trigger(self, env, github_client):
        IntegrationAutomationRule.objects.create(
            project=env["project"],
            name="Should not run on relates",
            trigger_type=AutomationTrigger.PR_OPENED,
            actions=[{"type": AutomationActionType.ADD_LABEL, "label_name": "should-not-exist"}],
        )
        payload = pr_payload(
            action="opened",
            number=82,
            title="Unrelated title",
            body="Relates to AUT-1",
            branch="feat/misc",
            updated_at=at(),
        )
        fire(env, "pull_request", payload)
        assert WorkItemExternalLink.objects.filter(issue=env["issue"], link_type=LinkType.RELATES).exists()
        assert not IssueLabel.objects.filter(issue=env["issue"], label__name="should-not-exist").exists()
        assert IntegrationAutomationExecution.objects.count() == 0

    def test_failing_rule_logs_error_and_does_not_crash_later_rules(self, env, github_client):
        bad_rule = IntegrationAutomationRule.objects.create(
            project=env["project"],
            name="Broken rule",
            priority=1,
            trigger_type=AutomationTrigger.PR_OPENED,
            actions=[{"type": AutomationActionType.SET_STATE, "state_id": "00000000-0000-0000-0000-000000000000"}],
        )
        good_rule = IntegrationAutomationRule.objects.create(
            project=env["project"],
            name="Good rule",
            priority=2,
            trigger_type=AutomationTrigger.PR_OPENED,
            actions=[{"type": AutomationActionType.ADD_LABEL, "label_name": "survived"}],
        )

        _open_linked_pr(env, number=83)

        bad_exec = IntegrationAutomationExecution.objects.get(rule=bad_rule)
        assert bad_exec.status == AutomationExecutionStatus.FAILED
        assert "does not belong to project" in bad_exec.error

        good_exec = IntegrationAutomationExecution.objects.get(rule=good_rule)
        assert good_exec.status == AutomationExecutionStatus.SUCCEEDED
        assert IssueLabel.objects.filter(issue=env["issue"], label__name="survived").exists()

    def test_unmapped_pr_author_records_skipped(self, env, github_client):
        rule = IntegrationAutomationRule.objects.create(
            project=env["project"],
            name="Assign author",
            trigger_type=AutomationTrigger.PR_OPENED,
            actions=[{"type": AutomationActionType.ASSIGN, "assignee_id": "pr_author"}],
        )
        _open_linked_pr(env, number=84, author="unknown-person")
        exec_log = IntegrationAutomationExecution.objects.get(rule=rule)
        assert exec_log.status == AutomationExecutionStatus.SKIPPED
        assert exec_log.actions_applied[0]["skipped_reason"] == "unmapped_pr_author"

    def test_explicit_assignee_and_delivery_retry_idempotency(self, env, github_client):
        teammate = User.objects.create(email="dev@plane.example.test", username="dev_user")
        WorkspaceMember.objects.create(workspace=env["workspace"], member=teammate, role=15)
        ProjectMember.objects.create(project=env["project"], member=teammate, role=15)

        IntegrationAutomationRule.objects.create(
            project=env["project"],
            name="Assign teammate & comment",
            trigger_type=AutomationTrigger.PR_OPENED,
            actions=[
                {"type": AutomationActionType.ASSIGN, "assignee_id": str(teammate.id)},
                {"type": AutomationActionType.COMMENT, "body": "Opened #{pr_number}"},
            ],
        )

        payload = pr_payload(
            action="opened",
            number=85,
            title="AUT-1 Payment flow",
            body="Fixes AUT-1",
            branch="feat/AUT-1-idempotent",
            updated_at=at(),
        )
        delivery = MagicMock(delivery_id="deliv-unique-1")
        for _ in range(2):
            ctx = EventContext(
                delivery=delivery,
                provider=Provider.GITHUB,
                host="github.com",
                event="pull_request",
                action="opened",
                payload=payload,
                installation=env["installation"],
            )
            assert dispatch(ctx)

        assert IssueAssignee.objects.filter(issue=env["issue"], assignee=teammate).count() == 1
        assert IssueComment.objects.filter(issue=env["issue"]).count() == 1


@pytest.mark.django_db
class TestAutomationAPI:
    def _client(self, user):
        client = APIClient()
        client.force_authenticate(user=user)
        return client

    def _base_url(self, env):
        return f"/api/integrations/workspaces/{env['workspace'].slug}/projects/{env['project'].id}/automations/"

    def test_permissions_workspace_admin_project_admin_and_member(self, env):
        member_user = User.objects.create(email="member@plane.example.test", username="member_user")
        WorkspaceMember.objects.create(workspace=env["workspace"], member=member_user, role=15)
        ProjectMember.objects.create(project=env["project"], member=member_user, role=15)

        project_admin_user = User.objects.create(email="padmin@plane.example.test", username="padmin_user")
        WorkspaceMember.objects.create(workspace=env["workspace"], member=project_admin_user, role=15)
        ProjectMember.objects.create(project=env["project"], member=project_admin_user, role=20)

        url = self._base_url(env)

        # Regular member -> 403 on GET, POST, executions
        member_client = self._client(member_user)
        assert member_client.get(url).status_code == 403
        assert member_client.post(url, {"name": "X"}, format="json").status_code == 403
        assert member_client.get(f"{url}executions/").status_code == 403

        # Project admin (non-workspace-admin) -> 200 GET, 201 POST
        padmin_client = self._client(project_admin_user)
        get_resp = padmin_client.get(url)
        assert get_resp.status_code == 200
        assert "options" in get_resp.data
        assert len(get_resp.data["triggers"]) == len(AutomationTrigger.choices)

        create_resp = padmin_client.post(
            url,
            {
                "name": "Auto QA on merge",
                "trigger_type": AutomationTrigger.PR_MERGED,
                "conditions": {"base_branch": "main"},
                "actions": [{"type": AutomationActionType.SET_STATE, "state_id": str(env["states"]["QA"].id)}],
            },
            format="json",
        )
        assert create_resp.status_code == 201
        rule_id = create_resp.data["id"]

        # Member still gets 403 on PATCH/DELETE
        assert member_client.patch(f"{url}{rule_id}/", {"enabled": False}, format="json").status_code == 403
        assert member_client.delete(f"{url}{rule_id}/").status_code == 403

        # Workspace admin can PATCH and DELETE
        ws_admin_client = self._client(env["user"])
        patch_resp = ws_admin_client.patch(
            f"{url}{rule_id}/",
            {"enabled": False, "priority": 5, "name": "Renamed rule"},
            format="json",
        )
        assert patch_resp.status_code == 200
        assert patch_resp.data["enabled"] is False
        assert patch_resp.data["priority"] == 5
        assert patch_resp.data["name"] == "Renamed rule"

        del_resp = ws_admin_client.delete(f"{url}{rule_id}/")
        assert del_resp.status_code == 204
        assert not IntegrationAutomationRule.objects.filter(pk=rule_id).exists()

    def test_validation_errors(self, env):
        client = self._client(env["user"])
        url = self._base_url(env)

        # Missing actions
        resp = client.post(
            url, {"name": "Empty", "trigger_type": AutomationTrigger.PR_OPENED, "actions": []}, format="json"
        )
        assert resp.status_code == 400

        # Invalid regex
        resp = client.post(
            url,
            {
                "name": "Bad regex",
                "trigger_type": AutomationTrigger.PR_OPENED,
                "conditions": {"base_branch": "[unclosed", "base_branch_is_regex": True},
                "actions": [{"type": AutomationActionType.ADD_LABEL, "label_name": "x"}],
            },
            format="json",
        )
        assert resp.status_code == 400

        # State from another project
        other_project = Project.objects.create(
            name="Other", identifier="OTH", workspace=env["workspace"], created_by=env["user"]
        )
        other_state = State.objects.create(name="OtherState", project=other_project, group="started")
        resp = client.post(
            url,
            {
                "name": "Cross project state",
                "trigger_type": AutomationTrigger.PR_OPENED,
                "actions": [{"type": AutomationActionType.SET_STATE, "state_id": str(other_state.id)}],
            },
            format="json",
        )
        assert resp.status_code == 400

    def test_executions_endpoint_filtering_and_pagination(self, env):
        rule_a = IntegrationAutomationRule.objects.create(
            project=env["project"],
            name="Rule A",
            trigger_type=AutomationTrigger.PR_OPENED,
            actions=[{"type": AutomationActionType.ADD_LABEL, "label_name": "a"}],
        )
        rule_b = IntegrationAutomationRule.objects.create(
            project=env["project"],
            name="Rule B",
            trigger_type=AutomationTrigger.PR_MERGED,
            actions=[{"type": AutomationActionType.ADD_LABEL, "label_name": "b"}],
        )
        IntegrationAutomationExecution.objects.create(
            rule=rule_a,
            workspace=env["workspace"],
            project=env["project"],
            issue=env["issue"],
            trigger_event=AutomationTrigger.PR_OPENED,
            status=AutomationExecutionStatus.SUCCEEDED,
            actions_applied=[{"type": "add_label", "changed": True}],
        )
        IntegrationAutomationExecution.objects.create(
            rule=rule_b,
            workspace=env["workspace"],
            project=env["project"],
            issue=env["issue"],
            trigger_event=AutomationTrigger.PR_MERGED,
            status=AutomationExecutionStatus.FAILED,
            error="boom",
        )

        client = self._client(env["user"])
        exec_url = f"{self._base_url(env)}executions/"

        all_resp = client.get(exec_url)
        assert all_resp.status_code == 200
        assert all_resp.data["total"] == 2
        assert len(all_resp.data["executions"]) == 2
        assert all_resp.data["executions"][0]["issue"]["key"] == f"AUT-{env['issue'].sequence_id}"

        by_rule = client.get(f"{exec_url}?rule_id={rule_a.id}")
        assert by_rule.status_code == 200
        assert by_rule.data["total"] == 1
        assert by_rule.data["executions"][0]["rule_name"] == "Rule A"

        by_status = client.get(f"{exec_url}?status=failed")
        assert by_status.status_code == 200
        assert by_status.data["total"] == 1
        assert by_status.data["executions"][0]["error"] == "boom"

        paged = client.get(f"{exec_url}?limit=1&offset=1")
        assert paged.status_code == 200
        assert paged.data["total"] == 2
        assert len(paged.data["executions"]) == 1
