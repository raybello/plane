# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""AGENT_PLAN F1 (agent PR summary on merge) and F2 (`/plane split` sub-work-items)."""

from unittest.mock import MagicMock, patch

import pytest

from plane.db.models import Issue, IssueComment, User, WorkspaceMember, ProjectMember
from plane.integrations.agents.completion import (
    extract_sections,
    parse_split_command,
    task_items,
    tick_checklist,
)
from plane.integrations.models import ExternalEntity
from plane.integrations.preferences import update_settings

from .test_agents_attribution import agent_pr, agents, pr_entity, quiet, seen  # noqa: F401 - fixtures
from .test_linking import github_client, pr_payload, run, setup  # noqa: F401 - fixtures

CHECKLIST_HTML = (
    "<h2>Acceptance criteria</h2>"
    '<ul data-type="taskList">'
    '<li data-type="taskItem" data-checked="false"><p>Login redirects to the dashboard</p></li>'
    '<li data-type="taskItem" data-checked="false"><p>Session survives a reload</p></li>'
    "</ul>"
)

AGENT_BODY = """Closes SBX-1

## Summary
Fixes the login redirect.

## Test plan
- [x] Login redirects to the dashboard
- [ ] Session survives a reload

<!-- Plane-Agent: claude -->
"""


@pytest.fixture
def render():
    """The installation client used by completion.py: GitHub's Markdown render and PR comments."""
    client = MagicMock()
    client.request.return_value = MagicMock(text="<p>rendered</p>")
    client.post.return_value = {"id": 1}
    with patch("plane.integrations.agents.completion.GitHubClient.for_installation", return_value=client):
        yield client


def merged(payload):
    payload["action"] = "closed"
    payload["pull_request"].update(
        {"state": "closed", "merged": True, "merged_at": "2026-12-11T10:00:00Z", "updated_at": "2026-12-11T10:00:00Z"}
    )
    return payload


def checked(html):
    """Checklist text -> checked, from Plane task list HTML (attribute order doesn't matter)."""
    from bs4 import BeautifulSoup

    items = BeautifulSoup(html, "html.parser").find_all("li", attrs={"data-type": "taskItem"})
    return {li.get_text(strip=True): li.get("data-checked") == "true" for li in items}


def summaries(issue):
    return IssueComment.objects.filter(issue=issue, external_id__startswith="agent-summary:")


# --- helpers ------------------------------------------------------------------------------------


class TestMarkdownHelpers:
    def test_extract_sections(self):
        body = "Intro\n\n## Summary\nLine one\n\n### Details\nmore\n\n## Test plan\n- [x] a\n\n## Notes\nignored"
        sections = extract_sections(body)
        assert sections["summary"] == "Line one\n\n### Details\nmore"
        assert sections["test plan"] == "- [x] a"
        assert "notes" not in sections
        assert extract_sections("```\n## Summary\nin code\n```") == {}
        assert extract_sections("## Summary\n\n## Test plan\n") == {}

    def test_task_items_skip_code_and_comments(self):
        body = "- [x] Done thing\n- [ ] Open thing\n```\n- [ ] in code\n```\n<!-- - [ ] hidden -->\n* [X] Star"
        assert task_items(body) == [(True, "Done thing"), (False, "Open thing"), (True, "Star")]

    def test_tick_checklist_matches_loosely(self):
        html, ticked = tick_checklist(CHECKLIST_HTML, ["login redirects to the dashboard."])
        assert ticked == ["Login redirects to the dashboard"]
        assert checked(html) == {"Login redirects to the dashboard": True, "Session survives a reload": False}
        assert tick_checklist(CHECKLIST_HTML, ["Unrelated"]) == (CHECKLIST_HTML, [])
        # Short texts must match exactly; they never match by containment.
        assert tick_checklist(CHECKLIST_HTML, ["Login"])[1] == []

    def test_parse_split_command(self):
        assert parse_split_command("/plane split") == []
        assert parse_split_command("Thanks!\n/Plane Split sbx-4 please") == ["SBX-4"]
        assert parse_split_command("let's /plane split later") is None
        assert parse_split_command("<!-- /plane split -->") is None
        assert parse_split_command("") is None


