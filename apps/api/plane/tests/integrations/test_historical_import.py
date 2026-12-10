# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""D3: historical import of existing GitHub issues."""

# ruff: noqa: F811  (pytest fixtures imported from test_issue_sync are used as arguments)

from unittest.mock import patch

import pytest
from django.utils import timezone

from plane.db.models import Issue, IssueComment, Label, WorkspaceMember
from plane.integrations.github import historical_import
from plane.integrations.github.comment_sync import PLANE_MARK, sync_comment_outbound
from plane.integrations.github.errors import GitHubRateLimited, GitHubRequestError, GitHubServerError
from plane.integrations.models import IntegrationImportJob, SyncRecord, WorkItemExternalLink

from .test_issue_sync import FakeGitHub, env, gh_issue, github, quiet, synced_issue  # noqa: F401


class FakeImportGitHub(FakeGitHub):
    """Pages through a repository's issues like GET /repos/{repo}/issues does."""

    def __init__(self, repo_issues, comments=None, per_page=3):
        super().__init__()
        self.repo_issues = repo_issues
        self.comments = comments or {}
        self.per_page = per_page
        self.page_requests = []
        self.fail = {}  # (page) -> exception raised once when that page is fetched
        self.fail_comments = {}  # issue number -> exception raised once when its comments are listed

    def get(self, path, params=None, **kwargs):
        assert path == "/repos/acme/web/issues"
        params = params or {}
        self.page_requests.append(dict(params))
        page = params["page"]
        if page in self.fail:
            raise self.fail.pop(page)
        items = list(self.repo_issues)
        if params.get("state", "open") != "all":
            items = [item for item in items if item["state"] == params.get("state", "open")]
        if params.get("labels"):
            items = [item for item in items if params["labels"] in {label["name"] for label in item["labels"]}]
        if params.get("since"):
            items = [item for item in items if item["updated_at"] >= params["since"]]
        start = (page - 1) * self.per_page
        return items[start : start + self.per_page]

    def paginate(self, path, params=None, item_key=None):
        if path.endswith("/comments"):
            number = int(path.split("/")[-2])
            if number in self.fail_comments:
                raise self.fail_comments.pop(number)
            return iter(self.comments.get(number, []))
        return super().paginate(path, params, item_key)


def comment(comment_id, body, login="stranger", user_id=999):
    return {"id": comment_id, "body": body, "user": {"login": login, "id": user_id}}


@pytest.fixture
def per_page(monkeypatch):
    monkeypatch.setattr(historical_import, "PER_PAGE", 3)


@pytest.fixture
def enqueued(monkeypatch):
    calls = []
    monkeypatch.setattr(
        historical_import, "enqueue", lambda job_id, countdown=0: calls.append((str(job_id), countdown))
    )
    return calls


def fake(issues, **kwargs):
    client = FakeImportGitHub(issues, **kwargs)
    return patch("plane.integrations.github.client.GitHubClient.for_installation", return_value=client), client


def new_job(env, **filters):
    return IntegrationImportJob.objects.create(
        workspace_id=env["mapping"].workspace_id,
        mapping=env["mapping"],
        filters={"state": "all", "labels": [], **filters},
        started_by=env["user"],
    )


def drain(job, enqueued, limit=20):
    """Run the job like the worker would, following every re-enqueue."""
    outcomes = [historical_import.run_import(job.id)]
    while enqueued and len(outcomes) < limit:
        enqueued.pop(0)
        outcomes.append(historical_import.run_import(job.id))
    job.refresh_from_db()
    return outcomes


