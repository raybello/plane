# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""The in-process agent event bus: handlers run after commit and never raise."""

import pytest
from django.db import transaction

from plane.integrations.agents import events


@pytest.fixture
def bus():
    snapshot = events._clear_subscribers_for_tests()
    yield
    events._restore_subscribers_for_tests(snapshot)


@pytest.mark.django_db
def test_handlers_run_after_commit(bus, django_capture_on_commit_callbacks):
    seen = []
    events.subscribe(events.WORK_ITEM_ASSIGNED_TO_AGENT, seen.append)
    events.subscribe(events.ALL, lambda event: seen.append(("all", event.name)))
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        event = events.emit(events.WORK_ITEM_ASSIGNED_TO_AGENT, workspace_id="ws", data={"reason": "label"})
        assert seen == []  # nothing runs before the commit
    assert len(callbacks) == 1
    assert seen == [event, ("all", events.WORK_ITEM_ASSIGNED_TO_AGENT)]
    assert event.data == {"reason": "label"} and event.workspace_id == "ws"


@pytest.mark.django_db
def test_rolled_back_events_are_dropped(bus, django_capture_on_commit_callbacks):
    seen = []
    events.subscribe(events.CHECKS_FAILED, seen.append)
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        try:
            with transaction.atomic():
                events.emit(events.CHECKS_FAILED, workspace_id="ws")
                raise RuntimeError("roll back")
        except RuntimeError:
            pass
    assert callbacks == [] and seen == []


@pytest.mark.django_db
def test_failing_handler_is_logged_not_raised(bus, django_capture_on_commit_callbacks, caplog):
    seen = []

    def broken(event):
        raise ValueError("boom")

    events.subscribe(events.REVIEW_COMMENT, broken)
    events.subscribe(events.REVIEW_COMMENT, seen.append)
    events.subscribe(events.REVIEW_COMMENT, seen.append)  # duplicate registration is ignored
    with django_capture_on_commit_callbacks(execute=True):
        events.emit(events.REVIEW_COMMENT, workspace_id="ws")
    assert len(seen) == 1
    assert "agent event handler failed" in caplog.text

    events.unsubscribe(events.REVIEW_COMMENT, broken)
    with django_capture_on_commit_callbacks(execute=True):
        events.emit(events.REVIEW_COMMENT, workspace_id="ws")
    assert len(seen) == 2


def test_default_subscriber_logs_every_event():
    assert events.log_event in events._SUBSCRIBERS[events.ALL]
    assert set(events.EVENTS) >= {"work_item.assigned_to_agent", "checks.failed", "review.changes_requested"}
