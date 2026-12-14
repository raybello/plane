# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""C1-C3: agent subscriptions, payloads, loop guards, delivery and their endpoints."""

import hashlib
import hmac
import json
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from django.utils import timezone

from plane.db.models import IssueComment, IssueLabel, Label, ProjectMember, User, WorkspaceMember
from plane.integrations.agents import events, guards
from plane.integrations.agents.dispatch import (
    MAX_ATTEMPTS,
    SIGNATURE_HEADER,
    handle_event,
    process_dispatch,
    redispatch,
    RedispatchError,
)
from plane.integrations.agents.events import AgentEvent
from plane.integrations.agents.payloads import (
    LOG_TAIL_LINES,
    compact_payload,
    trim_changes,
    workflow_inputs,
)
from plane.integrations.agents.subscriptions import SubscriptionError, save_subscription, update_settings
from plane.integrations.agents.tokens import create_agent_token
from plane.integrations.bot import get_or_create_github_bot
from plane.integrations.constants import AgentDispatchStatus, EntityKind, LinkSource, LinkType, Provider
from plane.integrations.crypto import decrypt_secret
from plane.integrations.models import (
    ExternalEntity,
    IntegrationAgentDispatch,
    IntegrationAgentLoopCounter,
    IntegrationAgentSubscription,
    IntegrationInstallation,
    IntegrationRepository,
    WorkItemExternalLink,
)

HOOK_URL = "https://hooks.example.test/plane"
SECRET = "s3cret-signing-key-0123456789"


@pytest.fixture(autouse=True)
def quiet(settings):
    settings.WEB_URL = "https://plane.example.test"
    settings.WEBHOOK_ALLOWED_HOSTS = ["hooks.example.test"]
    with (
        patch("plane.bgtasks.issue_activities_task.issue_activity.delay"),
        patch("plane.integrations.signals.schedule_comment_outbound"),
        patch("plane.integrations.signals.schedule_outbound"),
    ):
        yield


@pytest.fixture
def sent():
    with patch("plane.integrations.agents.dispatch.deliver_agent_dispatch.delay") as delay:
        yield delay


@pytest.fixture
def env(agent_env):
    workspace = agent_env["workspace"]
    installation = IntegrationInstallation.objects.create(
        workspace=workspace,
        external_installation_id=88,
        account_id=88,
        account_login="acme",
        bot_user=get_or_create_github_bot(workspace),
    )
    repository = IntegrationRepository.objects.create(
        installation=installation,
        workspace=workspace,
        external_repo_id=5,
        full_name="acme/web",
        default_branch="main",
    )
    pr = ExternalEntity.objects.create(
        workspace=workspace,
        provider=Provider.GITHUB,
        repository=repository,
        kind=EntityKind.PULL_REQUEST,
        external_id="PR_42",
        number=42,
        title="Build the thing",
        url="https://github.com/acme/web/pull/42",
        state="open",
        author_login="octo",
        data={"head_ref": "octo/core-1-build", "head_sha": "sha1", "base_ref": "main"},
    )
    link = WorkItemExternalLink.objects.create(
        issue=agent_env["issue"], entity=pr, link_type=LinkType.CLOSES, source=LinkSource.BRANCH
    )
    update_settings(agent_env["project"], {"enabled": True, "max_dispatches": 2, "cooldown_seconds": 0})
    return {**agent_env, "installation": installation, "repository": repository, "pr": pr, "link": link}


def webhook_sub(env, **data):
    payload = {
        "name": "Claude on CI",
        "events": [events.CHECKS_FAILED],
        "target_type": "webhook",
        "target": {"url": HOOK_URL},
        "secret": SECRET,
        **data,
    }
    sub, _ = save_subscription(env["project"], payload)
    return sub


def checks_event(env, **data):
    return AgentEvent(
        name=events.CHECKS_FAILED,
        workspace_id=env["workspace"].id,
        issue=env["issue"],
        link=env["link"],
        data={"sha": "sha1", "failed": [{"name": "test", "url": "https://ci.example.test/1"}], **data},
    )


def item_event(env, name=events.WORK_ITEM_COMMENTED, **data):
    return AgentEvent(name=name, workspace_id=env["workspace"].id, issue=env["issue"], data=data)


