# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Webhook ingress, delivery processing, the bot user and activity entries (database tests)."""

import json
import uuid
from datetime import timedelta
from unittest.mock import patch

import pytest
from django.test import Client
from django.utils import timezone

from plane.db.models import Issue, IssueActivity, Project, ProjectMember, State, WorkspaceMember
from plane.integrations.activity import record_integration_activity
from plane.integrations.bot import ensure_bot_project_member, get_or_create_github_bot
from plane.integrations.constants import DeliveryStatus, Provider
from plane.integrations.events import registry
from plane.integrations.github.errors import GitHubRequestError, GitHubServerError
from plane.integrations.github.signature import sign
from plane.integrations.models import IntegrationInstallation, WebhookDelivery
from plane.integrations.tasks import MAX_ATTEMPTS, process_webhook_delivery, replay_delivery

from .conftest import WEBHOOK_SECRET

URL = "/api/integrations/github/webhook/"


@pytest.fixture
def enabled(github_credentials):
    with (
        patch("plane.integrations.webhooks.views.is_github_integration_enabled", return_value=True),
        patch("plane.integrations.webhooks.views.get_github_app_credentials", return_value=github_credentials),
    ):
        yield


@pytest.fixture
def isolated_registry():
    snapshot = registry._clear_registry_for_tests()
    yield registry
    registry._restore_registry_for_tests(snapshot)


def post_webhook(payload, event="ping", delivery_id=None, secret=WEBHOOK_SECRET, extra_headers=None):
    body = json.dumps(payload).encode()
    headers = {
        "HTTP_X_GITHUB_EVENT": event,
        "HTTP_X_GITHUB_DELIVERY": delivery_id or str(uuid.uuid4()),
        "HTTP_X_HUB_SIGNATURE_256": sign(secret, body),
        **(extra_headers or {}),
    }
    return Client().post(URL, data=body, content_type="application/json", **headers)


def make_delivery(event="pull_request", action="opened", installation_id=None, **kwargs):
    return WebhookDelivery.objects.create(
        delivery_id=str(uuid.uuid4()),
        event=event,
        action=action,
        external_installation_id=installation_id,
        payload={"action": action},
        **kwargs,
    )


