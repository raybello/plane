# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""E1/E2: the agent conventions block, its endpoints and the AGENTS.md sync PR."""

import base64
import hashlib
import json
from unittest.mock import patch

import pytest

from plane.db.models import Project, User, Workspace, WorkspaceMember
from plane.integrations.agents import agents_md
from plane.integrations.agents.agents_md import (
    BRANCH,
    STATUS_KEY,
    get_status,
    set_repository_enabled,
    sync_agents_md_task,
    sync_repository,
    upsert_block,
)
from plane.integrations.agents.conventions import MARKER_END, MARKER_START, render_conventions
from plane.integrations.github.errors import GitHubNotFound, GitHubRequestError, GitHubServerError
from plane.integrations.models import IntegrationRepoProjectMapping, IntegrationRepository, IntegrationSetting
from plane.integrations.preferences import get_settings, update_settings

from .conftest import FakeRedis
from .test_linking import setup  # noqa: F401 - fixture

REPO = "acme/web"


@pytest.fixture(autouse=True)
def web_url(settings):
    settings.WEB_URL = "https://plane.example.test"


@pytest.fixture
def mapped(setup):  # noqa: F811
    IntegrationRepoProjectMapping.objects.create(
        repository=setup["repository"], project=setup["project"], workspace=setup["project"].workspace
    )
    return setup


@pytest.fixture
def redis(monkeypatch):
    fake = FakeRedis()

    def set_nx(key, value, ex=None, nx=False):
        if nx and key in fake.store:
            return False
        fake.store[key] = value
        return True

    fake.set = set_nx
    monkeypatch.setattr(agents_md, "_redis", lambda: fake)
    return fake


class FakeGitHub:
    """In-memory GitHub for the contents, git data and pulls endpoints the sync uses."""

    def __init__(self, files=None, repo=REPO):
        self.prefix = f"/repos/{repo}"
        self.files = dict(files or {})  # contents of the default branch
        self.refs = {"main": "base-sha"}
        self.commits = {"base-sha": {"tree": {"sha": "base-tree"}, "parents": []}}
        self.trees = {}
        self.pulls = []
        self.writes = []
        self.fail_pull_create = None

    def _path(self, path):
        assert path.startswith(self.prefix), path
        return path[len(self.prefix) :]

    def get(self, path, params=None):
        path = self._path(path)
        if path.startswith("/contents/"):
            name = path[len("/contents/") :]
            assert params == {"ref": "main"}
            if name not in self.files:
                raise GitHubNotFound("Not Found", status=404)
            content = base64.b64encode(self.files[name].encode()).decode()
            return {"type": "file", "encoding": "base64", "content": content}
        if path.startswith("/git/ref/heads/"):
            name = path[len("/git/ref/heads/") :]
            if name not in self.refs:
                raise GitHubNotFound("Not Found", status=404)
            return {"object": {"sha": self.refs[name]}}
        if path.startswith("/git/commits/"):
            return self.commits[path[len("/git/commits/") :]]
        if path == "/pulls":
            assert params["head"] == f"acme:{BRANCH}"
            return [pr for pr in self.pulls if pr["state"] == "open"]
        raise AssertionError(f"unexpected GET {path}")

    def post(self, path, json=None):
        path = self._path(path)
        self.writes.append(("POST", path, json))
        if path == "/git/trees":
            sha = "tree-" + hashlib.sha1(_dump(json).encode()).hexdigest()[:8]
            self.trees[sha] = json
            return {"sha": sha}
        if path == "/git/commits":
            sha = f"commit-{len(self.commits)}"
            self.commits[sha] = {"tree": {"sha": json["tree"]}, "parents": [{"sha": p} for p in json["parents"]]}
            return {"sha": sha}
        if path == "/git/refs":
            name = json["ref"].removeprefix("refs/heads/")
            if name in self.refs:
                raise GitHubRequestError("Reference already exists", status=422)
            self.refs[name] = json["sha"]
            return {}
        if path == "/pulls":
            if self.fail_pull_create:
                raise self.fail_pull_create
            number = len(self.pulls) + 1
            pr = {"number": number, "html_url": f"https://github.com/{REPO}/pull/{number}", "state": "open", **json}
            self.pulls.append(pr)
            return pr
        raise AssertionError(f"unexpected POST {path}")

    def patch(self, path, json=None):
        path = self._path(path)
        self.writes.append(("PATCH", path, json))
        if path.startswith("/git/refs/heads/"):
            self.refs[path[len("/git/refs/heads/") :]] = json["sha"]
            return {}
        if path.startswith("/pulls/"):
            pr = self.pulls[int(path.rsplit("/", 1)[1]) - 1]
            pr.update(json)
            return pr
        raise AssertionError(f"unexpected PATCH {path}")

    def branch_file(self, name):
        """The file as the bot branch would have it."""
        commit = self.commits[self.refs[BRANCH]]
        tree = self.trees[commit["tree"]["sha"]]
        return next(entry["content"] for entry in tree["tree"] if entry["path"] == name)

    def merge_bot_branch(self):
        for name in ("AGENTS.md", "CLAUDE.md"):
            try:
                self.files[name] = self.branch_file(name)
            except StopIteration:
                pass
        for pr in self.pulls:
            pr["state"] = "closed"