def statuses():
    return list(IntegrationAgentDispatch.objects.order_by("created_at").values_list("status", flat=True))


# --- matching and the project switch ----------------------------------------------------------


@pytest.mark.django_db
class TestMatching:
    def test_off_by_default(self, env, sent):
        update_settings(env["project"], {"enabled": False})
        webhook_sub(env)
        assert handle_event(checks_event(env)) == []
        assert not IntegrationAgentDispatch.objects.exists()

    def test_matching_subscription_is_queued(self, env, sent, django_capture_on_commit_callbacks):
        sub = webhook_sub(env)
        with django_capture_on_commit_callbacks(execute=True):
            rows = handle_event(checks_event(env))
        assert [row.status for row in rows] == [AgentDispatchStatus.QUEUED]
        assert rows[0].subscription == sub and rows[0].entity == env["pr"] and rows[0].attempt_number == 1
        sent.assert_called_once_with(str(rows[0].id))

    def test_event_and_enabled_filters(self, env, sent):
        webhook_sub(env, events=[events.REVIEW_COMMENT])
        webhook_sub(env, name="Off", enabled=False)
        assert handle_event(checks_event(env)) == []

    def test_repository_and_branch_filters(self, env, sent):
        webhook_sub(env, name="other repo", filters={"repositories": ["acme/api"]})
        webhook_sub(env, name="release", filters={"base_branches": ["release"]})
        match = webhook_sub(env, name="web main", filters={"repositories": ["ACME/web"], "base_branches": ["main"]})
        rows = handle_event(checks_event(env))
        assert [row.subscription for row in rows] == [match]

    def test_agent_filter(self, env, sent):
        sub = webhook_sub(env, filters={"agent_only": True})
        assert handle_event(checks_event(env)) == []
        # The PR author is the agent's GitHub login.
        ExternalEntity.objects.filter(pk=env["pr"].pk).update(author_login="claude[bot]")
        env["link"].entity.refresh_from_db()
        rows = handle_event(checks_event(env))
        assert [row.subscription for row in rows] == [sub]
        assert rows[0].agent == env["agent"]

        other = save_subscription(
            env["project"],
            {
                "name": "another agent",
                "events": [events.WORK_ITEM_COMMENTED],
                "target_type": "webhook",
                "target": {"url": HOOK_URL},
                "filters": {"agent_ids": [str(env["agent"].id)]},
            },
        )[0]
        assert other.filters["agent_only"] is True
        # An item assigned to the agent counts too (item events without a PR).
        assert handle_event(item_event(env)) != []

    def test_label_filter(self, env, sent):
        webhook_sub(env, filters={"labels": ["Backend"]})
        assert handle_event(checks_event(env)) == []
        label = Label.objects.create(name="backend", project=env["project"], workspace=env["workspace"])
        IssueLabel.objects.create(issue=env["issue"], label=label, project=env["project"])
        assert len(handle_event(checks_event(env))) == 1


# --- loop guards (C3) -------------------------------------------------------------------------


