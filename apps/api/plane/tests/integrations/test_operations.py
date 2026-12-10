# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""J1: health page (deliveries, replay, retention, GitHub delivery log, rate limits), resync, sync errors, reset."""

import uuid
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from django.utils import timezone

from plane.db.models import IssueComment, WorkspaceMember
from plane.integrations import operations
from plane.integrations.constants import DeliveryStatus, EntityKind, LinkType
from plane.integrations.github.errors import GitHubNotFound, GitHubServerError
from plane.integrations.models import (
    ExternalEntity,
    IntegrationInstallation,
    IntegrationRepository,
    SyncRecord,
    WebhookDelivery,
    WorkItemExternalLink,
)
from plane.integrations.tasks import process_webhook_delivery, resync_installation_pull_requests
from plane.license.models import InstanceConfiguration

from .test_app_install_accounts import instance_admin  # noqa: F401 - fixture
from .test_linking import pr_payload, setup  # noqa: F401 - fixture
from .test_webhook_pipeline import enabled, isolated_registry, post_webhook  # noqa: F401 - fixtures

HEALTH = "/api/integrations/github/health/"


def delivery(status=DeliveryStatus.PROCESSED, event="pull_request", action="opened", age=None, **kwargs):
    row = WebhookDelivery.objects.create(
        delivery_id=str(uuid.uuid4()),
        event=event,
        action=action,
        status=status,
        payload=kwargs.pop("payload", {"action": action}),
        **kwargs,
    )
    if age is not None:
        WebhookDelivery.objects.filter(pk=row.pk).update(
            created_at=timezone.now() - age, updated_at=timezone.now() - age
        )
        row.refresh_from_db()
    return row


def ws_url(workspace, suffix):
    return f"/api/integrations/workspaces/{workspace.slug}/github/{suffix}"


def make_non_admin(workspace, user):
    WorkspaceMember.objects.filter(workspace=workspace, member=user).update(role=15)


class FakeRedis:
    def __init__(self):
        self.store = {}

    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.store:
            return None
        self.store[key] = value
        return True


def response(json_body, next_url=None):
    resp = MagicMock()
    resp.json.return_value = json_body
    resp.links = {"next": {"url": next_url}} if next_url else {}
    return resp


# --- permissions -------------------------------------------------------------------

ADMIN_ENDPOINTS = [
    ("get", HEALTH),
    ("patch", HEALTH),
    ("get", f"{HEALTH}deliveries/"),
    ("post", f"{HEALTH}deliveries/replay/"),
    ("post", f"{HEALTH}deliveries/prune/"),
    ("get", f"{HEALTH}deliveries/{uuid.uuid4()}/"),
    ("post", f"{HEALTH}deliveries/{uuid.uuid4()}/replay/"),
    ("get", f"{HEALTH}hook-deliveries/"),
    ("post", f"{HEALTH}hook-deliveries/123/redeliver/"),
    ("post", f"{HEALTH}test/"),
    ("get", f"{HEALTH}rate-limits/"),
]


@pytest.mark.django_db
@pytest.mark.parametrize("method,url", ADMIN_ENDPOINTS)
def test_health_endpoints_require_instance_admin(session_client, method, url):
    assert getattr(session_client, method)(url, {}, format="json").status_code == 403


WORKSPACE_ENDPOINTS = [
    ("post", "installations/{installation}/resync/"),
    ("get", "sync-errors/"),
    ("post", "sync-errors/retry/"),
    ("post", "sync-errors/{record}/"),
    ("delete", "sync-errors/{record}/"),
    ("post", "reset/"),
]


@pytest.mark.django_db
@pytest.mark.parametrize("method,suffix", WORKSPACE_ENDPOINTS)
def test_workspace_operations_require_workspace_admin(session_client, workspace, create_user, setup, method, suffix):  # noqa: F811
    make_non_admin(workspace, create_user)
    url = ws_url(workspace, suffix.format(installation=setup["installation"].id, record=uuid.uuid4()))
    with patch("plane.integrations.api.operations.sync_repositories") as sync:
        assert getattr(session_client, method)(url, {"confirm": workspace.slug}, format="json").status_code == 403
    sync.assert_not_called()


# --- health page -------------------------------------------------------------------


