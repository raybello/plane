# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""C2: preview deployments on pull requests."""

from datetime import timedelta

import pytest
from django.utils import timezone

from plane.integrations.github.previews import active_previews, bot_previews, custom_previews, provider_for
from plane.integrations.models import ExternalEntity

from .test_linking import pr_payload
from .test_pr_automation import at, env, fire, github_client, quiet  # noqa: F401


@pytest.mark.unit
class TestParsing:
    def test_provider_detection(self):
        assert provider_for("https://my-app-git-feat-acme.vercel.app") == "vercel"
        assert provider_for("https://deploy-preview-12--site.netlify.app") == "netlify"
        assert provider_for("https://abc123.site.pages.dev") == "cloudflare"
        assert provider_for("https://pr-12.d1abc.amplifyapp.com") == "amplify"
        assert provider_for(login="vercel[bot]") == "vercel"
        assert provider_for("https://example.com") is None

    def test_custom_links_must_end_in_preview(self):
        body = (
            "[Storybook Preview](https://sb.example.com/12) [docs](https://docs.example.com) [preview](https://x.test)"
        )
        assert [p["name"] for p in custom_previews(body)] == ["Storybook Preview", "preview"]

    def test_bot_comment_takes_the_preview_url_not_the_dashboard(self):
        body = (
            "| Name | Status | Preview |\n|---|---|---|\n"
            "| web | ✅ Ready ([Inspect](https://vercel.com/acme/web/abc)) | "
            "[Visit Preview](https://web-git-feat-acme.vercel.app) |"
        )
        assert bot_previews(body, "vercel[bot]") == [
            {"name": "Vercel preview", "url": "https://web-git-feat-acme.vercel.app", "provider": "vercel"}
        ]
        assert bot_previews(body, "someone") == []


@pytest.mark.django_db
class TestPreviewEvents:
    def comment(self, env, body, login, user_type="User"):  # noqa: F811
        fire(
            env,
            "issue_comment",
            {
                "action": "created",
                "issue": {"number": 12, "pull_request": {"url": "x"}},
                "comment": {"id": 1, "body": body, "user": {"login": login, "type": user_type}},
                "repository": {"id": 1},
            },
        )

    def test_description_previews_follow_edits(self, env, github_client):  # noqa: F811
        fire(env, "pull_request", pr_payload(body="[Docs Preview](https://docs.example/pr-12)", updated_at=at()))
        assert [p["url"] for p in active_previews(ExternalEntity.objects.get())] == ["https://docs.example/pr-12"]
        fire(env, "pull_request", pr_payload("edited", body="no more previews", updated_at=at()))
        assert active_previews(ExternalEntity.objects.get()) == []

    def test_bot_and_author_comments(self, env, github_client):  # noqa: F811
        fire(env, "pull_request", pr_payload(updated_at=at()))
        self.comment(env, "Deploy Preview ready! https://deploy-preview-12--site.netlify.app", "netlify[bot]", "Bot")
        self.comment(env, "[QA Preview](https://qa.example/12)", "octo")  # the PR author
        self.comment(env, "[Evil Preview](https://evil.example)", "stranger")  # ignored
        names = {p["name"] for p in active_previews(ExternalEntity.objects.get())}
        assert names == {"Netlify preview", "QA Preview"}

    def test_deployment_status(self, env, github_client):  # noqa: F811
        fire(env, "pull_request", pr_payload(updated_at=at()))
        fire(
            env,
            "deployment_status",
            {
                "action": "created",
                "deployment": {
                    "sha": "abc123",
                    "ref": "feature",
                    "environment": "Preview",
                    "creator": {"login": "vercel[bot]"},
                },
                "deployment_status": {"state": "success", "environment_url": "https://web-feat.vercel.app"},
                "repository": {"id": 1},
            },
        )
        preview = active_previews(ExternalEntity.objects.get())[0]
        assert (preview["name"], preview["provider"]) == ("Vercel preview", "vercel")

    def test_previews_expire_after_30_days(self, env, github_client):  # noqa: F811
        fire(env, "pull_request", pr_payload(body="[Docs Preview](https://docs.example)", updated_at=at()))
        entity = ExternalEntity.objects.get()
        entity.external_updated_at = timezone.now() - timedelta(days=31)
        assert active_previews(entity) == []