@pytest.mark.django_db
class TestGuards:
    def test_cap_labels_and_comments_once(self, env, sent):
        webhook_sub(env)
        for _ in range(4):
            handle_event(checks_event(env))
        assert statuses() == ["queued", "queued", "skipped", "skipped"]
        skipped = IntegrationAgentDispatch.objects.filter(status="skipped").first()
        assert "Loop guard" in skipped.reason and "needs-human" in skipped.reason
        assert guards.has_label(env["issue"], "needs-human")
        comments = IssueComment.objects.filter(issue=env["issue"], external_source=guards.COMMENT_SOURCE)
        assert comments.count() == 1
        assert "acme/web#42" in comments.first().comment_html
        assert comments.first().actor.is_bot

    def test_removing_the_label_resets(self, env, sent):
        webhook_sub(env)
        for _ in range(3):
            handle_event(checks_event(env))
        assert guards.remove_label(env["issue"], "needs-human") == 1
        rows = handle_event(checks_event(env))
        assert rows[0].status == "queued" and rows[0].attempt_number == 1

    def test_custom_label_is_created(self, env, sent):
        update_settings(env["project"], {"max_dispatches": 1, "needs_human_label": "Agent stuck"})
        webhook_sub(env)
        handle_event(checks_event(env))
        handle_event(checks_event(env))
        assert Label.objects.filter(project=env["project"], name="Agent stuck").exists()
        assert guards.has_label(env["issue"], "agent stuck")

    def test_cooldown(self, env, sent):
        update_settings(env["project"], {"cooldown_seconds": 600})
        webhook_sub(env)
        handle_event(checks_event(env))
        rows = handle_event(checks_event(env))
        assert rows[0].status == "skipped" and rows[0].reason.startswith("Cooldown")
        IntegrationAgentLoopCounter.objects.update(last_dispatched_at=timezone.now() - timedelta(seconds=601))
        assert handle_event(checks_event(env))[0].status == "queued"

    def test_counters_are_per_pr_and_item(self, env, sent):
        webhook_sub(env, events=[events.CHECKS_FAILED, events.WORK_ITEM_COMMENTED])
        handle_event(checks_event(env))
        handle_event(checks_event(env))
        handle_event(item_event(env))
        keys = dict(IntegrationAgentLoopCounter.objects.values_list("scope_key", "attempts"))
        assert keys == {f"pr:{env['pr'].id}": 2, "item": 1}

    def test_assignment_resets(self, env, sent):
        webhook_sub(env, events=[events.CHECKS_FAILED, events.WORK_ITEM_ASSIGNED_TO_AGENT])
        for _ in range(3):
            handle_event(checks_event(env))
        handle_event(item_event(env, events.WORK_ITEM_ASSIGNED_TO_AGENT, reason="assignee"))
        assert handle_event(checks_event(env))[0].status == "queued"

    def test_settings_validation(self, env):
        for data in ({"max_dispatches": 0}, {"cooldown_seconds": -1}, {"needs_human_label": " "}):
            with pytest.raises(SubscriptionError):
                update_settings(env["project"], data)


@pytest.mark.django_db
class TestRedispatch:
    def test_resets_guards_and_sends_last_event(self, env, sent, django_capture_on_commit_callbacks):
        webhook_sub(env)
        for _ in range(3):
            handle_event(checks_event(env))
        with django_capture_on_commit_callbacks(execute=True):
            rows = redispatch(env["issue"], env["user"])
        assert len(rows) == 1
        row = rows[0]
        assert row.manual and row.status == "queued" and row.event == events.CHECKS_FAILED
        assert row.triggered_by == env["user"] and row.event_data["sha"] == "sha1"
        assert not guards.has_label(env["issue"], "needs-human")
        assert IntegrationAgentLoopCounter.objects.get().attempts == 0
        assert handle_event(checks_event(env))[0].status == "queued"

    def test_errors(self, env, sent):
        with pytest.raises(RedispatchError, match="No enabled agent subscription"):
            redispatch(env["issue"], env["user"])
        update_settings(env["project"], {"enabled": False})
        with pytest.raises(RedispatchError) as exc:
            redispatch(env["issue"], env["user"])
        assert exc.value.status == 409


# --- payloads (C2) ----------------------------------------------------------------------------


def _fake_github(log_lines=200):
    client = MagicMock()

    def paginate(path, params=None, item_key=None):
        if path.endswith("/check-runs"):
            return iter(
                [
                    {
                        "id": 901,
                        "name": "test",
                        "status": "completed",
                        "conclusion": "failure",
                        "html_url": "https://github.com/acme/web/runs/901",
                        "app": {"slug": "github-actions"},
                        "output": {"title": "2 tests failed", "summary": "see log"},
                    },
                    {"id": 902, "name": "lint", "status": "completed", "conclusion": "success", "app": {}},
                ]
            )
        if "/reviews/" in path:
            return iter(
                [
                    {
                        "path": "src/app.py",
                        "line": 12,
                        "body": "Use a constant",
                        "user": {"login": "rev"},
                        "html_url": "u",
                    }
                ]
            )
        return iter([])

    client.paginate.side_effect = paginate
    log = MagicMock()
    log.text = "\n".join(f"line {i}" for i in range(log_lines))
    client.request.return_value = log
    return client


