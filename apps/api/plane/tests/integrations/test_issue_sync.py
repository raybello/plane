# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""D1: GitHub Issues <-> Plane work item sync."""

from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from django.utils import timezone

from plane.db.models import (
    Issue,
    IssueAssignee,
    IssueLabel,
    Label,
    Module,
    ModuleIssue,
    Project,
    ProjectMember,
    State,
)
from plane.integrations.bot import get_or_create_github_bot
from plane.integrations.constants import Provider
from plane.integrations.events.registry import EventContext, dispatch
from plane.integrations.github import issue_sync
from plane.integrations.github.markup import clean_github_html, html_to_markdown
from plane.integrations.models import (
    ExternalEntity,
    IntegrationInstallation,
    IntegrationRepoProjectMapping,
    IntegrationRepository,
    IntegrationUserAccount,
    SyncRecord,
    WorkItemExternalLink,
)


@pytest.fixture(autouse=True)
def quiet(settings):
    settings.WEB_URL = "https://plane.example.test"
    # Outbound runs on commit, which never happens inside a test transaction; tests call it directly.
    with patch("plane.bgtasks.issue_activities_task.issue_activity.delay"):
        yield


class FakeGitHub:
    """Enough of the GitHub API for issue sync."""

    def __init__(self):
        self.issues = {}
        self.labels = []
        self.milestones = []
        self.calls = []
        self.next_number = 100

    def request(self, method, path, **kwargs):
        self.calls.append((method, path, kwargs.get("json")))
        if path == "/markdown":
            response = MagicMock()
            response.text = f"<p>{kwargs['json']['text']}</p>"
            return response
        return MagicMock()

    def paginate(self, path, params=None, item_key=None):
        if path.endswith("/labels"):
            return iter(self.labels)
        if path.endswith("/milestones"):
            return iter(self.milestones)
        return iter([])

    def post(self, path, json=None):
        self.calls.append(("POST", path, json))
        if path.endswith("/labels"):
            self.labels.append({"name": json["name"]})
            return json
        if path.endswith("/milestones"):
            milestone = {"title": json["title"], "number": len(self.milestones) + 1}
            self.milestones.append(milestone)
            return milestone
        if path.endswith("/comments"):
            return {"id": 5}
        if path.endswith("/issues"):
            self.next_number += 1
            issue = gh_issue(self.next_number, json["title"], body=json.get("body", ""))
            issue["labels"] = [{"name": name} for name in json.get("labels", [])]
            issue["assignees"] = [{"login": login} for login in json.get("assignees", [])]
            self.issues[self.next_number] = issue
            return issue
        return {}

    def patch(self, path, json=None):
        self.calls.append(("PATCH", path, json))
        number = int(path.rsplit("/", 1)[1])
        issue = self.issues.setdefault(number, gh_issue(number, "?"))
        for key, value in json.items():
            if key == "labels":
                issue["labels"] = [{"name": name} for name in value]
            elif key == "assignees":
                issue["assignees"] = [{"login": login} for login in value]
            elif key == "milestone":
                issue["milestone"] = {"title": next(m["title"] for m in self.milestones if m["number"] == value)}
            else:
                issue[key] = value
        issue["updated_at"] = (timezone.now() + timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        return issue


def gh_issue(number, title, body="", state="open", state_reason=None, labels=(), assignees=(), updated=None):
    return {
        "id": 9000 + number,
        "node_id": f"I_{number}",
        "number": number,
        "title": title,
        "body": body,
        "state": state,
        "state_reason": state_reason,
        "labels": [{"name": name, "color": "ff0000"} for name in labels],
        "assignees": [{"login": login, "id": 300 + i} for i, login in enumerate(assignees)],
        "milestone": None,
        "html_url": f"https://github.com/acme/web/issues/{number}",
        "user": {"login": "octo"},
        "updated_at": updated or "2026-12-10T10:00:00Z",
    }


@pytest.fixture
def github():
    fake = FakeGitHub()
    with patch("plane.integrations.github.client.GitHubClient.for_installation", return_value=fake):
        yield fake


@pytest.fixture
def env(workspace, create_user):
    project = Project.objects.create(name="Sandbox", identifier="SBX", workspace=workspace, created_by=create_user)
    ProjectMember.objects.create(project=project, member=create_user, role=20)
    states = {}
    for seq, (name, group) in enumerate(
        [("Todo", "unstarted"), ("Doing", "started"), ("Done", "completed"), ("Won't do", "cancelled")], 1
    ):
        states[name] = State.objects.create(name=name, project=project, group=group, sequence=seq, default=seq == 1)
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
    mapping = IntegrationRepoProjectMapping.objects.create(
        repository=repository,
        project=project,
        issue_sync_direction="bidirectional",
        issue_sync_trigger="all",
        state_map={"open": str(states["Todo"].id), "completed": str(states["Done"].id)},
    )
    return {"project": project, "states": states, "installation": installation, "mapping": mapping, "user": create_user}


def fire(env, action, issue, event="issues", **extra):
    ctx = EventContext(
        delivery=None,
        provider=Provider.GITHUB,
        host="github.com",
        event=event,
        action=action,
        payload={"action": action, "issue": issue, "repository": {"id": 1, "full_name": "acme/web"}, **extra},
        installation=env["installation"],
    )
    assert dispatch(ctx)
    return ctx


def synced_issue(number):
    return WorkItemExternalLink.objects.get(entity__number=number, entity__kind="issue").issue


@pytest.mark.unit
class TestMarkup:
    def test_github_html_is_cleaned_for_plane(self):
        html = (
            '<div class="markdown-heading"><h2 class="heading-element">Title</h2>'
            '<a class="anchor" href="#t"><svg/></a></div>'
            '<ul class="contains-task-list">'
            '<li class="task-list-item"><input type="checkbox" checked disabled> done</li>'
            '<li class="task-list-item"><input type="checkbox" disabled> todo</li></ul>'
        )
        cleaned = clean_github_html(html)
        assert "<h2>Title</h2>" in cleaned and "anchor" not in cleaned and "<svg" not in cleaned
        assert 'data-type="taskList"' in cleaned
        assert 'data-checked="true"' in cleaned and 'data-checked="false"' in cleaned

    def test_html_to_markdown(self):
        html = (
            "<h2>Plan</h2><p>Hello <strong>bold</strong> <em>it</em> <code>x()</code> "
            '<a href="https://x.test">link</a></p>'
            "<ul><li><p>one</p><ul><li><p>nested</p></li></ul></li><li><p>two</p></li></ul>"
            "<ol><li><p>first</p></li></ol>"
            '<ul data-type="taskList"><li data-type="taskItem" data-checked="true"><p>done</p></li></ul>'
            '<pre><code class="language-py">print(1)\n</code></pre><blockquote><p>quote</p></blockquote>'
            "<table><tr><th>a</th><th>b</th></tr><tr><td>1</td><td>2</td></tr></table>"
        )
        assert html_to_markdown(html) == (
            "## Plan\n\nHello **bold** _it_ `x()` [link](https://x.test)\n\n"
            "- one\n  - nested\n- two\n\n1. first\n\n- [x] done\n\n"
            "```py\nprint(1)\n```\n\n> quote\n\n| a | b |\n| --- | --- |\n| 1 | 2 |"
        )
        assert html_to_markdown("<p></p>") == ""


@pytest.mark.django_db
class TestInbound:
    def test_opened_issue_creates_work_item(self, env, github, create_user):
        IntegrationUserAccount.objects.create(user=create_user, external_user_id=300, login="octo")
        fire(
            env,
            "opened",
            gh_issue(1, "Crash on login", body="It **crashes**", labels=["bug", "priority: high"], assignees=["octo"]),
        )
        issue = synced_issue(1)
        assert issue.name == "Crash on login" and issue.state.name == "Todo" and issue.priority == "high"
        assert issue.description_html == "<p>It **crashes**</p>"  # rendered by GitHub's /markdown (faked)
        assert list(Label.objects.filter(label_issue__issue=issue).values_list("name", flat=True)) == ["bug"]
        assert list(IssueAssignee.objects.filter(issue=issue).values_list("assignee_id", flat=True)) == [create_user.id]
        assert issue.created_by == env["installation"].bot_user and issue.external_source == "github"
        assert any(call[1] == "/repos/acme/web/issues/1/comments" for call in github.calls)  # linkback

    def test_label_trigger(self, env, github):
        IntegrationRepoProjectMapping.objects.filter(pk=env["mapping"].pk).update(issue_sync_trigger="label")
        fire(env, "opened", gh_issue(2, "Not yet"))
        assert not WorkItemExternalLink.objects.exists()
        fire(env, "labeled", gh_issue(2, "Not yet", labels=["plane"], updated="2026-12-10T10:05:00Z"))
        assert synced_issue(2).name == "Not yet"
        assert not Label.objects.filter(name="plane").exists()  # trigger labels aren't copied

    def test_edits_close_reopen(self, env, github):
        fire(env, "opened", gh_issue(3, "Old"))
        fire(env, "edited", gh_issue(3, "New title", updated="2026-12-10T10:05:00Z"))
        assert synced_issue(3).name == "New title"
        fire(
            env,
            "closed",
            gh_issue(3, "New title", state="closed", state_reason="completed", updated="2026-12-10T10:06:00Z"),
        )
        assert synced_issue(3).state.name == "Done"
        fire(
            env,
            "closed",
            gh_issue(3, "New title", state="closed", state_reason="not_planned", updated="2026-12-10T10:07:00Z"),
        )
        assert synced_issue(3).state.name == "Won't do"  # no explicit mapping: first cancelled state
        fire(env, "reopened", gh_issue(3, "New title", updated="2026-12-10T10:08:00Z"))
        assert synced_issue(3).state.name == "Todo"

    def test_newer_plane_edit_wins_conflict(self, env, github):
        fire(env, "opened", gh_issue(4, "Original", updated="2020-01-01T10:00:00Z"))
        issue = synced_issue(4)
        issue.name = "Edited in Plane"
        issue.save()  # updated_at = now, later than the GitHub edit below
        fire(env, "edited", gh_issue(4, "Edited on GitHub", updated="2020-01-01T10:01:00Z"))
        assert synced_issue(4).name == "Edited in Plane"
        # ...and the Plane edit is still pending for outbound.
        changes = issue_sync.sync_outbound(synced_issue(4), client=github)
        assert changes == {"title": "Edited in Plane"}

    def test_milestone_becomes_module(self, env, github):
        issue = gh_issue(5, "M")
        issue["milestone"] = {"title": "v1.0"}
        fire(env, "opened", issue)
        assert ModuleIssue.objects.get(issue=synced_issue(5)).module.name == "v1.0"

    def test_deleted_on_github_unlinks_only(self, env, github):
        fire(env, "opened", gh_issue(6, "Bye"))
        work_item = synced_issue(6)
        fire(env, "deleted", gh_issue(6, "Bye"))
        assert Issue.objects.filter(pk=work_item.pk).exists()
        assert not WorkItemExternalLink.objects.exists()

    def test_inbound_only_mapping_ignores_plane_changes(self, env, github):
        IntegrationRepoProjectMapping.objects.filter(pk=env["mapping"].pk).update(issue_sync_direction="inbound")
        fire(env, "opened", gh_issue(7, "Read only"))
        issue = synced_issue(7)
        issue.name = "changed"
        issue.save()
        assert issue_sync.sync_outbound(issue, client=github) == {}


@pytest.mark.django_db
class TestOutbound:
    def test_plane_changes_are_pushed_once(self, env, github):
        fire(env, "opened", gh_issue(10, "Title", labels=["bug"]))
        issue = synced_issue(10)
        github.issues[10] = gh_issue(10, "Title", labels=["bug"])
        issue.name = "Renamed"
        issue.priority = "urgent"
        issue.state = env["states"]["Done"]
        issue.description_html = "<p>New <strong>body</strong></p>"
        issue.save()
        changes = issue_sync.sync_outbound(issue, client=github)
        assert set(changes) == {"title", "priority", "state", "body"}
        patch_call = [call for call in github.calls if call[0] == "PATCH"][-1][2]
        assert patch_call["title"] == "Renamed"
        assert patch_call["body"] == "New **body**"
        assert patch_call["state"] == "closed" and patch_call["state_reason"] == "completed"
        assert patch_call["labels"] == ["bug", "priority: urgent"]

        # Nothing changed since: no second call. And GitHub's echo webhook changes nothing in Plane.
        calls = len(github.calls)
        assert issue_sync.sync_outbound(Issue.objects.get(pk=issue.pk), client=github) == {}
        assert len(github.calls) == calls
        echo = dict(github.issues[10])
        fire(env, "edited", echo)
        assert synced_issue(10).name == "Renamed"
        assert SyncRecord.objects.get(issue=issue).last_error == ""

    def test_new_work_item_creates_github_issue(self, env, github):
        issue = Issue.objects.create(name="From Plane", project=env["project"], state=env["states"]["Todo"])
        assert issue_sync.sync_outbound(issue, client=github) == {"created": True}
        entity = ExternalEntity.objects.get(kind="issue")
        assert entity.number == 101 and WorkItemExternalLink.objects.get(issue=issue).link_type == "synced"
        # Its creation webhook arrives later and must not create a second work item.
        fire(env, "opened", github.issues[101])
        assert Issue.objects.filter(name="From Plane").count() == 1

    def test_label_trigger_outbound(self, env, github):
        IntegrationRepoProjectMapping.objects.filter(pk=env["mapping"].pk).update(issue_sync_trigger="label")
        issue = Issue.objects.create(name="Private", project=env["project"], state=env["states"]["Todo"])
        assert issue_sync.sync_outbound(issue, client=github) == {}
        label = Label.objects.create(name="github", project=env["project"])
        IssueLabel.objects.create(issue=issue, label=label, project=env["project"])
        assert issue_sync.sync_outbound(issue, client=github) == {"created": True}
        created = [call for call in github.calls if call[0] == "POST" and call[1] == "/repos/acme/web/issues"][0][2]
        assert "github" not in created["labels"]  # the trigger label stays in Plane

    def test_unmapped_github_assignees_are_kept(self, env, github, create_user):
        fire(env, "opened", gh_issue(11, "A", assignees=["stranger"]))
        issue = synced_issue(11)
        IntegrationUserAccount.objects.create(user=create_user, external_user_id=1, login="me")
        IssueAssignee.objects.create(issue=issue, assignee=create_user, project=env["project"])
        issue_sync.sync_outbound(issue, client=github)
        assert [call for call in github.calls if call[0] == "PATCH"][-1][2]["assignees"] == ["me", "stranger"]

    def test_module_becomes_milestone(self, env, github):
        fire(env, "opened", gh_issue(12, "A"))
        issue = synced_issue(12)
        module = Module.objects.create(name="Sprint 9", project=env["project"])
        ModuleIssue.objects.create(module=module, issue=issue, project=env["project"])
        issue_sync.sync_outbound(issue, client=github)
        assert github.milestones == [{"title": "Sprint 9", "number": 1}]
        assert [call for call in github.calls if call[0] == "PATCH"][-1][2]["milestone"] == 1


@pytest.mark.django_db
class TestSubIssues:
    def test_sub_issue_events_set_parent_and_parent_changes_go_out(self, env, github):
        fire(env, "opened", gh_issue(20, "Parent"))
        fire(env, "opened", gh_issue(21, "Child"))
        parent, child = synced_issue(20), synced_issue(21)
        ctx = EventContext(
            delivery=None,
            provider=Provider.GITHUB,
            host="github.com",
            event="sub_issues",
            action="sub_issue_added",
            payload={
                "action": "sub_issue_added",
                "parent_issue": gh_issue(20, "Parent"),
                "sub_issue": gh_issue(21, "Child"),
                "repository": {"id": 1, "full_name": "acme/web"},
            },
            installation=env["installation"],
        )
        dispatch(ctx)
        child.refresh_from_db()
        assert child.parent_id == parent.id
        assert issue_sync.sync_outbound(child, client=github) == {}  # nothing to echo back

        child.parent = None
        child.save()
        assert issue_sync.sync_outbound(child, client=github) == {"parent": None}
        assert github.calls[-1][:2] == ("DELETE", "/repos/acme/web/issues/20/sub_issue")


@pytest.mark.django_db
class TestIssueSyncApi:
    def test_mapping_crud_and_validation(self, env, session_client, workspace):
        url = f"/api/integrations/workspaces/{workspace.slug}/github/issue-sync/"
        body = session_client.get(url).json()
        assert body["mappings"][0]["direction"] == "bidirectional"
        assert body["projects"][0]["states"][0]["name"] == "Todo"

        other = Project.objects.create(name="Other", identifier="OTH", workspace=workspace)
        clash = session_client.post(
            url,
            {"repository_id": str(env["mapping"].repository_id), "project_id": str(other.id), "direction": "inbound"},
            format="json",
        )
        assert clash.status_code == 400  # one repo can feed only one project
        ok = session_client.post(
            url,
            {"repository_id": str(env["mapping"].repository_id), "project_id": str(other.id), "direction": "outbound"},
            format="json",
        )
        assert ok.status_code == 201

        detail = f"{url}{env['mapping'].id}/"
        bad_state = session_client.patch(detail, {"state_map": {"open": str(other.id)}}, format="json")
        assert bad_state.status_code == 400
        assert (
            session_client.patch(detail, {"field_map": {"milestone": "cycle"}}, format="json").json()["field_map"][
                "milestone"
            ]
            == "cycle"
        )
        assert session_client.delete(detail).status_code == 204

    def test_create_on_github_endpoint(self, env, session_client, workspace, github):
        issue = Issue.objects.create(name="Ship it", project=env["project"], state=env["states"]["Todo"])
        base = f"/api/integrations/workspaces/{workspace.slug}/projects/{env['project'].id}"
        url = f"{base}/issues/{issue.id}/github/create-issue/"
        response = session_client.post(url, {"mapping_id": str(env["mapping"].id)}, format="json")
        assert response.status_code == 201 and response.json()["number"] == 101
        assert session_client.post(url, {"mapping_id": str(env["mapping"].id)}, format="json").status_code == 400


@pytest.mark.django_db
def test_signal_schedules_outbound_only_for_outbound_projects(env):
    from plane.integrations import signals

    with patch.object(signals.transaction, "on_commit") as on_commit:
        signals.schedule_outbound(None, env["project"].id)
        assert on_commit.called
    IntegrationRepoProjectMapping.objects.update(issue_sync_direction="inbound")
    with patch.object(signals.transaction, "on_commit") as on_commit:
        signals.schedule_outbound(None, env["project"].id)
        assert not on_commit.called