@pytest.mark.django_db
class TestHealthSummaryAndList:
    def test_summary_counts_last_24h_and_last_event(self, session_client, instance_admin, setup):  # noqa: F811
        delivery(DeliveryStatus.PROCESSED)
        delivery(DeliveryStatus.FAILED, event="push", action="")
        delivery(DeliveryStatus.DEAD, age=timedelta(days=2))
        latest = delivery(DeliveryStatus.IGNORED, event="star", action="created")

        body = session_client.get(HEALTH).json()
        assert body["last_24h"]["processed"] == 1
        assert body["last_24h"]["failed"] == 1
        assert body["last_24h"]["ignored"] == 1
        assert body["last_24h"]["dead"] == 0
        assert body["totals"]["dead"] == 1
        assert body["last_event"] == "star.created"
        assert body["last_event_at"].startswith(latest.created_at.isoformat()[:19])
        assert body["retention_days"] == 14
        assert body["events"] == ["pull_request", "push", "star"]
        assert body["installations"][0]["account_login"] == "acme"
        assert body["installations"][0]["workspace"] == setup["installation"].workspace.slug

    def test_list_filters_and_paginates(self, session_client, instance_admin, setup):  # noqa: F811
        for _ in range(3):
            delivery(DeliveryStatus.PROCESSED, external_installation_id=77)
        failed = delivery(
            DeliveryStatus.FAILED, last_error="GitHubServerError: GitHub 502", external_installation_id=77
        )
        delivery(DeliveryStatus.DEAD, event="push", external_installation_id=99)

        url = f"{HEALTH}deliveries/"
        page = session_client.get(url, {"per_page": 2, "page": 2}).json()
        assert (page["count"], page["total_pages"], len(page["results"])) == (5, 3, 2)

        by_status = session_client.get(url, {"status": "failed,dead"}).json()
        assert {row["status"] for row in by_status["results"]} == {"failed", "dead"}

        by_event = session_client.get(url, {"event": "push"}).json()
        assert [row["event"] for row in by_event["results"]] == ["push"]

        by_installation = session_client.get(url, {"installation": "77", "status": "failed"}).json()
        row = by_installation["results"][0]
        assert by_installation["count"] == 1 and row["id"] == str(failed.id)
        assert row["account_login"] == "acme" and row["can_replay"] is True
        assert "payload" not in row

        searched = session_client.get(url, {"search": "GitHub 502"}).json()
        assert [row["id"] for row in searched["results"]] == [str(failed.id)]

    def test_detail_has_payload_summary_and_error(self, session_client, instance_admin):  # noqa: F811
        row = delivery(
            DeliveryStatus.DEAD,
            last_error="KeyError: 'x'",
            payload={
                "action": "opened",
                "pull_request": {"number": 12, "title": "Fix", "html_url": "https://github.com/acme/web/pull/12"},
                "repository": {"full_name": "acme/web"},
                "sender": {"login": "octo"},
                "installation": {"id": 77},
            },
        )
        body = session_client.get(f"{HEALTH}deliveries/{row.id}/").json()
        assert body["last_error"] == "KeyError: 'x'"
        assert body["summary"]["repository"] == "acme/web"
        assert body["summary"]["pull_request"]["number"] == 12
        assert body["summary"]["sender"] == "octo"
        assert '"action": "opened"' in body["payload"] and body["payload_truncated"] is False
        assert session_client.get(f"{HEALTH}deliveries/{uuid.uuid4()}/").status_code == 404