def _dump(value):
    return json.dumps(value, sort_keys=True)


# --- E1: rendering ------------------------------------------------------------------------------


@pytest.mark.django_db
class TestRenderConventions:
    def test_default_linear_block(self, mapped, workspace):
        text = render_conventions(workspace)
        assert text.startswith(MARKER_START) and text.rstrip().endswith(MARKER_END)
        assert "| `SBX` | Sandbox | `acme/web` |" in text
        assert "Format: `{username}/{identifier}-{title}`" in text
        assert "`octocat/sbx-123-fix-login-redirect`" in text
        assert "**magic words** (`linear` mode)" in text
        assert "`Fixes SBX-123`" in text and "`Refs SBX-123`" in text and "`Relates to SBX-123`" in text
        assert "`Skip SBX-123` or `Ignore SBX-123`" in text
        assert "Plane: closes SBX-123\nPlane-Refs: SBX-124, SBX-125" in text
        assert "`SBX-NEW` in a PR title or description creates a work item" in text
        assert "Endpoint: `https://plane.example.test/api/integrations/mcp/`" in text
        for tool in (
            "list_development_items",
            "link_pr",
            "get_branch_name",
            "get_work_context",
            "preview_links",
            "start_work",
        ):
            assert f"| `{tool}` |" in text
        assert "https://plane.example.test/test-workspace/" in text

    def test_follows_settings(self, mapped, workspace):
        update_settings(
            workspace.id,
            {
                "magic_word_mode": "plane",
                "branch_name_format": "feature/{IDENTIFIER}",
                "create_from_new_enabled": False,
            },
        )
        text = render_conventions(workspace)
        assert "**bracketed IDs** (`plane` mode)" in text and "`[SBX-123]`" in text
        assert "`feature/SBX-123`" in text
        assert "Creating work items from `SBX-NEW` is turned off" in text

    def test_placeholder_without_configured_url(self, mapped, workspace, settings):
        settings.WEB_URL = ""
        settings.APP_BASE_URL = ""
        text = render_conventions(workspace)
        assert "`https://<your-plane-url>/api/integrations/mcp/`" in text

    def test_secret_project_names_stay_out_and_repository_line(self, mapped, workspace):
        Project.objects.filter(pk=mapped["project"].pk).update(network=0)
        text = render_conventions(workspace, mapped["repository"])
        assert "| `SBX` | — | `acme/web` |" in text and "Sandbox" not in text
        assert "This repository (`acme/web`) belongs to: SBX." in text

    def test_no_mappings(self, setup, workspace):  # noqa: F811
        text = render_conventions(workspace)
        assert "No repository is mapped to a project yet" in text
        assert "`SBX-123`" in text  # the example still uses a real project key


@pytest.mark.unit
class TestUpsertBlock:
    block = f"{MARKER_START}\nnew\n{MARKER_END}\n"

    def test_creates_file(self):
        assert upsert_block(None, self.block).startswith("# AGENTS.md\n\n")
        assert upsert_block(None, self.block).endswith(f"{MARKER_END}\n")

    def test_appends_when_no_markers(self):
        assert upsert_block("# Rules\n\nBe nice.\n", self.block) == f"# Rules\n\nBe nice.\n\n{self.block}"

    def test_replaces_between_markers_only(self):
        existing = f"top\n{MARKER_START}\nold\n{MARKER_END}\nbottom\n"
        assert upsert_block(existing, self.block) == f"top\n{MARKER_START}\nnew\n{MARKER_END}\nbottom\n"
        assert upsert_block(upsert_block(existing, self.block), self.block) == upsert_block(existing, self.block)


