# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""AGENT_PLAN B2: preview_links is a dry run with the same results as the real linker (parity tests)."""

from unittest.mock import MagicMock, patch

import pytest

from plane.db.models import APIToken, State, User, WorkspaceMember
from plane.integrations.agents.preview import preview_links
from plane.integrations.constants import EntityKind
from plane.integrations.models import ExternalEntity, WorkItemExternalLink
from plane.integrations.preferences import update_settings

from .test_linking import github_client, pr_payload, run, setup  # noqa: F401 - fixtures

PR_CASES = [
    ("ray/sbx-1-login", "SBX-2 login", "refs SBX-3"),
    ("feature", "Improve", "Fixes SBX-1, SBX-2 and SBX-4"),
    ("sbx-1-x", "", "skip SBX-1\nrefs SBX-2"),
    ("feature", "Refs SBX-2: tweak", "Plane: closes SBX-3\nPlane-Refs: SBX-4"),
    ("feature", "[SBX-1] x", "SBX-2 mention, relates to SBX-3"),
    ("feature", "x", "fixes SBX-99"),
    ("feature", "x", "> Fixes SBX-1\n`fixes SBX-2`"),
    ("sbx-4-thing", "SBX-NEW add", "Closes SBX-NEW"),
]
COMMIT_CASES = [
    "Fix login\n\nFixes SBX-1",
    "Refactor\n\nPlane-Refs: SBX-2, SBX-3",
    "Plane: closes SBX-4\nskip SBX-2",
    "no references here",
]


@pytest.fixture(autouse=True)
def quiet():
    with patch("plane.bgtasks.issue_activities_task.issue_activity.delay"):
        yield


def active_links(entity_filter):
    links = WorkItemExternalLink.objects.filter(is_skipped=False, **entity_filter).select_related("issue__project")
    return sorted(f"SBX-{link.issue.sequence_id}:{link.link_type}:{link.source}" for link in links)


def previewed(items):
    return sorted(f"{item['work_item']}:{item['link_type']}:{item['source']}" for item in items)


def counts():
    return (WorkItemExternalLink.objects.count(), ExternalEntity.objects.count())


@pytest.mark.django_db
class TestParity:
    @pytest.mark.parametrize("mode", ["linear", "plane"])
    @pytest.mark.parametrize("branch, title, body", PR_CASES)
    def test_new_pull_request(self, setup, github_client, workspace, create_user, mode, branch, title, body):  # noqa: F811
        # Creating items from KEY-NEW would add links the preview reports separately (as new_items).
        update_settings(workspace.id, {"magic_word_mode": mode, "create_from_new_enabled": False})
        before = counts()
        result = preview_links(workspace, create_user, branch=branch, title=title, body=body, repository="acme/web")
        assert counts() == before  # no writes

        run(setup, "pull_request", pr_payload(branch=branch, title=title, body=body))
        assert previewed(result["pull_request"]["links"]) == active_links({"entity__kind": EntityKind.PULL_REQUEST})
        entity = ExternalEntity.objects.get(kind=EntityKind.PULL_REQUEST)
        new_items = [list(pair) for pair in entity.data.get("new_item_requests") or []]
        assert [[n["project"], n["link_type"]] for n in result["pull_request"]["new_items"]] == new_items

    @pytest.mark.parametrize("mode", ["linear", "plane"])
    def test_edit_existing_pull_request(self, setup, github_client, workspace, create_user, mode):  # noqa: F811
        update_settings(workspace.id, {"magic_word_mode": mode})
        run(setup, "pull_request", pr_payload(branch="sbx-1-x", body="Fixes SBX-2\nPlane: closes SBX-3"))
        edit = {"branch": "sbx-1-x", "title": "", "body": "Plane-Refs: SBX-2\nPlane: skip SBX-1"}
        result = preview_links(workspace, create_user, repository="acme/web", number=12, **edit)
        assert result["pull_request"]["existing"]["number"] == 12
        run(setup, "pull_request", pr_payload("edited", updated_at="2026-12-10T11:00:00Z", **edit))
        assert previewed(result["pull_request"]["links"]) == active_links({"entity__kind": EntityKind.PULL_REQUEST})
        assert set(result["pull_request"]["removed"]) == {"SBX-1", "SBX-3"}
        assert any("SBX-3 would be unlinked" in warning for warning in result["warnings"])

    def test_existing_pr_found_by_branch_keeps_manual_links(self, setup, github_client, workspace, create_user):  # noqa: F811
        run(setup, "pull_request", pr_payload(branch="sbx-1-x"))
        link = WorkItemExternalLink.objects.get()
        link.source, link.link_type = "manual", "relates"
        link.save()
        result = preview_links(workspace, create_user, branch="sbx-1-x", repository="acme/web")
        assert [(i["work_item"], i["action"], i["link_type"]) for i in result["pull_request"]["links"]] == [
            ("SBX-1", "manual", "relates")
        ]
        assert any("linked by hand" in warning for warning in result["warnings"])

    @pytest.mark.parametrize("mode", ["linear", "plane"])
    def test_commits(self, setup, workspace, create_user, mode):  # noqa: F811
        update_settings(workspace.id, {"magic_word_mode": mode})
        result = preview_links(workspace, create_user, commits=COMMIT_CASES, branch="feature")
        assert counts() == (0, 0)
        commits = [
            {
                "id": f"sha{index}",
                "message": message,
                "url": f"https://github.com/acme/web/commit/sha{index}",
                "author": {"name": "Octo", "username": "octo"},
                "timestamp": "2026-12-10T10:00:00Z",
                "distinct": True,
            }
            for index, message in enumerate(COMMIT_CASES)
        ]
        payload = {
            "ref": "refs/heads/feature",
            "commits": commits,
            "repository": {"id": 1, "full_name": "acme/web", "default_branch": "main"},
            "installation": {"id": 77},
        }
        with patch(
            "plane.integrations.github.commits.GitHubClient.for_installation",
            return_value=MagicMock(**{"post.return_value": {"id": 1}}),
        ):
            run(setup, "push", payload)
        for index, section in enumerate(result["commits"]):
            assert previewed(section["links"]) == active_links({"entity__external_id": f"sha{index}"}), index


