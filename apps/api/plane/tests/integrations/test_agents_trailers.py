# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""AGENT_PLAN B4: `Plane:` / `Plane-Refs:` trailers, and regression tests that magic words still work."""

from unittest.mock import MagicMock, patch

import pytest

from plane.integrations.constants import EntityKind
from plane.integrations.linking.parser import MODE_LINEAR, MODE_PLANE, ReferenceParser
from plane.integrations.linking.trailers import parse_trailers
from plane.integrations.models import ExternalEntity, WorkItemExternalLink
from plane.integrations.preferences import update_settings

from .test_linking import github_client, linked_keys, pr_payload, run, setup  # noqa: F401 - fixtures


def links(result):
    return sorted(f"{key}:{ref.link_type}" for key, ref in result.by_key().items())


@pytest.mark.unit
class TestParseTrailers:
    def test_known_trailers_anywhere_in_order(self):
        text = (
            "Adds the thing.\n\nPlane: closes MCORE-61\nSome prose\nPlane-Refs: MCORE-12, MCORE-13\n\n"
            "More prose\n\nPlane-Agent: claude\nCo-authored-by: Bot <bot@plane.example.test>\nplane: refs MCORE-1"
        )
        assert parse_trailers(text) == {
            "plane": ["closes MCORE-61", "refs MCORE-1"],
            "plane-refs": ["MCORE-12, MCORE-13"],
            "plane-agent": ["claude"],
            "co-authored-by": ["Bot <bot@plane.example.test>"],
        }

    def test_other_keys_only_in_a_final_trailer_block(self):
        text = "Note: this is prose\n\nSigned-off-by: Octo <o@plane.example.test>\nReviewed-by: Cat"
        assert parse_trailers(text) == {
            "signed-off-by": ["Octo <o@plane.example.test>"],
            "reviewed-by": ["Cat"],
        }
        # A final paragraph with a non-trailer line isn't a trailer block.
        assert parse_trailers("Body\n\nReviewed-by: Cat\nnot a trailer") == {}

    def test_ignores_code_quotes_comments_and_linkback(self):
        text = (
            "```\nPlane: closes SBX-1\n```\n> Plane: closes SBX-2\n<!-- Plane: closes SBX-3 -->\n"
            "<!-- plane-linkback -->\nPlane: closes SBX-4\n<!-- /plane-linkback -->\n`Plane: closes SBX-5`"
        )
        assert parse_trailers(text) == {}

    def test_empty(self):
        assert parse_trailers("") == {}
        assert parse_trailers(None) == {}


@pytest.mark.unit
class TestTrailerLinking:
    parser = ReferenceParser(["SBX", "WEB"], mode=MODE_LINEAR)
    plane_parser = ReferenceParser(["SBX", "WEB"], mode=MODE_PLANE)

    def test_closing_verb_closes_and_refs_reference(self):
        for parser in (self.parser, self.plane_parser):
            result = parser.parse_pull_request(body="Plane: closes SBX-1\nPlane-Refs: SBX-2, web-3")
            assert links(result) == ["SBX-1:closes", "SBX-2:contributes", "WEB-3:contributes"]

    def test_plane_trailer_words(self):
        body = "Plane: fixes SBX-1, SBX-2\nPlane: refs SBX-3\nPlane: relates to SBX-4\nPlane: SBX-5"
        assert links(self.plane_parser.parse_pull_request(body=body)) == [
            "SBX-1:closes",
            "SBX-2:closes",
            "SBX-3:contributes",
            "SBX-4:relates",
            "SBX-5:contributes",
        ]

    def test_skip_and_new_and_urls(self):
        result = self.plane_parser.parse_pull_request(
            branch="sbx-1-x",
            body="Plane: skip SBX-1\nPlane: closes SBX-NEW\nPlane-Refs: https://plane.example.test/ws/browse/SBX-7/",
        )
        assert links(result) == ["SBX-7:contributes"]
        assert result.skipped == {"SBX-1"}
        assert ("SBX", "closes") in result.new_items

    def test_unknown_projects_do_not_link(self):
        assert links(self.parser.parse_pull_request(body="Plane: closes UTF-8\nPlane-Refs: ISO-9001")) == []

    def test_commit_trailers(self):
        message = "Implement login\n\nPlane: closes SBX-1\nPlane-Refs: SBX-2"
        assert links(self.parser.parse_commit(message)) == ["SBX-1:closes", "SBX-2:contributes"]
        assert links(self.plane_parser.parse_commit(message)) == ["SBX-1:closes", "SBX-2:contributes"]
        assert links(self.parser.parse_commit("Plane: SBX-3")) == ["SBX-3:contributes"]

    def test_trailer_in_code_block_does_not_link(self):
        assert links(self.parser.parse_pull_request(body="```\nPlane: closes SBX-1\n```")) == []