@pytest.mark.django_db
class TestReplay:
    def test_replay_single_delivery(self, session_client, instance_admin, django_capture_on_commit_callbacks):  # noqa: F811
        row = delivery(DeliveryStatus.DEAD, attempts=8, last_error="boom")
        with patch("plane.integrations.tasks.process_webhook_delivery.delay") as delay:
            with django_capture_on_commit_callbacks(execute=True):
                result = session_client.post(f"{HEALTH}deliveries/{row.id}/replay/")
        assert result.status_code == 202
        row.refresh_from_db()
        assert (row.status, row.attempts, row.last_error) == (DeliveryStatus.RECEIVED, 0, "")
        delay.assert_called_once_with(str(row.id))

    def test_replay_refuses_delivery_in_flight(self, session_client, instance_admin):  # noqa: F811
        running = delivery(DeliveryStatus.PROCESSING)
        assert session_client.post(f"{HEALTH}deliveries/{running.id}/replay/").status_code == 409
        stale = delivery(DeliveryStatus.PROCESSING, age=timedelta(hours=1))
        with patch("plane.integrations.tasks.process_webhook_delivery.delay"):
            assert session_client.post(f"{HEALTH}deliveries/{stale.id}/replay/").status_code == 202
        assert session_client.post(f"{HEALTH}deliveries/{uuid.uuid4()}/replay/").status_code == 404

    def test_bulk_replay_failed_and_dead(self, session_client, instance_admin, django_capture_on_commit_callbacks):  # noqa: F811
        failed = delivery(DeliveryStatus.FAILED, attempts=2)
        dead = delivery(DeliveryStatus.DEAD, attempts=8)
        done = delivery(DeliveryStatus.PROCESSED, attempts=1)
        with patch("plane.integrations.tasks.process_webhook_delivery.delay") as delay:
            with django_capture_on_commit_callbacks(execute=True):
                result = session_client.post(f"{HEALTH}deliveries/replay/", {}, format="json")
        assert result.status_code == 202 and result.json()["replayed"] == 2
        assert {call.args[0] for call in delay.call_args_list} == {str(failed.id), str(dead.id)}
        done.refresh_from_db()
        assert done.status == DeliveryStatus.PROCESSED

        with patch("plane.integrations.tasks.process_webhook_delivery.delay"):
            only_dead = session_client.post(f"{HEALTH}deliveries/replay/", {"statuses": ["dead"]}, format="json")
        assert only_dead.json()["replayed"] == 0  # both were reset to received above

    def test_bulk_replay_rejects_other_statuses(self, session_client, instance_admin):  # noqa: F811
        result = session_client.post(f"{HEALTH}deliveries/replay/", {"statuses": ["processed"]}, format="json")
        assert result.status_code == 400

    def test_processing_logs_carry_delivery_fields(self, isolated_registry):  # noqa: F811
        isolated_registry.on("github", "pull_request")(lambda ctx: None)
        row = delivery(DeliveryStatus.RECEIVED, external_installation_id=77)
        with patch("plane.integrations.tasks.logger") as logger:
            assert process_webhook_delivery(str(row.id)) == "processed"
        extra = logger.info.call_args.kwargs["extra"]
        assert extra["github_delivery"] == row.delivery_id
        assert (extra["event"], extra["action"], extra["installation"]) == ("pull_request", "opened", 77)
        assert "duration_ms" in extra