# --- E2: the sync PR ----------------------------------------------------------------------------


@pytest.mark.django_db
class TestSyncRepository:
    def test_creates_agents_md_and_opens_one_pr(self, mapped):
        github = FakeGitHub()
        result = sync_repository(mapped["repository"], github)
        assert result["state"] == "opened" and result["files"] == ["AGENTS.md"]
        assert result["pull_request"] == {"number": 1, "url": f"https://github.com/{REPO}/pull/1"}
        content = github.branch_file("AGENTS.md")
        assert content.startswith("# AGENTS.md") and MARKER_START in content
        assert github.pulls[0]["head"] == BRANCH and github.pulls[0]["base"] == "main"
        assert github.commits[github.refs[BRANCH]]["parents"] == [{"sha": "base-sha"}]

        # Running again without changes pushes nothing and opens no second PR.
        writes = len(github.writes)
        again = sync_repository(mapped["repository"], github)
        assert again["state"] == "unchanged" and len(github.pulls) == 1
        assert [w for w in github.writes[writes:] if w[1] != "/git/trees"] == []

    def test_updates_existing_pr_when_settings_change(self, mapped, workspace):
        github = FakeGitHub()
        sync_repository(mapped["repository"], github)
        update_settings(workspace.id, {"branch_name_format": "feature/{IDENTIFIER}"})
        result = sync_repository(mapped["repository"], github)
        assert result["state"] == "updated" and len(github.pulls) == 1
        assert "`feature/SBX-123`" in github.branch_file("AGENTS.md")
        assert ("PATCH", f"/git/refs/heads/{BRANCH}") in [(w[0], w[1]) for w in github.writes]

    def test_claude_md_only_when_present_and_markers_respected(self, mapped):
        agents = f"# Agents\n\nKeep this.\n\n{MARKER_START}\nstale\n{MARKER_END}\n\nAnd this.\n"
        github = FakeGitHub({"AGENTS.md": agents, "CLAUDE.md": "# Claude\n"})
        result = sync_repository(mapped["repository"], github)
        assert result["files"] == ["AGENTS.md", "CLAUDE.md"]
        updated = github.branch_file("AGENTS.md")
        assert updated.startswith("# Agents\n\nKeep this.\n\n") and updated.endswith("\n\nAnd this.\n")
        assert "stale" not in updated
        assert github.branch_file("CLAUDE.md").startswith("# Claude\n\n" + MARKER_START)

        github_no_claude = FakeGitHub({"AGENTS.md": agents})
        assert sync_repository(mapped["repository"], github_no_claude)["files"] == ["AGENTS.md"]

    def test_up_to_date_base_closes_stale_bot_pr(self, mapped):
        github = FakeGitHub()
        sync_repository(mapped["repository"], github)
        github.merge_bot_branch()
        github.pulls.append({"number": 2, "state": "open", "html_url": "x", "head": BRANCH})
        result = sync_repository(mapped["repository"], github)
        assert result["state"] == "up_to_date" and result["pull_request"] is None
        assert github.pulls[1]["state"] == "closed"

    def test_concurrent_pr_creation_reuses_the_open_pr(self, mapped):
        github = FakeGitHub()
        github.fail_pull_create = GitHubRequestError("A pull request already exists", status=422)
        original_get = github.get
        calls = {"n": 0}

        def get(path, params=None):
            if path.endswith("/pulls"):
                calls["n"] += 1
                if calls["n"] > 1:  # another run opened it in between
                    return [{"number": 7, "html_url": "https://github.com/acme/web/pull/7", "state": "open"}]
            return original_get(path, params)

        github.get = get
        result = sync_repository(mapped["repository"], github)
        assert result["state"] == "updated" and result["pull_request"]["number"] == 7