# --- F1 -----------------------------------------------------------------------------------------


@pytest.mark.django_db
class TestMergeSummary:
    def _issue(self, agents):  # noqa: F811
        issue = agents["issues"][0]
        issue.description_html = CHECKLIST_HTML
        issue.save()
        return issue

    def test_off_by_default(self, agents, github_client, render):  # noqa: F811
        issue = self._issue(agents)
        run(agents, "pull_request", agent_pr(body=AGENT_BODY))
        run(agents, "pull_request", merged(agent_pr(body=AGENT_BODY)))
        assert not summaries(issue).exists()

    def test_agent_pr_merge_posts_summary_and_ticks(self, agents, workspace, github_client, render):  # noqa: F811
        update_settings(workspace.id, {"agent_pr_summary_on_merge": True})
        issue = self._issue(agents)
        run(agents, "pull_request", agent_pr(body=AGENT_BODY))
        assert not summaries(issue).exists()  # not before the merge

        run(agents, "pull_request", merged(agent_pr(body=AGENT_BODY)))

        comment = summaries(issue).get()
        assert comment.actor_id == agents["claude"].bot_user_id
        assert "Merged" in comment.comment_html and "by Claude" in comment.comment_html
        assert "<h3>Summary</h3><p>rendered</p>" in comment.comment_html
        assert "<h3>Test plan</h3>" in comment.comment_html
        assert "Login redirects to the dashboard" in comment.comment_html
        issue.refresh_from_db()
        assert checked(issue.description_html) == {
            "Login redirects to the dashboard": True,
            "Session survives a reload": False,
        }
        assert issue.description_binary is None

        # A redelivered merge event changes nothing.
        run(agents, "pull_request", merged(agent_pr(body=AGENT_BODY)))
        assert summaries(issue).count() == 1

    def test_people_prs_are_left_alone(self, agents, workspace, github_client, render):  # noqa: F811
        update_settings(workspace.id, {"agent_pr_summary_on_merge": True})
        issue = self._issue(agents)
        body = AGENT_BODY.replace("<!-- Plane-Agent: claude -->", "")
        run(agents, "pull_request", pr_payload(body=body))
        run(agents, "pull_request", merged(pr_payload(body=body)))
        assert not summaries(issue).exists()
        issue.refresh_from_db()
        assert issue.description_html == CHECKLIST_HTML

    def test_closed_without_merge_posts_nothing(self, agents, workspace, github_client, render):  # noqa: F811
        update_settings(workspace.id, {"agent_pr_summary_on_merge": True})
        issue = self._issue(agents)
        payload = agent_pr(body=AGENT_BODY, action="closed")
        payload["pull_request"]["state"] = "closed"
        run(agents, "pull_request", payload)
        assert not summaries(issue).exists()


# --- F2 -----------------------------------------------------------------------------------------


def split_comment(body, *, pr_body, login="octo", user_id=321, number=12):
    return {
        "action": "created",
        "issue": {
            "number": number,
            "title": "Improve login",
            "body": pr_body,
            "pull_request": {"url": f"https://api.github.com/repos/acme/web/pulls/{number}"},
        },
        "comment": {"id": 55, "body": body, "user": {"login": login, "id": user_id}},
        "repository": {"id": 1, "full_name": "acme/web"},
        "installation": {"id": 77},
    }


SPLIT_BODY = "Closes SBX-1\n\n- [ ] Write the docs\n- [x] Fix the redirect\n- [ ] Add regression tests"


def replies(render):
    """Bodies of the PR comments /plane split posted (the mock also sees linkback comments)."""
    bodies = [(call.kwargs.get("json") or {}).get("body", "") for call in render.post.call_args_list]
    return [body for body in bodies if "<!-- plane-split -->" in body]