@pytest.mark.django_db
class TestPayload:
    def _dispatch(self, env, sent, event=None):
        webhook_sub(env, events=list(events.EVENTS))
        return handle_event(event or checks_event(env))[0]

    def test_checks_failed_payload(self, env, sent):
        dispatch = self._dispatch(env, sent)
        client = _fake_github()
        from plane.integrations.agents.payloads import build_payload

        dispatch.refresh_from_db()
        payload = build_payload(dispatch, client=client)
        assert payload["event"] == "checks.failed" and payload["delivery_id"] == str(dispatch.id)
        assert payload["work_item"]["identifier"] == f"CORE-{env['issue'].sequence_id}"
        assert payload["work_item"]["url"].startswith("https://plane.example.test/")
        assert payload["pull_request"] == {
            "repository": "acme/web",
            "number": 42,
            "url": "https://github.com/acme/web/pull/42",
            "title": "Build the thing",
            "state": "open",
            "head": "octo/core-1-build",
            "head_sha": "sha1",
            "base": "main",
            "author_login": "octo",
        }
        failed = payload["changes"]["failed_checks"]
        assert [check["name"] for check in failed] == ["test"]
        assert failed[0]["log_tail"].splitlines()[-1] == "line 199"
        assert len(failed[0]["log_tail"].splitlines()) == LOG_TAIL_LINES
        client.request.assert_called_once_with("GET", "/repos/acme/web/actions/jobs/901/logs")
        assert payload["context"]["schema"] == "plane.work_context/v1"
        assert "description" not in payload["context"] and "development" in payload["context"]
        assert payload["context_url"].endswith(f"/work-items/CORE-{env['issue'].sequence_id}/context/")
        assert "changes.failed_checks[].log_tail" in payload["untrusted_fields"]["fields"]
        assert "untrusted" in payload["untrusted_fields"]["notice"]
        assert payload["attempt"] == {"number": 1, "max": 2, "manual": False}

    def test_review_payload_has_comments(self, env, sent):
        event = AgentEvent(
            name=events.REVIEW_CHANGES_REQUESTED,
            workspace_id=env["workspace"].id,
            issue=env["issue"],
            link=env["link"],
            data={"review_id": 5, "state": "CHANGES_REQUESTED", "author": "rev", "body": "Please fix"},
        )
        dispatch = self._dispatch(env, sent, event)
        from plane.integrations.agents.payloads import build_payload

        payload = build_payload(dispatch, client=_fake_github())
        assert payload["changes"]["review"]["data"] == "Please fix"
        assert payload["changes"]["comments"] == [
            {
                "path": "src/app.py",
                "line": 12,
                "side": None,
                "author": "rev",
                "url": "u",
                "in_reply_to": None,
                "data": "Use a constant",
            }
        ]

    def test_trimming_for_github(self):
        payload = {
            "event": "checks.failed",
            "delivery_id": "d",
            "work_item": {"identifier": "CORE-1"},
            "pull_request": None,
            "agent": None,
            "attempt": {},
            "changes": {
                "failed_checks": [{"name": f"c{i}", "log_tail": "x" * 4000, "summary": "y" * 1500} for i in range(20)]
            },
            "context": {"huge": "z" * 50_000},
            "context_url": "https://plane.example.test/ctx",
            "untrusted_fields": {"notice": "n", "fields": []},
            "schema": "plane.agent_event/v1",
            "subscription": {},
            "workspace": {},
            "occurred_at": "now",
        }
        compact = compact_payload(payload, 8000)
        assert len(compact) <= 10 and "context" not in compact
        assert len(json.dumps(compact, separators=(",", ":"))) <= 8000
        assert compact["changes"]["truncated"] is True
        inputs = workflow_inputs(payload, 8000)
        assert set(inputs) == {"plane_event", "plane_work_item", "plane_payload"}
        assert inputs["plane_work_item"] == "CORE-1" and json.loads(inputs["plane_payload"])["event"] == "checks.failed"

        tiny = {"changes": {"comment": {"data": "a" * 5000}}}
        trim_changes(tiny, 1000)
        assert len(json.dumps(tiny)) <= 1100