@pytest.mark.django_db
class TestSyncTask:
    def test_runs_only_opted_in_repositories_and_skips_unchanged(self, mapped, workspace, redis):
        other = IntegrationRepository.objects.create(
            installation=mapped["installation"], workspace=workspace, external_repo_id=2, full_name="acme/api"
        )
        set_repository_enabled(workspace.id, mapped["repository"].id, True)
        outcome = {"state": "opened", "hash": "", "files": ["AGENTS.md"], "pull_request": {"number": 1, "url": "u"}}

        def fake_sync(repository):
            block = render_conventions(repository.workspace, repository)
            return {**outcome, "hash": agents_md.conventions_hash(block)}

        with patch.object(agents_md, "sync_repository", side_effect=fake_sync) as sync:
            assert sync_agents_md_task(str(workspace.id)) == {"acme/web": "opened"}
            assert sync_agents_md_task(str(workspace.id)) == {"acme/web": "skipped"}
            assert sync_agents_md_task(str(workspace.id), force=True) == {"acme/web": "opened"}
        assert [call.args[0].id for call in sync.call_args_list] == [mapped["repository"].id] * 2
        status = get_status(workspace.id)[str(mapped["repository"].id)]
        assert status["state"] == "opened" and status["pull_request"]["number"] == 1 and status["error"] == ""
        assert str(other.id) not in get_status(workspace.id)
        assert not redis.store.get(f"integrations:agents-md:lock:{mapped['repository'].id}")

    def test_permission_error_is_recorded_with_a_hint(self, mapped, workspace, redis):
        set_repository_enabled(workspace.id, mapped["repository"].id, True)
        error = GitHubRequestError("Resource not accessible by integration", status=403)
        with patch.object(agents_md, "sync_repository", side_effect=error):
            assert sync_agents_md_task(str(workspace.id)) == {"acme/web": "error"}
        status = get_status(workspace.id)[str(mapped["repository"].id)]
        assert status["state"] == "error" and "Contents: Read and write" in status["error"]
        # An errored repository is retried on the next run even though the block didn't change.
        with patch.object(agents_md, "sync_repository", side_effect=GitHubNotFound("x", status=404)) as sync:
            sync_agents_md_task(str(workspace.id))
        assert sync.called

    def test_retryable_errors_retry(self, mapped, workspace, redis):
        set_repository_enabled(workspace.id, mapped["repository"].id, True)
        with (
            patch.object(agents_md, "sync_repository", side_effect=GitHubServerError("boom", status=502)),
            patch.object(sync_agents_md_task, "retry", side_effect=RuntimeError("retry")) as retry,
        ):
            with pytest.raises(RuntimeError):
                sync_agents_md_task(str(workspace.id))
        assert retry.called

    def test_schedule_debounces(self, mapped, workspace, redis, django_capture_on_commit_callbacks):
        assert agents_md.schedule_sync(workspace.id) is False  # nothing opted in
        set_repository_enabled(workspace.id, mapped["repository"].id, True)
        with patch.object(sync_agents_md_task, "apply_async") as apply:
            with django_capture_on_commit_callbacks(execute=True):
                agents_md.schedule_sync(workspace.id)
                agents_md.schedule_sync(workspace.id)
        assert apply.call_count == 1


@pytest.mark.django_db
class TestTriggers:
    def test_setting_mapping_and_project_changes_schedule_a_sync(self, setup, workspace):  # noqa: F811
        with patch.object(agents_md, "schedule_sync") as schedule:
            update_settings(workspace.id, {"magic_word_mode": "plane"})
            update_settings(workspace.id, {"linkback_enabled": False})  # not part of the block
            mapping = IntegrationRepoProjectMapping.objects.create(
                repository=setup["repository"], project=setup["project"], workspace=workspace
            )
            mapping.delete()
            setup["project"].name = "Renamed"
            setup["project"].save()
        assert schedule.call_count == 4
        assert {call.args[0] for call in schedule.call_args_list} == {workspace.id}

    def test_status_writes_do_not_trigger(self, setup, workspace):  # noqa: F811
        with patch.object(agents_md, "schedule_sync") as schedule:
            agents_md._save_status(workspace.id, setup["repository"].id, {"state": "opened"})
        assert not schedule.called
        assert IntegrationSetting.objects.filter(workspace=workspace, key=STATUS_KEY).exists()

    def test_list_setting_is_normalised(self, workspace):
        values = update_settings(workspace.id, {"agents_md_sync_repositories": ["b", "a", "a", ""]})
        assert values["agents_md_sync_repositories"] == ["a", "b"]
        with pytest.raises(ValueError):
            update_settings(workspace.id, {"agents_md_sync_repositories": "a"})
        get_settings(workspace.id)["agents_md_sync_repositories"].append("mutated")
        assert get_settings(workspace.id)["agents_md_sync_repositories"] == ["a", "b"]


# --- endpoints ----------------------------------------------------------------------------------


