# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""A2: merge queues, externally merged PRs and closing PRs of cancelled work items."""

from unittest.mock import patch

import pytest

from plane.db.models import Issue, IssueRelation, State
from plane.integrations.github.cancellation import close_pull_requests_for
from plane.integrations.models import ExternalEntity
from plane.integrations.preferences import update_settings

from .test_pr_automation import at, env, fire, github_client, quiet, state_of  # noqa: F401
from .test_linking import pr_payload


@pytest.mark.django_db
class TestMergeQueue:
    def test_queued_pr_is_ready_to_merge(self, env, github_client):  # noqa: F811
        from plane.integrations.constants import PREvent
        from plane.integrations.models import PRAutomationRule

        PRAutomationRule.objects.create(
            project=env["project"], event=PREvent.READY_TO_MERGE, target_state=env["states"]["QA"]
        )
        fire(env, "pull_request", pr_payload(title="SBX-1", updated_at=at()))
        group = {"head_ref": "gh-readonly-queue/main/pr-12-abcdef0123", "head_sha": "x"}
        fire(env, "merge_group", {"action": "checks_requested", "merge_group": group, "repository": {"id": 1}})
        assert state_of(env) == "QA"
        assert ExternalEntity.objects.get().data["in_merge_queue"] is True
        fire(
            env,
            "merge_group",
            {"action": "destroyed", "reason": "dequeued", "merge_group": group, "repository": {"id": 1}},
        )
        assert ExternalEntity.objects.get().data["in_merge_queue"] is False

    def test_externally_merged_label_counts_as_merge(self, env, github_client):  # noqa: F811
        fire(env, "pull_request", pr_payload(title="SBX-1", updated_at=at()))
        fire(
            env,
            "pull_request",
            pr_payload(
                "closed", title="SBX-1", state="closed", labels=[{"name": "Externally-Merged"}], updated_at=at()
            ),
        )
        assert state_of(env) == "Done"
        assert ExternalEntity.objects.get().state == "merged"


@pytest.mark.django_db
class TestCancellation:
    def open_pr(self, env, number, title):  # noqa: F811
        fire(env, "pull_request", pr_payload(number=number, title=title, updated_at=at()))

    def test_cancelling_closes_prs_only_needed_by_it(self, env, github_client, workspace):  # noqa: F811
        other = Issue.objects.create(name="Other", project=env["project"], state=env["states"]["Todo"])
        self.open_pr(env, 1, "SBX-1 only")
        self.open_pr(env, 2, f"SBX-1 and SBX-{other.sequence_id}")
        self.open_pr(env, 3, "related to nothing")  # no link
        github_client.reset_mock()

        issue = Issue.objects.get(pk=env["issue"].pk)
        assert close_pull_requests_for(issue, "cancelled") == [1]
        github_client.patch.assert_called_once_with("/repos/acme/web/pulls/1", json={"state": "closed"})
        comment = github_client.post.call_args.kwargs["json"]["body"]
        assert comment == "Closing: SBX-1 was cancelled in Plane."
        assert ExternalEntity.objects.get(number=1).state == "closed"

        # Once the other item is finished too, the shared PR can be closed.
        Issue.objects.filter(pk=other.pk).update(state=env["states"]["Cancelled"])
        assert close_pull_requests_for(issue, "cancelled") == [2]

    def test_setting_off(self, env, github_client, workspace):  # noqa: F811
        self.open_pr(env, 1, "SBX-1")
        update_settings(workspace.id, {"close_prs_on_cancel": False})
        assert close_pull_requests_for(Issue.objects.get(pk=env["issue"].pk), "cancelled") == []

    def test_signals_schedule_on_cancel_and_duplicate(self, env, github_client):  # noqa: F811
        self.open_pr(env, 1, "SBX-1")
        issue = Issue.objects.get(pk=env["issue"].pk)
        with patch("plane.integrations.signals.schedule_pr_close") as schedule:
            issue.state = State.objects.get(project=env["project"], name="Cancelled")
            issue.save()
            assert schedule.call_args.args[2] == "cancelled"
            schedule.reset_mock()
            issue.state = State.objects.get(project=env["project"], name="Done")
            issue.save()
            schedule.assert_not_called()
            other = Issue.objects.create(name="Original", project=env["project"], state=env["states"]["Todo"])
            IssueRelation.objects.create(
                issue=issue, related_issue=other, relation_type="duplicate", project=env["project"]
            )
            assert schedule.call_args.args[2] == "marked as a duplicate"
