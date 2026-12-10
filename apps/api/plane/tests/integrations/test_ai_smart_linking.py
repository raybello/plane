# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Track H1: PROJ-NEW creation (F2.7), AI issue-from-PR (F2.8) and auto-link on merge (F2.9)."""

import json
import uuid
from unittest.mock import MagicMock, patch

import pytest

from plane.db.models import (
    Cycle,
    CycleIssue,
    Issue,
    IssueActivity,
    IssueAssignee,
    IssueLabel,
    Label,
    Module,
    ModuleIssue,
    Project,
    State,
    User,
    WorkspaceMember,
)
from plane.integrations.constants import EntityKind, LinkSource, LinkType
from plane.integrations.models import (
    ExternalEntity,
    IntegrationRepoProjectMapping,
    IntegrationUserAccount,
    WorkItemExternalLink,
)
from plane.integrations.preferences import update_settings
from plane.tests.integrations.test_linking import pr_payload, run

pytest_plugins = ["plane.tests.integrations.test_linking"]

BASE = "https://plane.example.test"


@pytest.fixture(autouse=True)
def web_url(settings):
    settings.WEB_URL = BASE


def _mock_llm_completion(content: str):
    completion = MagicMock()
    completion.choices = [MagicMock(message=MagicMock(content=content))]
    client = MagicMock()
    client.chat.completions.create.return_value = completion
    return client


@pytest.mark.django_db
class TestProjNewCreation:
    def test_closing_magic_word_creates_started_item_assigned_to_author(self, setup, github_client, create_user):
        IntegrationUserAccount.objects.create(user=create_user, external_user_id=321, login="octo")
        before_count = Issue.objects.filter(project=setup["project"]).count()

        run(
            setup,
            "pull_request",
            pr_payload(
                title="Add OAuth PKCE flow",
                body="Implements PKCE for mobile clients.\n\nFixes SBX-NEW",
            ),
        )

        assert Issue.objects.filter(project=setup["project"]).count() == before_count + 1
        entity = ExternalEntity.objects.get(kind=EntityKind.PULL_REQUEST)
        link = WorkItemExternalLink.objects.get(entity=entity, is_skipped=False)
        issue = link.issue
        assert link.link_type == LinkType.CLOSES
        assert link.source == LinkSource.AUTO
        assert issue.name == "Add OAuth PKCE flow"
        assert issue.state.group == "started"
        assert issue.created_by_id == setup["installation"].bot_user_id
        assert "Implements PKCE for mobile clients." in issue.description_html
        assert "https://github.com/acme/web/pull/12" in issue.description_html
        assert list(IssueAssignee.objects.filter(issue=issue).values_list("assignee_id", flat=True)) == [create_user.id]
        assert IssueActivity.objects.filter(
            issue=issue, field="github", verb="linked", actor=setup["installation"].bot_user
        ).exists()

    def test_bare_proj_new_in_body_creates_contributes_link(self, setup, github_client):
        run(
            setup,
            "pull_request",
            pr_payload(title="Refactor cache keys", body="Track this work under SBX-NEW please."),
        )
        entity = ExternalEntity.objects.get(kind=EntityKind.PULL_REQUEST)
        link = WorkItemExternalLink.objects.get(entity=entity, is_skipped=False)
        assert link.link_type == LinkType.CONTRIBUTES
        assert link.issue.name == "Refactor cache keys"

    def test_refs_proj_new_in_title_is_contributes_not_duplicate(self, setup, github_client):
        run(
            setup,
            "pull_request",
            pr_payload(title="Refs SBX-NEW clean up metrics", body=""),
        )
        entity = ExternalEntity.objects.get(kind=EntityKind.PULL_REQUEST)
        links = list(WorkItemExternalLink.objects.filter(entity=entity, is_skipped=False))
        assert len(links) == 1
        assert links[0].link_type == LinkType.CONTRIBUTES

    def test_idempotent_across_edit_and_synchronize(self, setup, github_client):
        before_count = Issue.objects.filter(project=setup["project"]).count()
        run(setup, "pull_request", pr_payload(title="Add dark mode", body="Fixes SBX-NEW"))
        run(
            setup,
            "pull_request",
            pr_payload(
                "edited",
                title="Add dark mode toggle",
                body="Fixes SBX-NEW\nMore details",
                updated_at="2026-12-10T11:00:00Z",
            ),
        )
        run(
            setup,
            "pull_request",
            pr_payload(
                "synchronize",
                title="Add dark mode toggle",
                body="Fixes SBX-NEW\nMore details",
                updated_at="2026-12-10T12:00:00Z",
            ),
        )
        assert Issue.objects.filter(project=setup["project"]).count() == before_count + 1
        assert WorkItemExternalLink.objects.filter(is_skipped=False).count() == 1

    def test_fallback_to_default_state_when_no_started_state(self, setup, github_client):
        State.objects.filter(project=setup["project"], group="started").delete()
        todo = State.objects.get(project=setup["project"], name="Todo")
        todo.default = True
        todo.save(update_fields=["default"])

        run(setup, "pull_request", pr_payload(title="Migrate queue", body="Fixes SBX-NEW"))
        link = WorkItemExternalLink.objects.get(is_skipped=False)
        assert link.issue.state_id == todo.id

    def test_disabled_setting_skips_creation(self, setup, github_client, workspace):
        update_settings(workspace.id, {"create_from_new_enabled": False})
        before_count = Issue.objects.filter(project=setup["project"]).count()
        run(setup, "pull_request", pr_payload(title="New feature", body="Fixes SBX-NEW"))
        assert Issue.objects.filter(project=setup["project"]).count() == before_count
        assert WorkItemExternalLink.objects.count() == 0


