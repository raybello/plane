# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""D2: comments, mentions and transfers for synced GitHub issues."""

from unittest.mock import MagicMock, patch

import pytest

from plane.db.models import IssueComment, User, WorkspaceMember
from plane.integrations.constants import Provider
from plane.integrations.crypto import encrypt_secret
from plane.integrations.events.registry import EventContext, dispatch
from plane.integrations.github.comment_sync import PLANE_MARK, sync_comment_outbound
from plane.integrations.github.markup import clean_github_html, html_to_markdown
from plane.integrations.models import (
    ExternalUserMapping,
    IntegrationRepository,
    IntegrationUserAccount,
    SyncRecord,
    WorkItemExternalLink,
)

from .test_issue_sync import FakeGitHub, env, fire, gh_issue, github, quiet, synced_issue  # noqa: F401


def comment_event(env, action, number, comment_id, body, login="octo", user_id=300):  # noqa: F811
    ctx = EventContext(
        delivery=None,
        provider=Provider.GITHUB,
        host="github.com",
        event="issue_comment",
        action=action,
        payload={
            "action": action,
            "issue": gh_issue(number, "x"),
            "comment": {"id": comment_id, "body": body, "user": {"login": login, "id": user_id}},
            "repository": {"id": 1, "full_name": "acme/web"},
        },
        installation=env["installation"],
    )
    dispatch(ctx)
    return ctx.results[0]  # the comment-sync handler runs first (preview detection also listens)


@pytest.mark.unit
class TestMentions:
    def test_github_mentions_become_plane_mentions_for_mapped_users(self):
        html = (
            '<p>Hi <a class="user-mention notranslate" href="https://github.com/octo">@octo</a> '
            'and <a class="user-mention" href="https://github.com/zed">@zed</a></p>'
        )
        cleaned = clean_github_html(html, lambda login: "u-1" if login == "octo" else None)
        assert '<mention-component entity_identifier="u-1" entity_name="user_mention">' in cleaned
        assert 'href="https://github.com/zed"' in cleaned  # unmapped people stay profile links

    def test_plane_mentions_become_github_logins(self):
        html = '<p>cc <mention-component entity_identifier="u-1" entity_name="user_mention"></mention-component></p>'
        assert html_to_markdown(html, lambda uid: "@octo" if uid == "u-1" else None) == "cc @octo"


@pytest.mark.django_db
class TestInboundComments:
    def test_comment_from_mapped_user_create_edit_delete(self, env, github, create_user):  # noqa: F811
        IntegrationUserAccount.objects.create(user=create_user, external_user_id=300, login="octo")
        fire(env, "opened", gh_issue(1, "Bug"))
        issue = synced_issue(1)

        assert comment_event(env, "created", 1, 55, "Looks bad") == "synced"
        comment = IssueComment.objects.get(issue=issue)
        assert comment.actor == create_user and comment.comment_html == "<p>Looks bad</p>"

        assert comment_event(env, "edited", 1, 55, "Looks really bad") == "synced"
        comment.refresh_from_db()
        assert comment.comment_html == "<p>Looks really bad</p>" and comment.edited_at is not None
        assert comment_event(env, "edited", 1, 55, "Looks really bad") == "unchanged"

        assert comment_event(env, "deleted", 1, 55, "Looks really bad") == "deleted"
        assert not IssueComment.objects.filter(issue=issue).exists()

    def test_unmapped_author_gets_a_byline(self, env, github):  # noqa: F811
        fire(env, "opened", gh_issue(2, "Bug"))
        comment_event(env, "created", 2, 56, "From outside", login="stranger", user_id=999)
        comment = IssueComment.objects.get(issue=synced_issue(2))
        assert comment.actor == env["installation"].bot_user
        assert comment.comment_html.startswith("<p><em>@stranger on GitHub</em></p>")

    def test_linkback_and_own_comments_are_skipped(self, env, github):  # noqa: F811
        fire(env, "opened", gh_issue(3, "Bug"))
        assert comment_event(env, "created", 3, 57, "<!-- plane-linkback -->\nstuff") == "own-linkback"
        assert comment_event(env, "created", 3, 58, f"hello\n\n{PLANE_MARK}") == "own-comment"
        assert not IssueComment.objects.exists()

    def test_comments_off_and_unsynced_issues(self, env, github):  # noqa: F811
        assert comment_event(env, "created", 9, 59, "nobody") == "not-synced"
        fire(env, "opened", gh_issue(4, "Bug"))
        env["mapping"].field_map = {"comments": False}
        env["mapping"].save()
        assert comment_event(env, "created", 4, 60, "x") == "comments-off"