@pytest.mark.django_db
class TestRetention:
    def test_prune_keeps_failures_and_recent_rows(self):
        old = timedelta(days=20)
        old_processed = delivery(DeliveryStatus.PROCESSED, age=old)
        old_ignored = delivery(DeliveryStatus.IGNORED, age=old)
        old_failed = delivery(DeliveryStatus.FAILED, age=old)
        old_dead = delivery(DeliveryStatus.DEAD, age=old)
        recent = delivery(DeliveryStatus.PROCESSED, age=timedelta(days=3))

        assert operations.prune_deliveries() == 2
        remaining = set(WebhookDelivery.objects.values_list("id", flat=True))
        assert remaining == {old_failed.id, old_dead.id, recent.id}
        assert old_processed.id not in remaining and old_ignored.id not in remaining
        assert operations.prune_deliveries(days=1) == 1

    def test_retention_is_configurable(self, session_client, instance_admin, monkeypatch):  # noqa: F811
        monkeypatch.setenv(operations.RETENTION_KEY, "5")
        assert operations.retention_days() == 5
        monkeypatch.setenv(operations.RETENTION_KEY, "nonsense")
        assert operations.retention_days() == 14
        monkeypatch.delenv(operations.RETENTION_KEY)

        assert session_client.patch(HEALTH, {"retention_days": 0}, format="json").status_code == 400
        assert session_client.patch(HEALTH, {"retention_days": "x"}, format="json").status_code == 400
        assert session_client.patch(HEALTH, {}, format="json").status_code == 400
        body = session_client.patch(HEALTH, {"retention_days": 3}, format="json").json()
        assert body["retention_days"] == 3
        assert InstanceConfiguration.objects.get(key=operations.RETENTION_KEY).value == "3"

        delivery(DeliveryStatus.PROCESSED, age=timedelta(days=4))
        pruned = session_client.post(f"{HEALTH}deliveries/prune/").json()
        assert pruned == {"deleted": 1, "retention_days": 3}

    def test_schedule_prune_runs_at_most_once_per_interval(self, django_capture_on_commit_callbacks):
        fake = FakeRedis()
        with (
            patch("plane.integrations.operations._redis", return_value=fake),
            patch("plane.integrations.tasks.prune_webhook_deliveries.delay") as delay,
        ):
            with django_capture_on_commit_callbacks(execute=True):
                assert operations.schedule_prune() is True
                assert operations.schedule_prune() is False
        delay.assert_called_once_with()
        assert operations.PRUNE_LOCK_KEY in fake.store

    def test_schedule_prune_survives_redis_errors(self):
        broken = MagicMock()
        broken.set.side_effect = ConnectionError("redis down")
        with patch("plane.integrations.operations._redis", return_value=broken):
            assert operations.schedule_prune() is False

    def test_webhook_ingress_schedules_prune(self, enabled):  # noqa: F811
        with patch("plane.integrations.webhooks.views.schedule_prune") as hook:
            assert post_webhook({"zen": "hi"}).status_code == 202
        hook.assert_called_once_with()

    def test_prune_task(self):
        from plane.integrations.tasks import prune_webhook_deliveries

        delivery(DeliveryStatus.IGNORED, age=timedelta(days=30))
        assert prune_webhook_deliveries() == 1


@pytest.mark.django_db
class TestGitHubSide:
    def test_hook_deliveries_are_marked_when_stored(self, session_client, instance_admin):  # noqa: F811
        stored = delivery(DeliveryStatus.PROCESSED)
        client = MagicMock()
        client.request.return_value = response(
            [
                {"id": 1, "guid": stored.delivery_id, "status_code": 202, "event": "pull_request", "status": "OK"},
                {"id": 2, "guid": "missing-guid", "status_code": 502, "event": "push", "status": "Bad gateway"},
            ],
            next_url="https://api.github.com/app/hook/deliveries?per_page=50&cursor=v1_abc",
        )
        with patch("plane.integrations.api.operations.GitHubClient.for_app", return_value=client):
            body = session_client.get(f"{HEALTH}hook-deliveries/", {"per_page": 50}).json()
        assert [row["stored"] for row in body["results"]] == [True, False]
        assert body["results"][1]["status_code"] == 502
        assert body["next_cursor"] == "v1_abc"
        client.request.assert_called_once_with("GET", "/app/hook/deliveries", params={"per_page": 50})

    def test_redeliver_calls_github(self, session_client, instance_admin):  # noqa: F811
        client = MagicMock()
        with patch("plane.integrations.api.operations.GitHubClient.for_app", return_value=client):
            result = session_client.post(f"{HEALTH}hook-deliveries/42/redeliver/")
        assert result.status_code == 202
        client.post.assert_called_once_with("/app/hook/deliveries/42/attempts")

    def test_test_delivery_prefers_a_ping(self, session_client, instance_admin):  # noqa: F811
        client = MagicMock()
        client.get.return_value = [
            {"id": 9, "guid": "g9", "event": "push"},
            {"id": 3, "guid": "g3", "event": "ping"},
        ]
        with patch("plane.integrations.api.operations.GitHubClient.for_app", return_value=client):
            result = session_client.post(f"{HEALTH}test/")
        assert result.status_code == 202
        assert result.json()["redelivered"] == {"id": 3, "guid": "g3", "event": "ping"}
        client.post.assert_called_once_with("/app/hook/deliveries/3/attempts")

        client.get.return_value = []
        with patch("plane.integrations.api.operations.GitHubClient.for_app", return_value=client):
            assert session_client.post(f"{HEALTH}test/").status_code == 400

    def test_github_errors_become_502(self, session_client, instance_admin):  # noqa: F811
        client = MagicMock()
        client.request.side_effect = GitHubServerError("GitHub 503")
        client.post.side_effect = GitHubServerError("GitHub 503")
        with patch("plane.integrations.api.operations.GitHubClient.for_app", return_value=client):
            assert session_client.get(f"{HEALTH}hook-deliveries/").status_code == 502
            assert session_client.post(f"{HEALTH}hook-deliveries/1/redeliver/").status_code == 502

    def test_rate_limits_per_installation(self, session_client, instance_admin, setup, workspace):  # noqa: F811
        IntegrationInstallation.objects.create(
            workspace=workspace,
            external_installation_id=88,
            account_id=501,
            account_login="zeta",
            suspended_at=timezone.now(),
        )
        broken = IntegrationInstallation.objects.create(
            workspace=workspace, external_installation_id=99, account_id=502, account_login="beta"
        )
        ok_client = MagicMock()
        ok_client.get.return_value = {
            "resources": {
                "core": {"limit": 5000, "remaining": 4990, "used": 10, "reset": 1765400000},
                "graphql": {"limit": 5000, "remaining": 5000, "used": 0, "reset": 1765400000},
            }
        }
        bad_client = MagicMock()
        bad_client.get.side_effect = GitHubServerError("GitHub 500")

        def for_installation(installation_id, **kwargs):
            return bad_client if installation_id == broken.external_installation_id else ok_client

        with patch("plane.integrations.github.client.GitHubClient.for_installation", side_effect=for_installation):
            body = session_client.get(f"{HEALTH}rate-limits/").json()["installations"]
        by_login = {row["account_login"]: row for row in body}
        assert by_login["acme"]["resources"]["core"]["remaining"] == 4990
        assert "search" not in by_login["acme"]["resources"]
        assert by_login["beta"]["error"].startswith("GitHub 500")
        assert by_login["zeta"]["suspended"] is True and by_login["zeta"]["resources"] == {}
        ok_client.get.assert_called_once_with("/rate_limit")