@pytest.mark.django_db
class TestAIIssueFromPR:
    def test_applies_llm_fields_and_ignores_invalid_ids(self, setup, github_client, workspace, create_user):
        project = setup["project"]
        other_project = Project.objects.create(
            name="Other", identifier="OTH", workspace=workspace, created_by=create_user
        )
        valid_label = Label.objects.create(name="backend", project=project, workspace=workspace, color="#123456")
        other_label = Label.objects.create(name="other", project=other_project, workspace=workspace, color="#654321")
        valid_cycle = Cycle.objects.create(name="Sprint 1", project=project, workspace=workspace, owned_by=create_user)
        valid_module = Module.objects.create(name="Auth", project=project, workspace=workspace)

        ai_payload = json.dumps(
            {
                "title": "Implement OAuth token rotation",
                "description_html": "<p>Rotates refresh tokens on every use.</p><ul><li>Adds rotation check</li></ul>",
                "label_ids": [str(valid_label.id), str(other_label.id), str(uuid.uuid4())],
                "cycle_id": str(valid_cycle.id),
                "module_id": str(valid_module.id),
            }
        )
        mock_openai = _mock_llm_completion(ai_payload)

        with (
            patch(
                "plane.integrations.github.smart_linking.get_ai_llm_config",
                return_value=("sk-test", "gpt-4o-mini", "openai", None),
            ),
            patch("plane.integrations.github.smart_linking.OpenAI", return_value=mock_openai),
        ):
            run(
                setup,
                "pull_request",
                pr_payload(title="wip auth stuff", body="Fixes SBX-NEW", changed_files=4),
            )

        link = WorkItemExternalLink.objects.get(is_skipped=False)
        issue = link.issue
        assert issue.name == "Implement OAuth token rotation"
        assert "Rotates refresh tokens on every use." in issue.description_html
        assert "https://github.com/acme/web/pull/12" in issue.description_html
        assert list(IssueLabel.objects.filter(issue=issue).values_list("label_id", flat=True)) == [valid_label.id]
        assert list(CycleIssue.objects.filter(issue=issue).values_list("cycle_id", flat=True)) == [valid_cycle.id]
        assert list(ModuleIssue.objects.filter(issue=issue).values_list("module_id", flat=True)) == [valid_module.id]
        assert link.metadata.get("ai_generated") is True

    def test_falls_back_cleanly_on_llm_error(self, setup, github_client):
        mock_openai = MagicMock()
        mock_openai.chat.completions.create.side_effect = RuntimeError("LLM timeout")

        with (
            patch(
                "plane.integrations.github.smart_linking.get_ai_llm_config",
                return_value=("sk-test", "gpt-4o-mini", "openai", None),
            ),
            patch("plane.integrations.github.smart_linking.OpenAI", return_value=mock_openai),
        ):
            run(
                setup,
                "pull_request",
                pr_payload(title="Fix rate limiter", body="Prevents burst spikes.\n\nFixes SBX-NEW"),
            )

        link = WorkItemExternalLink.objects.get(is_skipped=False)
        assert link.issue.name == "Fix rate limiter"
        assert "Prevents burst spikes." in link.issue.description_html
        assert link.metadata.get("ai_generated") is False

    def test_falls_back_cleanly_on_invalid_json(self, setup, github_client):
        mock_openai = _mock_llm_completion("not valid json at all")

        with (
            patch(
                "plane.integrations.github.smart_linking.get_ai_llm_config",
                return_value=("sk-test", "gpt-4o-mini", "openai", None),
            ),
            patch("plane.integrations.github.smart_linking.OpenAI", return_value=mock_openai),
        ):
            run(setup, "pull_request", pr_payload(title="Add webhook retries", body="Fixes SBX-NEW"))

        link = WorkItemExternalLink.objects.get(is_skipped=False)
        assert link.issue.name == "Add webhook retries"
        assert link.metadata.get("ai_generated") is False

    def test_skips_llm_when_ai_setting_disabled(self, setup, github_client, workspace):
        update_settings(workspace.id, {"ai_issue_from_pr_enabled": False})
        with patch("plane.integrations.github.smart_linking.OpenAI") as openai_cls:
            run(setup, "pull_request", pr_payload(title="Plain creation", body="Fixes SBX-NEW"))
        openai_cls.assert_not_called()
        assert WorkItemExternalLink.objects.get(is_skipped=False).issue.name == "Plain creation"