# --- delivery ---------------------------------------------------------------------------------


def _response(code):
    response = MagicMock()
    response.status_code = code
    response.headers = {}
    return response


@pytest.mark.django_db
class TestDelivery:
    def test_webhook_signature(self, env, sent):
        sub = webhook_sub(env)
        assert sub.secret and SECRET not in sub.secret and decrypt_secret(sub.secret) == SECRET
        dispatch = handle_event(checks_event(env))[0]
        with patch("plane.utils.url_security.pinned_fetch", return_value=_response(204)) as fetch:
            outcome, _ = process_dispatch(dispatch.id, client=_fake_github())
        assert outcome == "delivered"
        args, kwargs = fetch.call_args
        assert args == ("POST", HOOK_URL)
        body = kwargs["data"]
        expected = "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
        assert kwargs["headers"][SIGNATURE_HEADER] == expected
        assert kwargs["headers"]["X-Plane-Agent-Event"] == "checks.failed"
        assert json.loads(body)["delivery_id"] == str(dispatch.id)
        dispatch.refresh_from_db()
        assert dispatch.status == "delivered" and dispatch.response_status == 204 and dispatch.payload

    def test_retry_then_dead_letter(self, env, sent):
        webhook_sub(env)
        dispatch = handle_event(checks_event(env))[0]
        with patch("plane.utils.url_security.pinned_fetch", return_value=_response(503)):
            outcome, countdown = process_dispatch(dispatch.id, client=_fake_github())
            assert outcome == "failed" and countdown > 0
            IntegrationAgentDispatch.objects.filter(pk=dispatch.pk).update(attempts=MAX_ATTEMPTS - 1)
            outcome, countdown = process_dispatch(dispatch.id, client=_fake_github())
        assert outcome == "dead" and countdown is None
        dispatch.refresh_from_db()
        assert dispatch.status == "dead" and "503" in dispatch.last_error

    def test_client_error_is_not_retried(self, env, sent):
        webhook_sub(env)
        dispatch = handle_event(checks_event(env))[0]
        with patch("plane.utils.url_security.pinned_fetch", return_value=_response(400)):
            assert process_dispatch(dispatch.id, client=_fake_github())[0] == "dead"

    def test_repository_dispatch(self, env, sent):
        save_subscription(
            env["project"],
            {
                "name": "Action",
                "events": [events.CHECKS_FAILED],
                "target_type": "repository_dispatch",
                "target": {"event_type": "plane-ci"},
            },
        )
        dispatch = handle_event(checks_event(env))[0]
        client = _fake_github()
        assert process_dispatch(dispatch.id, client=client)[0] == "delivered"
        method, path = client.request.call_args_list[-1].args
        body = client.request.call_args_list[-1].kwargs["json"]
        assert (method, path) == ("POST", "/repos/acme/web/dispatches")
        assert body["event_type"] == "plane-ci"
        assert len(body["client_payload"]) <= 10 and "context" not in body["client_payload"]
        assert body["client_payload"]["context_url"].startswith("https://plane.example.test/api/v1/")

    def test_workflow_dispatch_defaults_to_head_branch(self, env, sent):
        save_subscription(
            env["project"],
            {
                "name": "Workflow",
                "events": [events.CHECKS_FAILED],
                "target_type": "workflow_dispatch",
                "target": {"workflow": ".github/workflows/agent.yml"},
            },
        )
        dispatch = handle_event(checks_event(env))[0]
        client = _fake_github()
        assert process_dispatch(dispatch.id, client=client)[0] == "delivered"
        method, path = client.request.call_args_list[-1].args
        body = client.request.call_args_list[-1].kwargs["json"]
        assert path == "/repos/acme/web/actions/workflows/agent.yml/dispatches"
        assert body["ref"] == "octo/core-1-build"
        assert body["inputs"]["plane_event"] == "checks.failed"

    def test_github_refusal_carries_a_hint(self, env, sent):
        from plane.integrations.github.errors import GitHubRequestError

        save_subscription(
            env["project"],
            {
                "name": "Workflow",
                "events": [events.CHECKS_FAILED],
                "target_type": "workflow_dispatch",
                "target": {"workflow": "agent.yml", "ref": "main"},
            },
        )
        dispatch = handle_event(checks_event(env))[0]
        client = _fake_github()
        log = client.request.return_value

        def request(method, path, **kwargs):
            if method == "POST":
                raise GitHubRequestError("Unexpected inputs provided", status=422)
            return log

        client.request.side_effect = request
        assert process_dispatch(dispatch.id, client=client)[0] == "dead"
        dispatch.refresh_from_db()
        assert "plane_payload" in dispatch.last_error


