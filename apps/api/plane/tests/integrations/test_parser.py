# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import pytest

from plane.integrations.linking.parser import CLOSES, CONTRIBUTES, RELATES, ReferenceParser

IDS = ["SBX", "WEB", "API2"]


def links(result):
    return {key: (ref.link_type, ref.source) for key, ref in result.by_key().items()}


@pytest.mark.unit
class TestLinearMode:
    parser = ReferenceParser(IDS)

    def test_branch_name_closes(self):
        result = self.parser.parse_pull_request(branch="ray/sbx-12-fix-login")
        assert links(result) == {"SBX-12": (CLOSES, "branch")}

    def test_branch_name_variants(self):
        assert set(links(self.parser.parse_pull_request(branch="SBX-1")).keys()) == {"SBX-1"}
        assert set(links(self.parser.parse_pull_request(branch="feature/WEB-7_and_sbx-8")).keys()) == {"WEB-7", "SBX-8"}
        assert links(self.parser.parse_pull_request(branch="release-2024-12")) == {}

    def test_title_id_closes(self):
        result = self.parser.parse_pull_request(title="SBX-3: Fix the login redirect")
        assert links(result) == {"SBX-3": (CLOSES, "title")}

    def test_title_with_non_closing_word_keeps_its_type(self):
        result = self.parser.parse_pull_request(title="Part of SBX-3: refactor")
        assert links(result) == {"SBX-3": (CONTRIBUTES, "title")}

    def test_closing_magic_words_and_lists(self):
        body = "This PR fixes SBX-2, sbx-3 and WEB-4.\n\nResolves: API2-10"
        assert links(self.parser.parse_pull_request(body=body)) == {
            "SBX-2": (CLOSES, "body"),
            "SBX-3": (CLOSES, "body"),
            "WEB-4": (CLOSES, "body"),
            "API2-10": (CLOSES, "body"),
        }

    @pytest.mark.parametrize(
        "word",
        ["close", "closes", "closed", "closing", "fix", "fixed", "fixing", "resolved", "completes", "implements"],
    )
    def test_every_closing_word(self, word):
        assert links(self.parser.parse_pull_request(body=f"{word} SBX-1")) == {"SBX-1": (CLOSES, "body")}

    @pytest.mark.parametrize("word", ["ref", "refs", "references", "part of", "contributes to", "toward", "towards"])
    def test_progress_words_contribute(self, word):
        assert links(self.parser.parse_pull_request(body=f"{word} SBX-1")) == {"SBX-1": (CONTRIBUTES, "body")}

    @pytest.mark.parametrize("word", ["relates to", "related to", "Relates  to"])
    def test_relation_words_relate(self, word):
        assert links(self.parser.parse_pull_request(body=f"{word} SBX-1")) == {"SBX-1": (RELATES, "body")}

    def test_bare_id_in_body_does_not_link(self):
        assert links(self.parser.parse_pull_request(body="Similar to SBX-9 but different")) == {}

    def test_unknown_project_keys_are_ignored(self):
        assert links(self.parser.parse_pull_request(title="Use UTF-8 everywhere", body="fixes ISO-9001")) == {}

    def test_work_item_urls(self):
        body = (
            "Fixes https://plane.example.test/acme/browse/SBX-42/ and refs https://plane.example.test/acme/browse/WEB-1"
        )
        assert links(self.parser.parse_pull_request(body=body)) == {
            "SBX-42": (CLOSES, "body"),
            "WEB-1": (CONTRIBUTES, "body"),
        }

    def test_skip_wins_over_branch_and_title(self):
        result = self.parser.parse_pull_request(branch="sbx-5-thing", title="SBX-5 and SBX-6", body="skip SBX-5")
        assert links(result) == {"SBX-6": (CLOSES, "title")}
        assert result.skipped == {"SBX-5"}

    def test_ignore_is_an_alias_for_skip(self):
        result = self.parser.parse_pull_request(title="SBX-5", body="Ignore sbx-5")
        assert links(result) == {} and result.skipped == {"SBX-5"}

    def test_strongest_link_type_wins(self):
        result = self.parser.parse_pull_request(branch="sbx-1-x", body="related to SBX-1")
        assert links(result) == {"SBX-1": (CLOSES, "branch")}

    def test_new_item_tokens(self):
        result = self.parser.parse_pull_request(body="Fixes SBX-NEW")
        assert result.new_items == [("SBX", CLOSES)] and links(result) == {}
        assert self.parser.parse_pull_request(title="WEB-NEW").new_items == [("WEB", CLOSES)]

    def test_code_quotes_and_linkback_are_ignored(self):
        body = (
            "> fixes SBX-1 (quoted reply)\n"
            "`fixes SBX-2`\n"
            "```\nfixes SBX-3\n```\n"
            "<!-- plane-linkback -->\nfixes SBX-4\n<!-- /plane-linkback -->\n"
            "fixes SBX-5"
        )
        assert links(self.parser.parse_pull_request(body=body)) == {"SBX-5": (CLOSES, "body")}

    def test_id_embedded_in_other_words_is_not_matched(self):
        assert links(self.parser.parse_pull_request(title="see foo/SBX-1 and xSBX-2 and SBX-3-beta")) == {}

    def test_commit_messages_need_magic_words(self):
        assert links(self.parser.parse_commit("SBX-1 tweak")) == {}
        assert links(self.parser.parse_commit("Tweak\n\nFixes SBX-1")) == {"SBX-1": (CLOSES, "commit")}


@pytest.mark.unit
class TestPlaneMode:
    parser = ReferenceParser(IDS, mode="plane")

    def test_bracketed_closes_and_bare_relates(self):
        result = self.parser.parse_pull_request(title="[SBX-1] Fix login", body="Also see SBX-2 and [WEB-3]")
        assert links(result) == {
            "SBX-1": (CLOSES, "title"),
            "SBX-2": (RELATES, "body"),
            "WEB-3": (CLOSES, "body"),
        }

    def test_branch_is_reference_only(self):
        assert links(self.parser.parse_pull_request(branch="sbx-4-x")) == {"SBX-4": (RELATES, "branch")}

    def test_magic_words_do_not_close_in_plane_mode(self):
        assert links(self.parser.parse_pull_request(body="fixes SBX-1")) == {"SBX-1": (RELATES, "body")}

    def test_skip_still_works(self):
        result = self.parser.parse_pull_request(title="[SBX-1]", body="skip SBX-1")
        assert links(result) == {}


@pytest.mark.unit
def test_unknown_mode_falls_back_to_linear():
    assert ReferenceParser(IDS, mode="nope").mode == "linear"
