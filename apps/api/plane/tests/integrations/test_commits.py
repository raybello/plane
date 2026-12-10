# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""B1: commit linking from push events."""

from unittest.mock import MagicMock, patch

import pytest

from plane.db.models import Issue, Project, ProjectMember, State
from plane.integrations.bot import get_or_create_github_bot
from plane.integrations.constants import EntityKind, Provider
from plane.integrations.events.registry import EventContext, dispatch
from plane.integrations.models import (
    ExternalEntity,
    IntegrationInstallation,
    IntegrationRepository,
    WorkItemExternalLink,
)


@pytest.fixture(autouse=True)
def quiet(settings):
    settings.WEB_URL = "https://plane.example.test"
    with patch("plane.bgtasks.issue_activities_task.issue_activity.delay"):
        yield


@pytest.fixture
def client():
    github = MagicMock()
    github.post.return_value = {"id": 77}
    with patch("plane.integrations.github.commits.GitHubClient.for_installation", return_value=github):
        yield github


@pytest.fixture
def env(workspace, create_user):
    project = Project.objects.create(name="Sandbox", identifier="SBX", workspace=workspace, created_by=create_user)
    ProjectMember.objects.create(project=project, member=create_user, role=20)
    todo = State.objects.create(name="Todo", project=project, group="unstarted", sequence=1)
    State.objects.create(name="In Progress", project=project, group="started", sequence=2)
    State.objects.create(name="Done", project=project, group="completed", sequence=3)
    issues = [Issue.objects.create(name=f"Item {n}", project=project, state=todo) for n in (1, 2)]
    installation = IntegrationInstallation.objects.create(
        workspace=workspace,
        external_installation_id=77,
        account_id=500,
        account_login="acme",
        bot_user=get_or_create_github_bot(workspace),
    )
    IntegrationRepository.objects.create(
        installation=installation,
        workspace=workspace,
        external_repo_id=1,
        full_name="acme/web",
        default_branch="main",
    )
    return {"issues": issues, "installation": installation}


def commit(sha, message, distinct=True):
    return {
        "id": sha,
        "message": message,
        "url": f"https://github.com/acme/web/commit/{sha}",
        "author": {"name": "Octo", "username": "octo"},
        "timestamp": "2026-12-10T10:00:00Z",
        "distinct": distinct,
    }


def push(env, branch, commits):
    payload = {
        "ref": f"refs/heads/{branch}",
        "commits": commits,
        "repository": {"id": 1, "full_name": "acme/web", "default_branch": "main"},
        "installation": {"id": 77},
    }
    ctx = EventContext(
        delivery=None,
        provider=Provider.GITHUB,
        host="github.com",
        event="push",
        action="",
        payload=payload,
        installation=env["installation"],
    )
    assert dispatch(ctx)
    return ctx.results[-1]


def state(issue):
    return Issue.objects.get(pk=issue.pk).state.name


@pytest.mark.django_db
class TestCommitLinking:
    def test_push_links_and_starts_then_default_branch_completes(self, env, client):
        push(env, "feature", [commit("a" * 40, "Tweak login\n\nFixes SBX-1"), commit("b" * 40, "wip")])
        entity = ExternalEntity.objects.get(kind=EntityKind.COMMIT)
        assert (entity.external_id, entity.state, entity.data["branch"]) == ("a" * 40, "pushed", "feature")
        assert ExternalEntity.objects.filter(kind=EntityKind.COMMIT).count() == 1  # "wip" isn't stored
        assert state(env["issues"][0]) == "In Progress"
        client.post.assert_called_once()
        assert client.post.call_args.args[0] == f"/repos/acme/web/commits/{'a' * 40}/comments"

        # The same commit merged into main (not distinct there) completes the item.
        push(env, "main", [commit("a" * 40, "Tweak login\n\nFixes SBX-1", distinct=False)])
        assert state(env["issues"][0]) == "Done"
        entity.refresh_from_db()
        assert entity.state == "default" and entity.data["branch"] == "feature"
        assert client.post.call_count == 1  # no second linkback for an unchanged link

    def test_squash_merge_commit_on_default_branch(self, env, client):
        push(env, "main", [commit("c" * 40, "Login rework (#12)\n\n* Fixes SBX-1\n* refs SBX-2")])
        assert state(env["issues"][0]) == "Done"
        assert state(env["issues"][1]) == "In Progress"  # contributes never completes

    def test_messages_without_magic_words_do_not_link(self, env, client):
        push(env, "feature", [commit("d" * 40, "SBX-1 tweak")])
        assert not WorkItemExternalLink.objects.exists()

    def test_never_moves_backwards(self, env, client):
        done = State.objects.get(name="Done")
        Issue.objects.filter(pk=env["issues"][0].pk).update(state=done)
        push(env, "feature", [commit("e" * 40, "Fixes SBX-1 follow up")])
        assert state(env["issues"][0]) == "Done"

    def test_non_distinct_commits_on_other_branches_are_skipped(self, env, client):
        push(env, "feature-2", [commit("f" * 40, "Fixes SBX-1", distinct=False)])
        assert not WorkItemExternalLink.objects.exists()

    def test_tags_and_deletions_are_ignored(self, env, client):
        ctx = EventContext(
            delivery=None,
            provider=Provider.GITHUB,
            host="github.com",
            event="push",
            action="",
            payload={"ref": "refs/tags/v1", "commits": [commit("1" * 40, "Fixes SBX-1")], "repository": {"id": 1}},
            installation=env["installation"],
        )
        dispatch(ctx)
        assert ctx.results[-1] == "ignored"