# --- feedback events from GitHub --------------------------------------------------------------


@pytest.fixture
def emitted():
    snapshot = events._clear_subscribers_for_tests()
    received = []
    events.subscribe(events.ALL, received.append)
    yield received
    events._restore_subscribers_for_tests(snapshot)


@pytest.mark.django_db
class TestFeedbackEvents:
    def test_checks_failed_on_transition_only(self, env, emitted, django_capture_on_commit_callbacks):
        from plane.integrations.agents.feedback import check_transition

        pr = env["pr"]

        def store(state):
            data = {**pr.data, "checks": {"state": state, "sha": "sha1", "items": [{"name": "t", "state": state}]}}
            ExternalEntity.objects.filter(pk=pr.pk).update(data={**data, **_markers(pr)})
            pr.refresh_from_db()
            with django_capture_on_commit_callbacks(execute=True):
                return check_transition(pr)

        assert store("failure") == 1
        assert store("failure") == 0  # still failing: no new event
        assert store("pending") == 0  # a re-run
        assert store("failure") == 1
        assert [event.name for event in emitted] == ["checks.failed", "checks.failed"]
        assert emitted[0].issue == env["issue"] and emitted[0].data["failed"] == [{"name": "t", "url": None}]

    def test_review_events(self, env, emitted, django_capture_on_commit_callbacks):
        from plane.integrations.events.registry import EventContext
        from plane.integrations.agents.feedback import agent_review_submitted

        def review(state, login="rev", review_id=1):
            ctx = EventContext(
                delivery=None,
                provider=Provider.GITHUB,
                host="github.com",
                event="pull_request_review",
                action="submitted",
                payload={
                    "action": "submitted",
                    "review": {"id": review_id, "state": state, "user": {"login": login}, "body": "b"},
                    "pull_request": {"number": 42, "user": {"login": "octo"}},
                    "repository": {"id": 5, "full_name": "acme/web"},
                },
                installation=env["installation"],
            )
            with django_capture_on_commit_callbacks(execute=True):
                return agent_review_submitted(ctx)

        assert review("changes_requested") == {"agent_events": 1}
        assert review("changes_requested") == "duplicate"
        assert review("commented", review_id=2) == {"agent_events": 1}
        assert review("approved", review_id=3) == "ignored"
        assert review("commented", login="octo", review_id=4) == "own-review"
        assert review("commented", login="claude[bot]", review_id=5) == "own-review"
        assert [event.name for event in emitted] == ["review.changes_requested", "review.comment"]
        assert emitted[0].data["review_id"] == 1 and emitted[0].link == env["link"]

    def test_merge_conflict_once_per_head(self, env, emitted, django_capture_on_commit_callbacks):
        pr = env["pr"]
        with django_capture_on_commit_callbacks(execute=True):
            pr.data = {**pr.data, "mergeable": False, "mergeable_state": "dirty"}
            pr.save()
            pr.save()
        assert [event.name for event in emitted] == ["pr.merge_conflict"]
        with django_capture_on_commit_callbacks(execute=True):
            pr.data = {**pr.data, "mergeable": True}
            pr.save()
            pr.data = {**pr.data, "mergeable": False}
            pr.save()
        assert len(emitted) == 2

    def test_work_item_commented(self, env, emitted, django_capture_on_commit_callbacks):
        issue = env["issue"]
        with django_capture_on_commit_callbacks(execute=True):
            IssueComment.objects.create(
                issue=issue, project=env["project"], comment_html="<p>Try again</p>", actor=env["user"]
            )
            IssueComment.objects.create(
                issue=issue, project=env["project"], comment_html="<p>bot</p>", actor=env["agent"].bot_user
            )
        assert [event.name for event in emitted] == ["work_item.commented"]
        assert emitted[0].data["text"].strip() == "Try again"
        update_settings(env["project"], {"enabled": False})
        with django_capture_on_commit_callbacks(execute=True):
            IssueComment.objects.create(issue=issue, project=env["project"], comment_html="<p>x</p>", actor=env["user"])
        assert len(emitted) == 1


