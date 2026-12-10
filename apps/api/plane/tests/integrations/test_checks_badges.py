# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""C1: combined CI status, review data and per-project PR badges."""

from unittest.mock import MagicMock, patch

import pytest

from plane.integrations.events.registry import EventContext, dispatch
from plane.integrations.constants import Provider
from plane.integrations.github.checks import summarize
from plane.integrations.models import ExternalEntity

from .test_linking import pr_payload, setup  # noqa: F401 - fixture


@pytest.fixture(autouse=True)
def quiet(settings):
    settings.WEB_URL = "https://plane.example.test"
    with patch("plane.bgtasks.issue_activities_task.issue_activity.delay"):
        yield


@pytest.fixture
def client():
    github = MagicMock()
    github.post.return_value = {"id": 1}
    with patch("plane.integrations.github.client.GitHubClient.for_installation", return_value=github):
        yield github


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


@pytest.mark.unit
class TestSummarize:
    def test_failure_wins_and_statuses_dedupe_by_context(self):
        runs = [
            {"name": "build", "status": "completed", "conclusion": "success", "html_url": "u1"},
            {"name": "lint", "status": "completed", "conclusion": "failure", "html_url": "u2"},
            {"name": "e2e", "status": "in_progress", "conclusion": None},
        ]
        statuses = [
            {"context": "deploy", "state": "success", "target_url": "u3"},
            {"context": "deploy", "state": "pending"},  # older entry for the same context
        ]
        summary = summarize(runs, statuses, "abc")
        assert (summary["state"], summary["total"], summary["failed"], summary["pending"]) == ("failure", 4, 1, 1)
        assert summary["items"][0]["name"] == "lint"

    def test_pending_success_and_empty(self):
        assert summarize([{"name": "a", "status": "queued"}], [], "s")["state"] == "pending"
        assert summarize([{"name": "a", "status": "completed", "conclusion": "success"}], [], "s")["state"] == "success"
        assert summarize([{"name": "a", "status": "completed", "conclusion": "skipped"}], [], "s")["state"] == "neutral"
        assert summarize([], [], "s") == {
            "state": "neutral",
            "total": 0,
            "failed": 0,
            "pending": 0,
            "sha": "s",
            "items": [],
        }


@pytest.mark.django_db
class TestCheckEvents:
    def test_check_run_refreshes_pr_checks(self, setup, client):  # noqa: F811
        fire(setup, "pull_request", pr_payload(title="SBX-1"))
        client.paginate.return_value = iter([{"name": "build", "status": "completed", "conclusion": "success"}])
        client.get.return_value = {"statuses": [{"context": "ci/legacy", "state": "failure"}]}
        fire(
            setup,
            "check_run",
            {
                "action": "completed",
                "check_run": {"head_sha": "abc123"},
                "repository": {"id": 1, "full_name": "acme/web"},
            },
        )
        checks = ExternalEntity.objects.get().data["checks"]
        assert (checks["state"], checks["total"], checks["failed"]) == ("failure", 2, 1)
        assert client.paginate.call_args.args[0] == "/repos/acme/web/commits/abc123/check-runs"

    def test_new_head_commit_clears_stale_checks(self, setup, client):  # noqa: F811
        fire(setup, "pull_request", pr_payload(title="SBX-1"))
        entity = ExternalEntity.objects.get()
        ExternalEntity.objects.filter(pk=entity.pk).update(data={**entity.data, "checks": {"state": "success"}})
        payload = pr_payload("synchronize", title="SBX-1", updated_at="2026-12-10T11:00:00Z")
        payload["pull_request"]["head"]["sha"] = "def456"
        fire(setup, "pull_request", payload)
        data = ExternalEntity.objects.get().data
        assert data["head_sha"] == "def456" and "checks" not in data


@pytest.mark.django_db
class TestBadges:
    def url(self, workspace, project):
        return f"/api/integrations/workspaces/{workspace.slug}/projects/{project.id}/github/badges/"

    def test_badges_summarise_prs_per_item(self, setup, client, session_client, workspace):  # noqa: F811
        fire(setup, "pull_request", pr_payload(number=1, title="SBX-1 a"))
        fire(setup, "pull_request", pr_payload(number=2, title="SBX-1 b", draft=True))
        fire(setup, "pull_request", pr_payload(number=3, title="SBX-2", state="closed", merged=True))
        fire(setup, "pull_request", pr_payload(number=4, body="related to SBX-3"))
        first = ExternalEntity.objects.get(number=1)
        ExternalEntity.objects.filter(pk=first.pk).update(data={**first.data, "checks": {"state": "failure"}})

        with patch("plane.integrations.api.development.is_github_integration_enabled", return_value=True):
            body = session_client.get(self.url(workspace, setup["project"])).json()
        items = body["items"]
        issues = setup["issues"]
        assert items[str(issues[0].id)] == {"count": 2, "state": "open", "checks": "failure"}
        assert items[str(issues[1].id)] == {"count": 1, "state": "merged", "checks": None}
        assert str(issues[2].id) not in items  # "related" links don't badge

    def test_disabled(self, setup, session_client, workspace):  # noqa: F811
        with patch("plane.integrations.api.development.is_github_integration_enabled", return_value=False):
            assert session_client.get(self.url(workspace, setup["project"])).json() == {"enabled": False, "items": {}}