@pytest.mark.django_db
class TestWarningsAndAutomation:
    def test_automation_steps(self, setup, workspace, create_user):  # noqa: F811
        project = setup["project"]
        State.objects.create(name="Done", project=project, group="completed")
        result = preview_links(workspace, create_user, title="SBX-1 do it", body="Refs SBX-2")
        by_key = {item["work_item"]: item for item in result["pull_request"]["links"]}
        assert by_key["SBX-1"]["closes"] is True and by_key["SBX-1"]["title"] == "Item 1"
        assert by_key["SBX-1"]["automation"][:2] == [
            {"when": "PR opened", "moves_to": "In Progress"},
            {"when": "PR merged", "moves_to": "Done"},
        ]
        assert by_key["SBX-2"]["closes"] is False
        assert [step["when"] for step in by_key["SBX-2"]["automation"]] == ["PR opened"]

        draft = preview_links(workspace, create_user, title="SBX-1 do it", draft=True)
        assert draft["pull_request"]["links"][0]["automation"][0]["when"] == "draft PR opened"

    def test_warnings(self, setup, workspace, create_user):  # noqa: F811
        done = State.objects.create(name="Done", project=setup["project"], group="completed")
        issue = setup["issues"][0]
        issue.state = done
        issue.save()
        result = preview_links(
            workspace,
            create_user,
            title="SBX-1 polish",
            body="Fixes SBX-99\nrefs SBX-NEW\nsee SBX-3 and SBXX-2",
            commits=["fixes SBX-77"],
        )
        warnings = "\n".join(result["warnings"])
        assert "SBX-99 (pull request) doesn't exist" in warnings
        assert "SBX-77 (commit 1) doesn't exist" in warnings
        assert "SBX-1 is already Done (completed)" in warnings
        assert "SBX-NEW has no closing word" in warnings
        assert "SBX-3 is mentioned in the description without a magic word" in warnings
        assert "SBXX-2 looks like a work item ID" in warnings and "Did you mean SBX-2" in warnings
        assert result["would_link"] == ["SBX-1"]

    def test_nothing_links_and_unknown_repository(self, setup, workspace, create_user):  # noqa: F811
        result = preview_links(workspace, create_user, title="Tidy up", repository="acme/nope")
        warnings = "\n".join(result["warnings"])
        assert "Nothing would link" in warnings and "acme/nope isn't connected" in warnings

    def test_new_items_disabled(self, setup, workspace, create_user):  # noqa: F811
        update_settings(workspace.id, {"create_from_new_enabled": False})
        result = preview_links(workspace, create_user, body="Closes SBX-NEW")
        assert any("creating from PROJ-NEW is off" in warning for warning in result["warnings"])
        assert result["pull_request"]["new_items"] == [{"project": "SBX", "link_type": "closes", "will_create": False}]


@pytest.mark.django_db
class TestPreviewEndpoint:
    def test_endpoint(self, client, setup, workspace, create_user):  # noqa: F811
        token = APIToken.objects.create(user=create_user, workspace=workspace, label="agent")
        url = f"/api/v1/workspaces/{workspace.slug}/development/preview-links/"
        response = client.post(
            url,
            {"branch": "ray/sbx-1-x", "title": "Login", "commits": ["Refs SBX-2"]},
            content_type="application/json",
            HTTP_X_API_KEY=token.token,
        )
        assert response.status_code == 200, response.content
        body = response.json()
        assert body["would_link"] == ["SBX-1", "SBX-2"] and body["mode"] == "linear"

        response = client.post(url, {}, content_type="application/json", HTTP_X_API_KEY=token.token)
        assert response.status_code == 400 and "at least one" in response.json()["error"]
        response = client.post(
            url, {"commits": "x", "number": "abc"}, content_type="application/json", HTTP_X_API_KEY=token.token
        )
        assert response.status_code == 400

        outsider = User.objects.create(username="outsider", email="outsider@plane.example.test")
        token = APIToken.objects.create(user=outsider, label="outsider")
        response = client.post(url, {"title": "SBX-1"}, content_type="application/json", HTTP_X_API_KEY=token.token)
        assert response.status_code == 403

    def test_titles_hidden_outside_projects(self, client, setup, workspace):  # noqa: F811
        member = User.objects.create(username="member", email="member@plane.example.test")
        WorkspaceMember.objects.create(workspace=workspace, member=member, role=15)
        result = preview_links(workspace, member, title="SBX-1 x")
        item = result["pull_request"]["links"][0]
        assert item["work_item"] == "SBX-1" and "title" not in item