# --- workspace operations ---------------------------------------------------------------


@pytest.mark.django_db
class TestResync:
    def test_resync_refreshes_repos_and_queues_pull_requests(
        self,
        session_client,
        workspace,
        setup,  # noqa: F811
        django_capture_on_commit_callbacks,
    ):
        installation = setup["installation"]
        url = ws_url(workspace, f"installations/{installation.id}/resync/")
        with (
            patch("plane.integrations.api.operations.sync_repositories", return_value=3) as sync,
            patch("plane.integrations.tasks.resync_installation_pull_requests.delay") as delay,
        ):
            with django_capture_on_commit_callbacks(execute=True):
                result = session_client.post(url, {"pull_requests": True}, format="json")
        assert result.status_code == 202
        sync.assert_called_once()
        delay.assert_called_once_with(str(installation.id))
        resync = result.json()["last_resync"]
        assert resync["status"] == "queued" and resync["repositories"] == 3

    def test_repos_only_resync_finishes_immediately(self, session_client, workspace, setup):  # noqa: F811
        url = ws_url(workspace, f"installations/{setup['installation'].id}/resync/")
        with (
            patch("plane.integrations.api.operations.sync_repositories", return_value=1),
            patch("plane.integrations.tasks.resync_installation_pull_requests.delay") as delay,
        ):
            body = session_client.post(url, {"pull_requests": False}, format="json").json()
        assert body["last_resync"]["status"] == "done"
        delay.assert_not_called()

    def test_resync_errors(self, session_client, workspace, setup):  # noqa: F811
        installation = setup["installation"]
        url = ws_url(workspace, f"installations/{installation.id}/resync/")
        with patch("plane.integrations.api.operations.sync_repositories", side_effect=GitHubServerError("down")):
            assert session_client.post(url, {}, format="json").status_code == 502
        installation.suspended_at = timezone.now()
        installation.save()
        assert session_client.post(url, {}, format="json").status_code == 400
        missing = ws_url(workspace, f"installations/{uuid.uuid4()}/resync/")
        assert session_client.post(missing, {}, format="json").status_code == 404

    def test_resync_pull_requests_refreshes_links_checks_and_missed_closes(self, setup):  # noqa: F811
        repository = setup["repository"]
        # A PR we still think is open, but GitHub merged it while a webhook was lost.
        ExternalEntity.objects.create(
            workspace=repository.workspace,
            repository=repository,
            kind=EntityKind.PULL_REQUEST,
            external_id="PR_40",
            number=40,
            state="open",
            data={"head_sha": "old"},
        )
        open_pr = pr_payload(number=12, title="SBX-1 improve login")["pull_request"]
        merged_pr = pr_payload(number=40, state="closed", merged=True, merged_at="2026-12-10T09:00:00Z")["pull_request"]

        client = MagicMock()

        def paginate(path, params=None, item_key=None):
            if path.endswith("/pulls"):
                assert params["state"] == "open"
                return iter([open_pr])
            if path.endswith("/check-runs"):
                return iter([{"name": "ci", "status": "completed", "conclusion": "success"}])
            raise AssertionError(path)

        def get(path, **kwargs):
            if path.endswith("/pulls/40"):
                return merged_pr
            if path.endswith("/status"):
                return {"statuses": []}
            raise AssertionError(path)

        client.paginate.side_effect = paginate
        client.get.side_effect = get

        stats = operations.resync_pull_requests(setup["installation"], client=client)
        assert stats == {"repositories": 1, "pull_requests": 1, "closed": 1, "errors": 0}
        opened = ExternalEntity.objects.get(repository=repository, number=12)
        assert opened.data["checks"]["state"] == "success"
        link = WorkItemExternalLink.objects.get(entity=opened)
        assert link.issue == setup["issues"][0] and link.link_type == LinkType.CLOSES
        assert ExternalEntity.objects.get(repository=repository, number=40).state == "merged"

    def test_resync_skips_removed_and_archived_repos_and_counts_errors(self, setup):  # noqa: F811
        IntegrationRepository.objects.create(
            installation=setup["installation"],
            workspace=setup["repository"].workspace,
            external_repo_id=2,
            full_name="acme/old",
            is_archived=True,
        )
        client = MagicMock()
        client.paginate.side_effect = GitHubServerError("GitHub 502")
        stats = operations.resync_pull_requests(setup["installation"], client=client)
        assert stats == {"repositories": 1, "pull_requests": 0, "closed": 0, "errors": 1}

    def test_stale_pr_that_vanished_is_skipped(self, setup):  # noqa: F811
        repository = setup["repository"]
        ExternalEntity.objects.create(
            workspace=repository.workspace,
            repository=repository,
            kind=EntityKind.PULL_REQUEST,
            external_id="PR_41",
            number=41,
            state="open",
        )
        client = MagicMock()
        client.paginate.return_value = iter([])
        client.get.side_effect = GitHubNotFound("gone")
        assert operations.resync_pull_requests(setup["installation"], client=client)["closed"] == 0

    def test_task_records_outcome(self, setup):  # noqa: F811
        installation = setup["installation"]
        with patch(
            "plane.integrations.operations.resync_pull_requests",
            return_value={"repositories": 1, "pull_requests": 2, "closed": 0, "errors": 0},
        ):
            resync_installation_pull_requests(str(installation.id))
        installation.refresh_from_db()
        assert installation.config["last_resync"]["status"] == "done"
        assert installation.config["last_resync"]["pull_requests"]["pull_requests"] == 2

        with patch("plane.integrations.operations.resync_pull_requests", side_effect=RuntimeError("bad")):
            assert resync_installation_pull_requests(str(installation.id)) == "failed"
        installation.refresh_from_db()
        assert installation.config["last_resync"]["status"] == "failed"
        assert "bad" in installation.config["last_resync"]["error"]
        assert resync_installation_pull_requests(str(uuid.uuid4())) == "missing"