@pytest.mark.django_db
class TestImportJob:
    def test_pages_through_issues_skipping_pull_requests(self, env, per_page, enqueued):
        issues = [gh_issue(n, f"Issue {n}") for n in range(1, 8)]
        issues[2]["pull_request"] = {"url": "https://api.github.com/repos/acme/web/pulls/3"}
        context, client = fake(issues)
        with context:
            outcomes = drain(new_job(env), enqueued)
        job = IntegrationImportJob.objects.get()
        assert outcomes == ["next", "next", "completed"]
        assert job.status == "completed" and job.finished_at is not None
        assert (job.imported_count, job.skipped_count, job.failed_count) == (6, 0, 0)
        assert [p["page"] for p in client.page_requests] == [1, 2, 3]
        assert client.page_requests[0]["sort"] == "created" and client.page_requests[0]["direction"] == "asc"
        assert not WorkItemExternalLink.objects.filter(entity__number=3).exists()
        assert synced_issue(1).name == "Issue 1" and synced_issue(7).name == "Issue 7"

    def test_reuses_inbound_mapping_for_fields(self, env, per_page, enqueued):
        closed = gh_issue(1, "Old bug", state="closed", state_reason="completed", labels=["bug", "priority: high"])
        context, _ = fake([closed])
        with context:
            drain(new_job(env), enqueued)
        issue = synced_issue(1)
        assert issue.state == env["states"]["Done"]
        assert issue.priority == "high"
        assert list(Label.objects.filter(label_issue__issue=issue).values_list("name", flat=True)) == ["bug"]
        assert SyncRecord.objects.get(issue=issue, comment__isnull=True).snapshot["title"] == "Old bug"

    def test_imports_regardless_of_label_trigger(self, env, per_page, enqueued):
        env["mapping"].issue_sync_trigger = "label"
        env["mapping"].save()
        context, _ = fake([gh_issue(1, "No plane label")])
        with context:
            drain(new_job(env), enqueued)
        assert synced_issue(1).name == "No plane label"

    def test_skips_already_linked_issues_and_is_idempotent(self, env, per_page, enqueued):
        issues = [gh_issue(n, f"Issue {n}") for n in range(1, 5)]
        context, _ = fake(issues)
        with context:
            drain(new_job(env), enqueued)
            second = new_job(env)
            drain(second, enqueued)
        assert Issue.objects.filter(project=env["project"]).count() == 4
        assert (second.imported_count, second.skipped_count) == (0, 4)

    def test_state_filter(self, env, per_page, enqueued):
        issues = [gh_issue(1, "Open"), gh_issue(2, "Closed", state="closed"), gh_issue(3, "Open too")]
        context, client = fake(issues)
        with context:
            job = new_job(env, state="closed")
            drain(job, enqueued)
        assert client.page_requests[0]["state"] == "closed"
        assert job.imported_count == 1 and synced_issue(2).name == "Closed"

    def test_labels_filter_any_of(self, env, per_page, enqueued):
        issues = [
            gh_issue(1, "Bug", labels=["bug"]),
            gh_issue(2, "Feature", labels=["Feature"]),
            gh_issue(3, "Docs", labels=["docs"]),
        ]
        context, client = fake(issues)
        with context:
            job = new_job(env, labels=["bug", "feature"])
            drain(job, enqueued)
        assert "labels" not in client.page_requests[0]  # GitHub would AND them
        assert job.imported_count == 2
        assert set(WorkItemExternalLink.objects.values_list("entity__number", flat=True)) == {1, 2}

    def test_single_label_and_since_go_to_github(self, env, per_page, enqueued):
        issues = [
            gh_issue(1, "Old", labels=["bug"], updated="2025-01-01T00:00:00Z"),
            gh_issue(2, "New", labels=["bug"], updated="2026-06-01T00:00:00Z"),
            gh_issue(3, "New, no label", updated="2026-06-01T00:00:00Z"),
        ]
        context, client = fake(issues)
        with context:
            job = new_job(env, labels=["bug"], since="2026-01-01T00:00:00Z")
            drain(job, enqueued)
        assert client.page_requests[0]["labels"] == "bug"
        assert client.page_requests[0]["since"] == "2026-01-01T00:00:00Z"
        assert job.imported_count == 1 and synced_issue(2).name == "New"

    def test_rate_limit_reenqueues_with_retry_after(self, env, per_page, enqueued):
        issues = [gh_issue(n, f"Issue {n}") for n in range(1, 6)]
        context, client = fake(issues)
        client.fail[2] = GitHubRateLimited("rate limited", status=403, retry_after=120)
        with context:
            job = new_job(env)
            assert historical_import.run_import(job.id) == "next"
            enqueued.clear()
            assert historical_import.run_import(job.id) == "rate-limited"
            job.refresh_from_db()
            assert enqueued == [(str(job.id), 120)]
            assert job.status == "running" and job.next_run_at is not None and job.locked_until is None
            assert job.page == 2 and job.last_error == ""
            enqueued.clear()
            assert historical_import.run_import(job.id) == "completed"
        job.refresh_from_db()
        assert job.status == "completed" and job.imported_count == 5 and job.next_run_at is None

    def test_rate_limit_mid_page_resumes_from_cursor(self, env, per_page, enqueued):
        issues = [gh_issue(n, f"Issue {n}") for n in range(1, 5)]
        context, client = fake(issues, comments={2: [comment(70, "first")]})
        client.fail_comments[2] = GitHubRateLimited("rate limited", retry_after=30)
        with context:
            job = new_job(env)
            assert historical_import.run_import(job.id) == "rate-limited"
            job.refresh_from_db()
            # Issue 2 exists but its comments are pending: the cursor points at it.
            assert (job.page, job.index, job.imported_count) == (1, 1, 1)
            assert job.current_entity.number == 2
            assert enqueued == [(str(job.id), 30)]
            enqueued.clear()
            outcomes = drain(job, enqueued)
        assert outcomes == ["next", "completed"]
        assert (job.imported_count, job.skipped_count) == (4, 0)
        assert job.current_entity is None
        assert IssueComment.objects.get(issue=synced_issue(2)).external_id == "70"
        assert Issue.objects.filter(project=env["project"]).count() == 4

    def test_resume_from_saved_cursor(self, env, per_page, enqueued):
        issues = [gh_issue(n, f"Issue {n}") for n in range(1, 6)]
        context, client = fake(issues)
        job = new_job(env)
        IntegrationImportJob.objects.filter(pk=job.pk).update(page=2, index=1)
        with context:
            drain(job, enqueued)
        assert client.page_requests[0]["page"] == 2
        assert set(WorkItemExternalLink.objects.values_list("entity__number", flat=True)) == {5}

    def test_cancellation_stops_between_items_and_pages(self, env, per_page, enqueued):
        issues = [gh_issue(n, f"Issue {n}") for n in range(1, 8)]
        context, _ = fake(issues)
        job = new_job(env)
        with context:
            assert historical_import.run_import(job.id) == "next"
            assert historical_import.cancel_import(job)
            enqueued.clear()
            assert historical_import.run_import(job.id) == "not-runnable"
        job.refresh_from_db()
        assert job.status == "cancelled" and job.finished_at is not None
        assert Issue.objects.filter(project=env["project"]).count() == 3
        assert not historical_import.cancel_import(job)

    def test_cancel_during_a_page(self, env, per_page, enqueued):
        issues = [gh_issue(n, f"Issue {n}") for n in range(1, 4)]
        context, _ = fake(issues)
        job = new_job(env)
        real_create = historical_import.create_from_github

        def create_then_cancel(*args, **kwargs):
            issue = real_create(*args, **kwargs)
            IntegrationImportJob.objects.filter(pk=job.pk).update(status="cancelled")
            return issue

        with context, patch.object(historical_import, "create_from_github", side_effect=create_then_cancel):
            assert historical_import.run_import(job.id) == "cancelled"
        job.refresh_from_db()
        assert job.status == "cancelled" and job.locked_until is None and not enqueued
        assert Issue.objects.filter(project=env["project"]).count() == 1

    def test_one_bad_issue_is_counted_and_skipped(self, env, per_page, enqueued):
        issues = [gh_issue(1, "Fine"), gh_issue(2, "Broken"), gh_issue(3, "Fine too")]
        context, _ = fake(issues)
        real_create = historical_import.create_from_github

        def flaky(mapping, entity, gh, client):
            if gh["number"] == 2:
                raise ValueError("boom")
            return real_create(mapping, entity, gh, client)

        with context, patch.object(historical_import, "create_from_github", side_effect=flaky):
            job = new_job(env)
            drain(job, enqueued)
        assert job.status == "completed"
        assert (job.imported_count, job.failed_count) == (2, 1)
        assert "#2" in job.last_error and "boom" in job.last_error

    def test_transient_errors_retry_then_fail_and_resume(self, env, per_page, enqueued, monkeypatch):
        monkeypatch.setattr(historical_import, "MAX_ATTEMPTS", 2)
        context, client = fake([gh_issue(1, "One")])
        client.fail[1] = GitHubServerError("bad gateway", status=502)
        job = new_job(env)
        with context:
            assert historical_import.run_import(job.id) == "retrying"
            job.refresh_from_db()
            assert job.attempts == 1 and len(enqueued) == 1
            enqueued.clear()
            client.fail[1] = GitHubServerError("bad gateway", status=502)
            assert historical_import.run_import(job.id) == "failed"
            job.refresh_from_db()
            assert job.status == "failed" and "bad gateway" in job.last_error

            assert historical_import.resume_import(job)
            job.refresh_from_db()
            assert job.status == "queued" and job.attempts == 0 and enqueued
            enqueued.clear()
            assert historical_import.run_import(job.id) == "completed"
        assert synced_issue(1).name == "One"

    def test_permanent_error_fails(self, env, per_page, enqueued):
        context, client = fake([])
        client.fail[1] = GitHubRequestError("Not allowed", status=403)
        job = new_job(env)
        with context:
            assert historical_import.run_import(job.id) == "failed"
        job.refresh_from_db()
        assert job.status == "failed" and "Not allowed" in job.last_error and not enqueued

    def test_lease_blocks_a_second_worker(self, env, per_page, enqueued):
        job = new_job(env)
        IntegrationImportJob.objects.filter(pk=job.pk).update(
            status="running", locked_until=timezone.now() + historical_import.LEASE
        )
        assert historical_import.run_import(job.id) == "not-runnable"
        assert not historical_import.resume_import(job)  # it is running, not stalled

    def test_mapping_no_longer_inbound_fails_the_job(self, env, per_page, enqueued):
        env["mapping"].issue_sync_direction = "outbound"
        env["mapping"].save()
        job = new_job(env)
        assert historical_import.run_import(job.id) == "failed"
        job.refresh_from_db()
        assert job.status == "failed"