@pytest.mark.django_db
class TestSessionEndpoints:
    def url(self, workspace, suffix=""):
        return f"/api/integrations/workspaces/{workspace.slug}/github/agent-conventions/{suffix}"

    def test_preview_lists_repositories(self, mapped, workspace, session_client):
        mapped["installation"].permissions = {"contents": "read"}
        mapped["installation"].save()
        body = session_client.get(self.url(workspace)).json()
        assert body["markdown"].startswith(MARKER_START) and body["is_admin"] is True
        assert body["mcp_url"] == "https://plane.example.test/api/integrations/mcp/"
        assert body["branch"] == BRANCH
        assert body["repositories"] == [
            {
                "id": str(mapped["repository"].id),
                "full_name": "acme/web",
                "default_branch": "main",
                "projects": ["SBX"],
                "enabled": False,
                "contents_permission": "read",
                "status": None,
            }
        ]
        repo_view = session_client.get(self.url(workspace), {"repository": "acme/web"}).json()
        assert "This repository (`acme/web`)" in repo_view["markdown"]
        assert session_client.get(self.url(workspace), {"repository": "acme/nope"}).status_code == 404

    def test_toggle_and_sync_now(self, mapped, workspace, session_client):
        repo_id = str(mapped["repository"].id)
        with patch.object(agents_md, "schedule_sync") as schedule:
            response = session_client.patch(
                self.url(workspace, f"repositories/{repo_id}/"), {"enabled": True}, format="json"
            )
            assert response.status_code == 200 and response.json()["enabled"] is True
            assert get_settings(workspace.id)["agents_md_sync_repositories"] == [repo_id]
            assert schedule.called  # through the setting's post_save signal
            bad = session_client.patch(
                self.url(workspace, f"repositories/{repo_id}/"), {"enabled": "yes"}, format="json"
            )
            assert bad.status_code == 400
        with patch("plane.integrations.api.agent_conventions.schedule_sync") as schedule:
            response = session_client.post(self.url(workspace, "sync/"), {}, format="json")
            assert response.status_code == 202 and response.json()["repository_ids"] == [repo_id]
            schedule.assert_called_once_with(workspace.id, repository_ids=[repo_id], force=True)
        session_client.patch(self.url(workspace, f"repositories/{repo_id}/"), {"enabled": False}, format="json")
        assert session_client.post(self.url(workspace, "sync/"), {}, format="json").status_code == 400

    def test_members_can_read_but_not_toggle(self, mapped, workspace, api_client):
        member = User.objects.create(email="member@example.test", username="member")
        WorkspaceMember.objects.create(workspace=workspace, member=member, role=15)
        api_client.force_authenticate(user=member)
        body = api_client.get(self.url(workspace)).json()
        assert body["is_admin"] is False and body["markdown"]
        url = self.url(workspace, f"repositories/{mapped['repository'].id}/")
        assert api_client.patch(url, {"enabled": True}, format="json").status_code == 403
        assert api_client.post(self.url(workspace, "sync/"), {}, format="json").status_code == 403

    def test_outsiders_are_refused(self, mapped, workspace, api_client):
        outsider = User.objects.create(email="out@example.test", username="out")
        api_client.force_authenticate(user=outsider)
        assert api_client.get(self.url(workspace)).status_code == 403


@pytest.mark.django_db
class TestPublicEndpoint:
    def test_json_and_raw(self, mapped, workspace, api_key_client):
        url = f"/api/v1/workspaces/{workspace.slug}/agent-conventions/"
        body = api_key_client.get(url).json()
        assert body["markdown"].startswith(MARKER_START)
        assert body["projects"] == [{"identifier": "SBX", "name": "Sandbox", "repositories": ["acme/web"]}]
        raw = api_key_client.get(url, {"raw": "1", "repository": "acme/web"})
        assert raw.status_code == 200 and raw["Content-Type"].startswith("text/markdown")
        assert "This repository (`acme/web`)" in raw.content.decode()
        missing = api_key_client.get(url, {"repository": "acme/nope"})
        assert missing.status_code == 404 and "owner/name" in missing.json()["error"]

    def test_other_workspace_is_forbidden(self, mapped, workspace, api_key_client, create_user):
        other = Workspace.objects.create(name="Other", owner=create_user, slug="other-ws")
        response = api_key_client.get(f"/api/v1/workspaces/{other.slug}/agent-conventions/")
        assert response.status_code == 403