@pytest.fixture
def sync_records(setup, create_user):  # noqa: F811
    repository = setup["repository"]
    issue_entity = ExternalEntity.objects.create(
        workspace=repository.workspace,
        repository=repository,
        kind=EntityKind.ISSUE,
        external_id="I_7",
        number=7,
        url="https://github.com/acme/web/issues/7",
    )
    issue = setup["issues"][1]
    comment = IssueComment.objects.create(
        issue=issue, project=issue.project, workspace=issue.workspace, comment_html="<p>hi</p>", actor=create_user
    )
    return {
        "issue": SyncRecord.objects.create(
            workspace=repository.workspace, entity=issue_entity, issue=issue, last_error="GitHubRequestError: 422"
        ),
        "comment": SyncRecord.objects.create(
            workspace=repository.workspace,
            entity=issue_entity,
            issue=issue,
            comment=comment,
            last_error="GitHubServerError: 502",
        ),
        "healthy": SyncRecord.objects.create(
            workspace=repository.workspace, entity=issue_entity, issue=setup["issues"][2], last_error=""
        ),
    }


@pytest.mark.django_db
class TestSyncErrors:
    def test_lists_only_records_with_errors(self, session_client, workspace, sync_records):
        body = session_client.get(ws_url(workspace, "sync-errors/")).json()
        assert {row["id"] for row in body} == {str(sync_records["issue"].id), str(sync_records["comment"].id)}
        row = next(row for row in body if row["kind"] == "issue")
        assert row["issue"]["key"] == "SBX-2"
        assert row["entity"] == {
            "kind": "issue",
            "repository": "acme/web",
            "number": 7,
            "url": "https://github.com/acme/web/issues/7",
        }

    def test_retry_clears_error_and_queues_the_right_task(
        self, session_client, workspace, sync_records, django_capture_on_commit_callbacks
    ):
        with (
            patch("plane.integrations.tasks.sync_issue_to_github.delay") as issue_delay,
            patch("plane.integrations.tasks.sync_comment_to_github.delay") as comment_delay,
        ):
            with django_capture_on_commit_callbacks(execute=True):
                first = session_client.post(ws_url(workspace, f"sync-errors/{sync_records['issue'].id}/"))
                second = session_client.post(ws_url(workspace, f"sync-errors/{sync_records['comment'].id}/"))
        assert first.json() == {"retried": "issue"} and second.json() == {"retried": "comment"}
        issue_delay.assert_called_once_with(str(sync_records["issue"].issue_id))
        comment_delay.assert_called_once_with(str(sync_records["comment"].comment_id))
        assert not SyncRecord.objects.exclude(last_error="").exists()
        # Already cleared: nothing left to retry.
        assert session_client.post(ws_url(workspace, f"sync-errors/{sync_records['issue'].id}/")).status_code == 404

    def test_retry_all_and_dismiss(self, session_client, workspace, sync_records, django_capture_on_commit_callbacks):
        dismissed = session_client.delete(ws_url(workspace, f"sync-errors/{sync_records['comment'].id}/"))
        assert dismissed.status_code == 204
        with patch("plane.integrations.tasks.sync_issue_to_github.delay") as issue_delay:
            with django_capture_on_commit_callbacks(execute=True):
                result = session_client.post(ws_url(workspace, "sync-errors/retry/"))
        assert result.json() == {"retried": 1}
        issue_delay.assert_called_once()
        assert session_client.get(ws_url(workspace, "sync-errors/")).json() == []