@pytest.mark.django_db
class TestImportComments:
    def test_comments_imported_and_not_echoed(self, env, per_page, enqueued):
        comments = {
            1: [
                comment(80, "First!"),
                comment(81, "<!-- plane-linkback -->\nlinks"),
                comment(82, f"from plane\n\n{PLANE_MARK}"),
                comment(83, "Second"),
            ]
        }
        context, client = fake([gh_issue(1, "Chatty")], comments=comments)
        with context:
            drain(new_job(env), enqueued)
        issue = synced_issue(1)
        imported = IssueComment.objects.filter(issue=issue).order_by("created_at")
        assert [c.external_id for c in imported] == ["80", "83"]
        assert imported[0].comment_html.startswith("<p><em>@stranger on GitHub</em></p>")
        assert all(c.external_source == "github" for c in imported)
        assert SyncRecord.objects.filter(comment__in=imported).count() == 2

        client.calls.clear()
        assert sync_comment_outbound(imported[0].id, client=client) == {}
        assert not [call for call in client.calls if call[0] in ("POST", "PATCH") and "/comments" in call[1]]

    def test_comment_already_imported_is_not_duplicated(self, env, per_page, enqueued):
        context, client = fake([gh_issue(1, "Chatty")], comments={1: [comment(80, "Hi")]})
        with context:
            job = new_job(env)
            drain(job, enqueued)
            issue = synced_issue(1)
            entity = WorkItemExternalLink.objects.get(issue=issue).entity
            assert historical_import.import_comments(issue, entity, env["mapping"], client) == 0
        assert IssueComment.objects.filter(issue=issue).count() == 1

    def test_comments_off_skips_them(self, env, per_page, enqueued):
        env["mapping"].field_map = {"comments": False}
        env["mapping"].save()
        context, _ = fake([gh_issue(1, "Quiet")], comments={1: [comment(80, "Hi")]})
        with context:
            drain(new_job(env), enqueued)
        assert not IssueComment.objects.filter(issue=synced_issue(1)).exists()

    def test_zero_comment_count_skips_the_call(self, env, per_page, enqueued):
        issue = gh_issue(1, "Nothing said")
        issue["comments"] = 0
        context, client = fake([issue], comments={1: [comment(80, "never listed")]})
        with context:
            drain(new_job(env), enqueued)
        assert not IssueComment.objects.exists()