def _markers(pr):
    stored = ExternalEntity.objects.get(pk=pr.pk).data or {}
    return {"agent_events": stored.get("agent_events") or {}}


# --- endpoints and permissions ----------------------------------------------------------------

BASE = "/api/integrations/workspaces/test-workspace"
V1 = "/api/v1/workspaces/test-workspace"


def _member(env, email="member@plane.so", role=15):
    user = User.objects.create(email=email, username=email.split("@")[0])
    WorkspaceMember.objects.create(workspace=env["workspace"], member=user, role=role)
    ProjectMember.objects.create(project=env["project"], member=user, role=role)
    return user


@pytest.mark.django_db
class TestEndpoints:
    def _subs_url(self, env):
        return f"{BASE}/projects/{env['project'].id}/agent-triggers/subscriptions/"

    def test_admin_crud(self, env, session_client):
        url = self._subs_url(env)
        resp = session_client.post(
            url,
            {"name": "CI", "events": ["checks.failed"], "target_type": "webhook", "target": {"url": HOOK_URL}},
            format="json",
        )
        assert resp.status_code == 201, resp.data
        assert len(resp.data["secret"]) == 64 and resp.data["has_secret"]
        sub_id = resp.data["id"]
        listed = session_client.get(url).data
        assert [item["id"] for item in listed] == [sub_id] and "secret" not in listed[0]

        resp = session_client.patch(f"{url}{sub_id}/", {"enabled": False, "rotate_secret": True}, format="json")
        assert resp.status_code == 200 and resp.data["enabled"] is False and "secret" in resp.data
        resp = session_client.patch(f"{url}{sub_id}/", {"name": "Renamed"}, format="json")
        assert "secret" not in resp.data

        bad = session_client.post(
            url,
            {"name": "x", "events": ["nope"], "target_type": "webhook", "target": {"url": HOOK_URL}},
            format="json",
        )
        assert bad.status_code == 400 and "Unknown event" in bad.data["error"]
        bad = session_client.post(
            url,
            {"name": "x", "events": ["checks.failed"], "target_type": "webhook", "target": {"url": "http://x.test"}},
            format="json",
        )
        assert bad.status_code == 400 and "https" in bad.data["error"]
        bad = session_client.post(
            url,
            {
                "name": "x",
                "events": ["checks.failed"],
                "target_type": "repository_dispatch",
                "target": {"repository": "acme/unknown"},
            },
            format="json",
        )
        assert bad.status_code == 400 and "isn't connected" in bad.data["error"]

        assert session_client.delete(f"{url}{sub_id}/").status_code == 204
        assert not IntegrationAgentSubscription.objects.exists()

    def test_settings_and_overview(self, env, session_client):
        url = f"{BASE}/projects/{env['project'].id}/agent-triggers/settings/"
        resp = session_client.patch(url, {"max_dispatches": 5, "cooldown_seconds": 60}, format="json")
        assert resp.status_code == 200 and resp.data["max_dispatches"] == 5 and resp.data["enabled"] is True
        assert session_client.patch(url, {"max_dispatches": 999}, format="json").status_code == 400
        overview = session_client.get(f"{BASE}/agent-triggers/").data
        core = next(item for item in overview["projects"] if item["identifier"] == "CORE")
        assert core["settings"]["cooldown_seconds"] == 60
        other = next(item for item in overview["projects"] if item["identifier"] == "OTH")
        assert other["settings"]["enabled"] is False
        assert "acme/web" in overview["repositories"] and overview["agents"][0]["slug"] == env["agent"].slug

    def test_members_cannot_manage(self, env, api_client):
        api_client.force_authenticate(user=_member(env))
        assert api_client.get(self._subs_url(env)).status_code == 403
        assert api_client.get(f"{BASE}/agent-triggers/").status_code == 403
        assert api_client.get(f"{BASE}/agent-triggers/dispatches/").status_code == 403
        url = f"{BASE}/projects/{env['project'].id}/agent-triggers/settings/"
        assert api_client.patch(url, {"enabled": False}, format="json").status_code == 403

    def test_dispatch_log_and_replay(self, env, session_client, sent, django_capture_on_commit_callbacks):
        webhook_sub(env)
        dispatch = handle_event(checks_event(env))[0]
        IntegrationAgentDispatch.objects.filter(pk=dispatch.pk).update(status="dead", last_error="boom", attempts=5)
        log = session_client.get(f"{BASE}/agent-triggers/dispatches/?status=dead").data
        assert log["count"] == 1 and log["results"][0]["can_replay"] is True
        assert log["results"][0]["work_item"]["identifier"].startswith("CORE-")
        detail = session_client.get(f"{BASE}/agent-triggers/dispatches/{dispatch.id}/").data
        assert detail["last_error"] == "boom"
        with django_capture_on_commit_callbacks(execute=True):
            resp = session_client.post(f"{BASE}/agent-triggers/dispatches/{dispatch.id}/replay/")
        assert resp.status_code == 202 and resp.data["status"] == "queued" and resp.data["attempts"] == 0
        sent.assert_called_with(str(dispatch.id))

        for _ in range(3):
            handle_event(checks_event(env))
        skipped = IntegrationAgentDispatch.objects.filter(status="skipped").first()
        resp = session_client.post(f"{BASE}/agent-triggers/dispatches/{skipped.id}/replay/")
        assert resp.status_code == 409 and "Re-run agent" in resp.data["error"]

        IntegrationAgentDispatch.objects.filter(pk=dispatch.pk).update(status="failed")
        resp = session_client.post(f"{BASE}/agent-triggers/dispatches/replay-failed/", {}, format="json")
        assert resp.status_code == 202 and resp.data["replayed"] == 1

    def test_redispatch_endpoint(self, env, api_client, sent):
        webhook_sub(env)
        for _ in range(3):
            handle_event(checks_event(env))
        key = f"CORE-{env['issue'].sequence_id}"
        url = f"{BASE}/work-items/{key}/agent-dispatch/"

        guest = _member(env, "guest@plane.so", role=5)
        api_client.force_authenticate(user=guest)
        assert api_client.post(url, {}, format="json").status_code == 403

        api_client.force_authenticate(user=_member(env))
        state = api_client.get(url).data
        assert state["needs_human"] is True and state["counters"][0]["attempts"] == 2
        resp = api_client.post(url, {}, format="json")
        assert resp.status_code == 202, resp.data
        assert resp.data["dispatches"][0]["manual"] is True and resp.data["needs_human"] is False
        assert resp.data["counters"][0]["attempts"] == 0
        bad = api_client.post(url, {"event": "nope"}, format="json")
        assert bad.status_code == 400

        outsider = User.objects.create(email="out@plane.so", username="out")
        api_client.force_authenticate(user=outsider)
        assert api_client.post(url, {}, format="json").status_code == 403

    def test_api_key_read(self, env, api_client, sent):
        webhook_sub(env)
        url = f"{V1}/projects/{env['project'].id}/agent-subscriptions/"
        api_client.force_authenticate(user=None)
        token, _ = create_agent_token(env["agent"], projects=[env["project"]])
        resp = api_client.get(url, HTTP_X_API_KEY=token.token)
        assert resp.status_code == 200, resp.data
        assert resp.data["settings"]["enabled"] is True
        assert resp.data["subscriptions"][0]["target"] == {"url": HOOK_URL}
        assert "secret" not in resp.data["subscriptions"][0]

        other_url = f"{V1}/projects/{env['other_project'].id}/agent-subscriptions/"
        assert api_client.get(other_url, HTTP_X_API_KEY=token.token).status_code == 403

        state = api_client.get(
            f"{V1}/work-items/CORE-{env['issue'].sequence_id}/agent-dispatch/", HTTP_X_API_KEY=token.token
        )
        assert state.status_code == 200 and state.data["settings"]["max_dispatches"] == 2