@pytest.mark.unit
class TestMagicWordRegression:
    """The existing conventions must behave exactly as before trailers existed."""

    parser = ReferenceParser(["SBX", "WEB"], mode=MODE_LINEAR)
    plane_parser = ReferenceParser(["SBX", "WEB"], mode=MODE_PLANE)

    @pytest.mark.parametrize(
        "kwargs, expected",
        [
            ({"branch": "ray/sbx-1-login"}, ["SBX-1:closes"]),
            ({"title": "SBX-2 login"}, ["SBX-2:closes"]),
            ({"title": "Refs SBX-2: login"}, ["SBX-2:contributes"]),
            ({"body": "Fixes SBX-1, SBX-2 and WEB-3"}, ["SBX-1:closes", "SBX-2:closes", "WEB-3:closes"]),
            ({"body": "refs SBX-3"}, ["SBX-3:contributes"]),
            ({"body": "part of SBX-3"}, ["SBX-3:contributes"]),
            ({"body": "relates to SBX-4"}, ["SBX-4:relates"]),
            ({"body": "mentions SBX-4 without a word"}, []),
            ({"branch": "sbx-1", "body": "skip SBX-1"}, []),
            ({"body": "> Fixes SBX-1\n`fixes SBX-2`"}, []),
        ],
    )
    def test_linear_mode(self, kwargs, expected):
        assert links(self.parser.parse_pull_request(**kwargs)) == expected

    @pytest.mark.parametrize(
        "kwargs, expected",
        [
            ({"title": "[SBX-1] login"}, ["SBX-1:closes"]),
            ({"title": "SBX-1 login"}, ["SBX-1:relates"]),
            ({"body": "Fixes SBX-2"}, ["SBX-2:relates"]),
            ({"body": "[SBX-2] and SBX-3"}, ["SBX-2:closes", "SBX-3:relates"]),
            ({"branch": "sbx-5-x"}, ["SBX-5:relates"]),
        ],
    )
    def test_plane_mode(self, kwargs, expected):
        assert links(self.plane_parser.parse_pull_request(**kwargs)) == expected

    def test_commit_magic_words(self):
        assert links(self.parser.parse_commit("Fixes SBX-1\n\nRefs SBX-2")) == ["SBX-1:closes", "SBX-2:contributes"]
        assert links(self.parser.parse_commit("SBX-1 without a word")) == []

    def test_magic_word_and_trailer_together_keep_strongest(self):
        result = self.parser.parse_pull_request(body="Fixes SBX-1\n\nPlane-Refs: SBX-1, SBX-2")
        assert links(result) == ["SBX-1:closes", "SBX-2:contributes"]


@pytest.mark.django_db
class TestTrailersThroughWebhooks:
    def test_pr_body_trailer_in_plane_mode(self, setup, github_client, workspace):  # noqa: F811
        update_settings(workspace.id, {"magic_word_mode": "plane"})
        with patch("plane.bgtasks.issue_activities_task.issue_activity.delay"):
            run(setup, "pull_request", pr_payload(body="Does things.\n\nPlane: closes SBX-1\nPlane-Refs: SBX-2"))
        assert linked_keys() == ["SBX-1:closes", "SBX-2:contributes"]

    def test_commit_trailer_links(self, setup, workspace):  # noqa: F811
        payload = {
            "ref": "refs/heads/feature",
            "commits": [
                {
                    "id": "c0ffee1234",
                    "message": "Implement it\n\nPlane: closes SBX-3",
                    "url": "https://github.com/acme/web/commit/c0ffee1234",
                    "author": {"name": "Octo", "username": "octo"},
                    "timestamp": "2026-12-10T10:00:00Z",
                    "distinct": True,
                }
            ],
            "repository": {"id": 1, "full_name": "acme/web", "default_branch": "main"},
            "installation": {"id": 77},
        }
        with (
            patch(
                "plane.integrations.github.commits.GitHubClient.for_installation",
                return_value=MagicMock(**{"post.return_value": {"id": 1}}),
            ),
            patch("plane.bgtasks.issue_activities_task.issue_activity.delay"),
        ):
            run(setup, "push", payload)
        link = WorkItemExternalLink.objects.get(entity__kind=EntityKind.COMMIT)
        assert (link.issue.sequence_id, link.link_type, link.source) == (3, "closes", "commit")
        assert ExternalEntity.objects.filter(kind=EntityKind.COMMIT).count() == 1