@pytest.mark.django_db
class TestReset:
    def test_reset_removes_links_entities_and_records_but_keeps_the_install(
        self,
        session_client,
        workspace,
        setup,  # noqa: F811
        sync_records,
    ):
        repository = setup["repository"]
        pr = ExternalEntity.objects.create(
            workspace=workspace, repository=repository, kind=EntityKind.PULL_REQUEST, external_id="PR_1", number=1
        )
        WorkItemExternalLink.objects.create(issue=setup["issues"][0], entity=pr)
        url = ws_url(workspace, "reset/")

        assert session_client.post(url, {}, format="json").status_code == 400
        assert session_client.post(url, {"confirm": "wrong"}, format="json").status_code == 400
        assert ExternalEntity.objects.filter(workspace=workspace).count() == 2

        body = session_client.post(url, {"confirm": workspace.slug}, format="json").json()
        assert body["links"] == 1 and body["sync_records"] == 3 and body["entities"] == 2
        assert not ExternalEntity.objects.filter(workspace=workspace).exists()
        assert not WorkItemExternalLink.objects.filter(workspace=workspace).exists()
        assert not SyncRecord.objects.filter(workspace=workspace).exists()
        assert IntegrationInstallation.objects.filter(pk=setup["installation"].pk).exists()
        assert IntegrationRepository.objects.filter(pk=repository.pk).exists()