@pytest.mark.django_db
class TestImportApi:
    def url(self, workspace, env, suffix=""):
        base = f"/api/integrations/workspaces/{workspace.slug}/github/issue-sync"
        return f"{base}/{env['mapping'].id}/imports/{suffix}"

    def test_start_list_cancel(self, env, session_client, workspace, enqueued):
        response = session_client.post(
            self.url(workspace, env),
            {"state": "closed", "labels": ["bug", " bug ", ""], "since": "2026-01-02"},
            format="json",
        )
        assert response.status_code == 201, response.json()
        body = response.json()
        assert body["status"] == "queued"
        assert body["filters"] == {"state": "closed", "labels": ["bug"], "since": "2026-01-02T00:00:00Z"}
        assert body["started_by"]["id"] == str(env["user"].id)
        assert enqueued == [(body["id"], 0)]

        assert session_client.post(self.url(workspace, env), {"state": "all"}, format="json").status_code == 409

        listed = session_client.get(self.url(workspace, env)).json()["jobs"]
        assert [job["id"] for job in listed] == [body["id"]]

        cancel = session_client.post(self.url(workspace, env, f"{body['id']}/cancel/"))
        assert cancel.status_code == 200 and cancel.json()["status"] == "cancelled"
        assert session_client.post(self.url(workspace, env, f"{body['id']}/cancel/")).status_code == 400
        assert session_client.post(self.url(workspace, env, f"{body['id']}/resume/")).status_code == 400
        assert session_client.post(self.url(workspace, env), {"state": "open"}, format="json").status_code == 201

    def test_resume_failed_job(self, env, session_client, workspace, enqueued):
        job = new_job(env)
        IntegrationImportJob.objects.filter(pk=job.pk).update(status="failed", last_error="boom", page=3)
        response = session_client.post(self.url(workspace, env, f"{job.id}/resume/"))
        assert response.status_code == 200
        assert response.json()["status"] == "queued" and response.json()["page"] == 3
        assert response.json()["last_error"] == ""
        assert session_client.post(self.url(workspace, env, f"{job.id}/explode/")).status_code == 404

    @pytest.mark.parametrize(
        "payload",
        [{"state": "merged"}, {"labels": [1, 2]}, {"since": "yesterday"}, {"since": "2026-13-45"}],
    )
    def test_invalid_filters(self, env, session_client, workspace, enqueued, payload):
        response = session_client.post(self.url(workspace, env), payload, format="json")
        assert response.status_code == 400
        assert not IntegrationImportJob.objects.exists()

    def test_outbound_only_mapping_cannot_import(self, env, session_client, workspace, enqueued):
        env["mapping"].issue_sync_direction = "outbound"
        env["mapping"].save()
        assert session_client.post(self.url(workspace, env), {"state": "all"}, format="json").status_code == 400

    def test_non_admins_are_forbidden(self, env, session_client, workspace, enqueued):
        job = new_job(env)
        WorkspaceMember.objects.filter(workspace=workspace, member=env["user"]).update(role=15)
        assert session_client.get(self.url(workspace, env)).status_code == 403
        assert session_client.post(self.url(workspace, env), {"state": "all"}, format="json").status_code == 403
        assert session_client.post(self.url(workspace, env, f"{job.id}/cancel/")).status_code == 403
        job.refresh_from_db()
        assert job.status == "queued"

    def test_job_from_another_mapping_is_not_found(self, env, session_client, workspace, enqueued):
        from plane.db.models import Project
        from plane.integrations.models import IntegrationRepoProjectMapping

        other_project = Project.objects.create(name="Other", identifier="OTH", workspace=workspace)
        other = IntegrationRepoProjectMapping.objects.create(
            repository=env["mapping"].repository, project=other_project, issue_sync_direction="outbound"
        )
        job = IntegrationImportJob.objects.create(workspace_id=workspace.id, mapping=other, filters={})
        assert session_client.post(self.url(workspace, env, f"{job.id}/cancel/")).status_code == 404