@pytest.mark.django_db
class TestWebhookIngress:
    def test_disabled_flag_returns_404_and_stores_nothing(self):
        with patch("plane.integrations.webhooks.views.is_github_integration_enabled", return_value=False):
            response = post_webhook({"zen": "x"})
        assert response.status_code == 404
        assert WebhookDelivery.objects.count() == 0

    def test_unconfigured_app_returns_503(self, github_credentials):
        from plane.integrations.conf import GitHubAppCredentials

        empty = GitHubAppCredentials("", "", "", "", "", "")
        with (
            patch("plane.integrations.webhooks.views.is_github_integration_enabled", return_value=True),
            patch("plane.integrations.webhooks.views.get_github_app_credentials", return_value=empty),
        ):
            assert post_webhook({"zen": "x"}).status_code == 503

    def test_bad_signature_is_rejected(self, enabled):
        response = post_webhook({"zen": "x"}, secret="wrong-secret")
        assert response.status_code == 401
        assert WebhookDelivery.objects.count() == 0

    def test_missing_headers_are_rejected(self, enabled):
        body = b"{}"
        response = Client().post(
            URL, data=body, content_type="application/json", HTTP_X_HUB_SIGNATURE_256=sign(WEBHOOK_SECRET, body)
        )
        assert response.status_code == 400

    def test_get_is_not_allowed(self, enabled):
        assert Client().get(URL).status_code == 405

    def test_valid_delivery_is_stored_and_enqueued_after_commit(self, enabled, django_capture_on_commit_callbacks):
        payload = {"action": "opened", "installation": {"id": 99}, "number": 1}
        with patch("plane.integrations.tasks.process_webhook_delivery.delay") as delay:
            with django_capture_on_commit_callbacks(execute=True):
                response = post_webhook(payload, event="pull_request", delivery_id="d-1")

        assert response.status_code == 202
        delivery = WebhookDelivery.objects.get(delivery_id="d-1")
        assert (delivery.event, delivery.action, delivery.external_installation_id) == ("pull_request", "opened", 99)
        assert delivery.provider == Provider.GITHUB and delivery.host == "github.com"
        assert delivery.status == DeliveryStatus.RECEIVED
        delay.assert_called_once_with(str(delivery.id))

    def test_redelivery_is_deduplicated(self, enabled, django_capture_on_commit_callbacks):
        with patch("plane.integrations.tasks.process_webhook_delivery.delay") as delay:
            with django_capture_on_commit_callbacks(execute=True):
                first = post_webhook({"zen": "a"}, delivery_id="same")
                second = post_webhook({"zen": "a"}, delivery_id="same")
        assert (first.status_code, second.status_code) == (202, 200)
        assert WebhookDelivery.objects.filter(delivery_id="same").count() == 1
        assert delay.call_count == 1

    def test_enterprise_host_header_marks_enterprise_provider(self, enabled):
        with patch("plane.integrations.tasks.process_webhook_delivery.delay"):
            post_webhook(
                {"zen": "x"}, delivery_id="ghes-1", extra_headers={"HTTP_X_GITHUB_ENTERPRISE_HOST": "Git.Corp.Internal"}
            )
        delivery = WebhookDelivery.objects.get(delivery_id="ghes-1")
        assert delivery.host == "git.corp.internal"
        assert delivery.provider == Provider.GITHUB_ENTERPRISE

    def test_form_encoded_payload_is_accepted(self, enabled):
        from urllib.parse import urlencode

        body = urlencode({"payload": json.dumps({"zen": "form"})}).encode()
        with patch("plane.integrations.tasks.process_webhook_delivery.delay"):
            response = Client().post(
                URL,
                data=body,
                content_type="application/x-www-form-urlencoded",
                HTTP_X_GITHUB_EVENT="ping",
                HTTP_X_GITHUB_DELIVERY="form-1",
                HTTP_X_HUB_SIGNATURE_256=sign(WEBHOOK_SECRET, body),
            )
        assert response.status_code == 202
        assert WebhookDelivery.objects.get(delivery_id="form-1").payload == {"zen": "form"}