@pytest.mark.django_db
class TestSplitCommand:
    @pytest.fixture
    def member(self, agents, create_user):  # noqa: F811
        with patch("plane.integrations.agents.completion.find_plane_user", return_value=create_user):
            yield create_user

    def test_creates_sub_items_once(self, agents, member, github_client, render):  # noqa: F811
        parent = agents["issues"][0]
        run(agents, "pull_request", pr_payload(body=SPLIT_BODY))

        run(agents, "issue_comment", split_comment("/plane split", pr_body=SPLIT_BODY))

        children = Issue.issue_objects.filter(parent=parent).order_by("sequence_id")
        assert [child.name for child in children] == ["Write the docs", "Add regression tests"]
        assert all(child.project_id == parent.project_id and child.state_id for child in children)
        assert "Split into sub-work-items of SBX-1" in replies(render)[-1]

        run(agents, "issue_comment", split_comment("/plane split", pr_body=SPLIT_BODY))
        assert Issue.issue_objects.filter(parent=parent).count() == 2
        assert "Already created earlier" in replies(render)[-1]
        assert ExternalEntity.objects.get(pk=pr_entity().pk).data["split_items"]

    def test_named_parent_and_missing_parent(self, agents, member, github_client, render):  # noqa: F811
        run(agents, "pull_request", pr_payload(body="- [ ] Only task"))
        run(agents, "issue_comment", split_comment("/plane split", pr_body="- [ ] Only task"))
        assert "doesn't close a work item" in replies(render)[-1]

        run(agents, "issue_comment", split_comment("/plane split SBX-2", pr_body="- [ ] Only task"))
        assert Issue.issue_objects.filter(parent=agents["issues"][1], name="Only task").exists()

        run(agents, "issue_comment", split_comment("/plane split SBX-999", pr_body="- [ ] Only task"))
        assert "no work item SBX-999" in replies(render)[-1]

    def test_requires_project_member(self, agents, workspace, github_client, render):  # noqa: F811
        outsider = User.objects.create(email="out@example.test", username="out")
        WorkspaceMember.objects.create(workspace=workspace, member=outsider, role=15)
        run(agents, "pull_request", pr_payload(body=SPLIT_BODY))
        with patch("plane.integrations.agents.completion.find_plane_user", return_value=outsider):
            run(agents, "issue_comment", split_comment("/plane split", pr_body=SPLIT_BODY))
        assert not Issue.issue_objects.filter(parent=agents["issues"][0]).exists()
        assert "Only members of project SBX" in replies(render)[-1]

        ProjectMember.objects.create(project=agents["project"], member=outsider, role=5)  # guests can't either
        with patch("plane.integrations.agents.completion.find_plane_user", return_value=outsider):
            run(agents, "issue_comment", split_comment("/plane split", pr_body=SPLIT_BODY))
        assert not Issue.issue_objects.filter(parent=agents["issues"][0]).exists()

    def test_ignores_other_comments_and_its_own_replies(self, agents, member, github_client, render):  # noqa: F811
        run(agents, "pull_request", pr_payload(body=SPLIT_BODY))
        run(agents, "issue_comment", split_comment("Looks good", pr_body=SPLIT_BODY))
        run(agents, "issue_comment", split_comment("<!-- plane-split -->\n/plane split", pr_body=SPLIT_BODY))
        assert not Issue.issue_objects.filter(parent=agents["issues"][0]).exists()
        assert replies(render) == []

    def test_can_be_turned_off(self, agents, member, workspace, github_client, render):  # noqa: F811
        update_settings(workspace.id, {"pr_split_command_enabled": False})
        run(agents, "pull_request", pr_payload(body=SPLIT_BODY))
        run(agents, "issue_comment", split_comment("/plane split", pr_body=SPLIT_BODY))
        assert not Issue.issue_objects.filter(parent=agents["issues"][0]).exists()
        assert replies(render) == []

    def test_no_open_tasks(self, agents, member, github_client, render):  # noqa: F811
        run(agents, "pull_request", pr_payload(body="Closes SBX-1\n- [x] all done"))
        run(agents, "issue_comment", split_comment("/plane split", pr_body="Closes SBX-1\n- [x] all done"))
        assert "no unchecked task list items" in replies(render)[-1]