@pytest.mark.django_db
class TestAutoLinkOnMerge:
    def _merged_payload(self, **kwargs):
        return pr_payload(
            "closed",
            state="closed",
            merged=True,
            merged_at="2026-12-10T15:00:00Z",
            updated_at="2026-12-10T15:00:00Z",
            **kwargs,
        )

    def test_high_confidence_auto_links_on_merge(self, setup, github_client, create_user):
        project = setup["project"]
        todo = State.objects.get(project=project, name="Todo")
        target = Issue.objects.create(
            name="OAuth token refresh timeout on mobile",
            description_stripped="Handle OAuth token refresh timeout when access token expires.",
            project=project,
            state=todo,
        )
        IntegrationUserAccount.objects.create(user=create_user, external_user_id=321, login="octo")
        IssueAssignee.objects.create(issue=target, assignee=create_user, project=project)

        run(
            setup,
            "pull_request",
            self._merged_payload(
                number=21,
                title="Fix OAuth token refresh timeout on mobile",
                branch="octo/oauth-token-refresh-timeout",
                body="Resolves timeout during OAuth token refresh.",
            ),
        )

        entity = ExternalEntity.objects.get(kind=EntityKind.PULL_REQUEST, number=21)
        link = WorkItemExternalLink.objects.get(entity=entity, is_skipped=False)
        assert link.issue_id == target.id
        assert link.link_type == LinkType.CONTRIBUTES
        assert link.source == LinkSource.AUTO
        assert IssueActivity.objects.filter(issue=target, field="github", verb="linked").exists()
        github_client.post.assert_called_once()

    def test_medium_confidence_stores_pending_suggestions(self, setup, github_client):
        project = setup["project"]
        todo = State.objects.get(project=project, name="Todo")
        target = Issue.objects.create(
            name="Webhook signature verification timeout in worker queue",
            description_stripped="Investigate webhook signature verification delays.",
            project=project,
            state=todo,
        )

        run(
            setup,
            "pull_request",
            self._merged_payload(
                number=22,
                title="Improve webhook signature verification",
                branch="feat/webhook-verify",
                body="Speeds up signature checks.",
            ),
        )

        entity = ExternalEntity.objects.get(kind=EntityKind.PULL_REQUEST, number=22)
        assert not WorkItemExternalLink.objects.filter(entity=entity, is_skipped=False).exists()
        suggestions = entity.data.get("auto_link_suggestions") or []
        assert len(suggestions) >= 1
        top = suggestions[0]
        assert top["issue_id"] == str(target.id)
        assert top["status"] == "pending"
        assert 0.35 <= top["score"] < 0.72

    def test_already_linked_pr_is_skipped_on_merge(self, setup, github_client):
        project = setup["project"]
        todo = State.objects.get(project=project, name="Todo")
        Issue.objects.create(name="Fix billing invoice export", project=project, state=todo)

        run(
            setup,
            "pull_request",
            self._merged_payload(
                number=23,
                title="Fix billing invoice export",
                body="Fixes SBX-1",
            ),
        )

        entity = ExternalEntity.objects.get(kind=EntityKind.PULL_REQUEST, number=23)
        links = list(WorkItemExternalLink.objects.filter(entity=entity, is_skipped=False))
        assert len(links) == 1
        assert links[0].issue_id == setup["issues"][0].id
        assert "auto_link_suggestions" not in entity.data

    def test_auto_create_closing_item_on_merge(self, setup, github_client, workspace):
        project = setup["project"]
        done = State.objects.create(name="Done", project=project, group="completed")
        IntegrationRepoProjectMapping.objects.create(repository=setup["repository"], project=project)
        update_settings(workspace.id, {"auto_create_on_merge_enabled": True})

        before_count = Issue.objects.filter(project=project).count()
        run(
            setup,
            "pull_request",
            self._merged_payload(
                number=24,
                title="Upgrade cryptography dependency",
                branch="chore/bump-crypto",
                body="Routine security bump.",
            ),
        )

        assert Issue.objects.filter(project=project).count() == before_count + 1
        entity = ExternalEntity.objects.get(kind=EntityKind.PULL_REQUEST, number=24)
        link = WorkItemExternalLink.objects.get(entity=entity, is_skipped=False)
        assert link.link_type == LinkType.CLOSES
        assert link.issue.name == "Upgrade cryptography dependency"
        # Because smart_linking runs before pr_automation, default merge automation moves it to Done!
        link.issue.refresh_from_db()
        assert link.issue.state_id == done.id

    def test_suggestions_api_list_accept_dismiss_and_permissions(self, setup, session_client, workspace, github_client):
        project = setup["project"]
        todo = State.objects.get(project=project, name="Todo")
        target_a = Issue.objects.create(
            name="Webhook signature verification timeout in worker queue",
            project=project,
            state=todo,
        )
        target_b = Issue.objects.create(
            name="Webhook signature verification logging improvements",
            project=project,
            state=todo,
        )

        run(
            setup,
            "pull_request",
            self._merged_payload(
                number=25,
                title="Improve webhook signature verification",
                branch="feat/webhook-verify",
                body="",
            ),
        )
        entity = ExternalEntity.objects.get(kind=EntityKind.PULL_REQUEST, number=25)

        list_url = f"/api/integrations/workspaces/{workspace.slug}/github/suggestions/"
        resp = session_client.get(list_url)
        assert resp.status_code == 200
        groups = resp.json()
        assert len(groups) == 1
        assert groups[0]["entity_id"] == str(entity.id)
        suggested_ids = {s["issue_id"] for s in groups[0]["suggestions"]}
        assert str(target_a.id) in suggested_ids
        assert str(target_b.id) in suggested_ids

        # Dismiss target_b
        dismiss_url = f"/api/integrations/workspaces/{workspace.slug}/github/suggestions/{entity.id}/dismiss/"
        resp = session_client.post(dismiss_url, {"issue_id": str(target_b.id)}, format="json")
        assert resp.status_code == 200
        assert resp.json()["status"] == "dismissed"

        # target_b no longer appears in list
        groups = session_client.get(list_url).json()
        assert [s["issue_id"] for s in groups[0]["suggestions"]] == [str(target_a.id)]

        # Accept target_a as closes
        accept_url = f"/api/integrations/workspaces/{workspace.slug}/github/suggestions/{entity.id}/accept/"
        resp = session_client.post(accept_url, {"issue_id": str(target_a.id), "link_type": "closes"}, format="json")
        assert resp.status_code == 200
        assert resp.json()["status"] == "accepted"
        link = WorkItemExternalLink.objects.get(entity=entity, issue=target_a, is_skipped=False)
        assert link.link_type == LinkType.CLOSES

        # No pending suggestions left
        assert session_client.get(list_url).json() == []

        # Guest user (role=5) is forbidden
        guest = User.objects.create(email="guest@plane.example.test", username="guest_user")
        WorkspaceMember.objects.create(workspace=workspace, member=guest, role=5)
        session_client.force_authenticate(user=guest)
        assert session_client.get(list_url).status_code == 403
        assert session_client.post(dismiss_url, {"issue_id": str(target_a.id)}, format="json").status_code == 403