@pytest.mark.django_db
class TestOutboundComments:
    def test_plane_comment_posted_as_app_then_edited_and_deleted(self, env, github, create_user):  # noqa: F811
        fire(env, "opened", gh_issue(5, "Bug"))
        issue = synced_issue(5)
        comment = IssueComment.objects.create(
            issue=issue, project=env["project"], comment_html="<p>On it</p>", actor=create_user
        )
        github.post = MagicMock(return_value={"id": 777})
        assert sync_comment_outbound(comment.id, client=github) == {"created": True}
        body = github.post.call_args.kwargs["json"]["body"]
        assert body.startswith(f"**{create_user.display_name}** (via Plane):") and PLANE_MARK in body
        assert SyncRecord.objects.get(comment=comment).external_comment_id == "777"

        assert sync_comment_outbound(comment.id, client=github) == {}  # unchanged
        # The webhook for our own comment is recognised and ignored.
        assert comment_event(env, "created", 5, 777, body) == "unchanged"

        comment.comment_html = "<p>Done</p>"
        comment.save()
        github.patch = MagicMock()
        assert sync_comment_outbound(comment.id, client=github) == {"updated": True}
        assert github.patch.call_args.args[0] == "/repos/acme/web/issues/comments/777"

        comment.delete()
        github.delete = MagicMock()
        assert sync_comment_outbound(comment.id, client=github) == {"deleted": True}
        github.delete.assert_called_once_with("/repos/acme/web/issues/comments/777")

    def test_connected_author_posts_as_themselves(self, env, github, create_user):  # noqa: F811
        fire(env, "opened", gh_issue(6, "Bug"))
        IntegrationUserAccount.objects.create(
            user=create_user, external_user_id=300, login="octo", access_token=encrypt_secret("ghu_me")
        )
        comment = IssueComment.objects.create(
            issue=synced_issue(6), project=env["project"], comment_html="<p>Mine</p>", actor=create_user
        )
        personal = MagicMock(post=MagicMock(return_value={"id": 778}))
        with patch("plane.integrations.github.oauth.user_client", return_value=personal):
            sync_comment_outbound(comment.id, client=github)
        assert not personal.post.call_args.kwargs["json"]["body"].startswith("**")

    def test_mentions_go_out_as_logins(self, env, github, create_user, workspace):  # noqa: F811
        fire(env, "opened", gh_issue(7, "Bug"))
        teammate = User.objects.create(email="t@example.test", username="teammate", display_name="Tea")
        WorkspaceMember.objects.create(workspace=workspace, member=teammate, role=15)
        ExternalUserMapping.objects.create(workspace=workspace, external_user_id=42, login="tea-gh", user=teammate)
        comment = IssueComment.objects.create(
            issue=synced_issue(7),
            project=env["project"],
            comment_html=(
                f'<p>cc <mention-component entity_identifier="{teammate.id}" '
                'entity_name="user_mention"></mention-component></p>'
            ),
            actor=create_user,
        )
        github.post = MagicMock(return_value={"id": 779})
        sync_comment_outbound(comment.id, client=github)
        assert "cc @tea-gh" in github.post.call_args.kwargs["json"]["body"]


@pytest.mark.django_db
class TestTransfer:
    def test_link_follows_transfer_to_known_repo(self, env, github):  # noqa: F811
        fire(env, "opened", gh_issue(8, "Moving"))
        IntegrationRepository.objects.create(
            installation=env["installation"],
            workspace=env["project"].workspace,
            external_repo_id=2,
            full_name="acme/api",
        )
        new_issue = {**gh_issue(3, "Moving"), "node_id": "I_new", "html_url": "https://github.com/acme/api/issues/3"}
        fire(env, "transferred", gh_issue(8, "Moving"), changes={"new_issue": new_issue, "new_repository": {"id": 2}})
        link = WorkItemExternalLink.objects.get()
        assert link.entity.repository.full_name == "acme/api" and link.entity.number == 3

    def test_transfer_to_unknown_repo_unlinks(self, env, github):  # noqa: F811
        fire(env, "opened", gh_issue(9, "Leaving"))
        fire(env, "transferred", gh_issue(9, "Leaving"), changes={"new_issue": {}, "new_repository": {"id": 99}})
        assert not WorkItemExternalLink.objects.exists()