@pytest.mark.django_db
class TestDeliveryProcessing:
    def test_handled_delivery_is_processed_with_installation_context(self, isolated_registry, workspace):
        installation = IntegrationInstallation.objects.create(
            workspace=workspace, external_installation_id=55, account_id=1, account_login="acme"
        )
        seen = []
        registry.on("github", "pull_request", "opened")(lambda ctx: seen.append(ctx.installation))

        delivery = make_delivery(installation_id=55)
        assert process_webhook_delivery(str(delivery.id)) == "processed"

        delivery.refresh_from_db()
        assert delivery.status == DeliveryStatus.PROCESSED
        assert delivery.attempts == 1 and delivery.processed_at is not None
        assert seen == [installation]

    def test_unhandled_delivery_is_ignored(self, isolated_registry):
        delivery = make_delivery(event="star", action="created")
        assert process_webhook_delivery(str(delivery.id)) == "ignored"
        delivery.refresh_from_db()
        assert delivery.status == DeliveryStatus.IGNORED

    def test_retryable_error_marks_failed_and_reraises(self, isolated_registry):
        def boom(ctx):
            raise GitHubServerError("GitHub 502", retry_after=30)

        registry.on("github", "pull_request")(boom)
        delivery = make_delivery()
        # Called directly (not through a worker), Celery's retry() re-raises the original error.
        with pytest.raises(GitHubServerError):
            process_webhook_delivery(str(delivery.id))

        delivery.refresh_from_db()
        assert delivery.status == DeliveryStatus.FAILED
        assert "GitHub 502" in delivery.last_error

        # The retry run claims a FAILED delivery again.
        registry._clear_registry_for_tests()
        registry.on("github", "pull_request")(lambda ctx: None)
        assert process_webhook_delivery(str(delivery.id)) == "processed"
        delivery.refresh_from_db()
        assert delivery.attempts == 2

    def test_non_retryable_error_is_dead_immediately(self, isolated_registry):
        def bad(ctx):
            raise GitHubRequestError("422 validation failed")

        registry.on("github", "pull_request")(bad)
        delivery = make_delivery()
        assert process_webhook_delivery(str(delivery.id)) == "dead"
        delivery.refresh_from_db()
        assert delivery.status == DeliveryStatus.DEAD

    def test_last_attempt_is_dead(self, isolated_registry):
        def boom(ctx):
            raise GitHubServerError("still down")

        registry.on("github", "pull_request")(boom)
        delivery = make_delivery(status=DeliveryStatus.FAILED, attempts=MAX_ATTEMPTS - 1)
        assert process_webhook_delivery(str(delivery.id)) == "dead"

    def test_finished_or_in_flight_deliveries_are_skipped(self, isolated_registry):
        registry.on("github", "pull_request")(lambda ctx: pytest.fail("must not run"))
        done = make_delivery(status=DeliveryStatus.PROCESSED)
        running = make_delivery(status=DeliveryStatus.PROCESSING)
        assert process_webhook_delivery(str(done.id)) == "skipped"
        assert process_webhook_delivery(str(running.id)) == "skipped"

    def test_stale_processing_delivery_is_reclaimed(self, isolated_registry):
        registry.on("github", "pull_request")(lambda ctx: None)
        delivery = make_delivery(status=DeliveryStatus.PROCESSING)
        WebhookDelivery.objects.filter(pk=delivery.pk).update(updated_at=timezone.now() - timedelta(hours=1))
        assert process_webhook_delivery(str(delivery.id)) == "processed"

    def test_replay_resets_and_enqueues(self, isolated_registry, django_capture_on_commit_callbacks):
        delivery = make_delivery(status=DeliveryStatus.DEAD, attempts=8, last_error="x")
        with patch("plane.integrations.tasks.process_webhook_delivery.delay") as delay:
            with django_capture_on_commit_callbacks(execute=True):
                replay_delivery(delivery)
        delivery.refresh_from_db()
        assert (delivery.status, delivery.attempts, delivery.last_error) == (DeliveryStatus.RECEIVED, 0, "")
        delay.assert_called_once_with(str(delivery.id))

    def test_builtin_ping_handler_is_registered(self):
        delivery = make_delivery(event="ping", action="")
        assert process_webhook_delivery(str(delivery.id)) == "processed"


@pytest.mark.django_db
class TestBotAndActivity:
    @pytest.fixture
    def project(self, workspace, create_user):
        project = Project.objects.create(name="Sandbox", identifier="SBX", workspace=workspace, created_by=create_user)
        ProjectMember.objects.create(project=project, member=create_user, role=20)
        return project

    def test_bot_is_created_once_and_joins_workspace(self, workspace):
        bot = get_or_create_github_bot(workspace)
        again = get_or_create_github_bot(workspace)
        assert bot.pk == again.pk
        assert bot.is_bot and bot.bot_type == "GITHUB_INTEGRATION"
        assert WorkspaceMember.objects.filter(workspace=workspace, member=bot).count() == 1

    def test_bot_project_membership_is_idempotent(self, workspace, project):
        bot = get_or_create_github_bot(workspace)
        ensure_bot_project_member(project, bot)
        ensure_bot_project_member(project, bot)
        assert ProjectMember.objects.filter(project=project, member=bot, is_active=True).count() == 1

    def test_activity_entry_is_attributed_to_bot(self, workspace, project):
        state = State.objects.create(name="Todo", project=project, group="unstarted")
        issue = Issue.objects.create(name="Fix login", project=project, state=state)
        bot = get_or_create_github_bot(workspace)

        record_integration_activity(
            issue,
            verb="linked",
            comment="linked pull request #12",
            actor=bot,
            new_value="https://github.com/o/r/pull/12",
        )
        activity = IssueActivity.objects.filter(issue=issue, field="github").get()
        assert activity.actor == bot
        assert activity.workspace_id == workspace.id
        assert activity.new_value.endswith("/pull/12")
