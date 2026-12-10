# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Pure unit tests: signatures, config helpers, the event registry, backoff."""

import base64

import pytest

from plane.integrations.conf import _decode_private_key, api_base_url_for
from plane.integrations.constants import Provider
from plane.integrations.events import registry
from plane.integrations.github.signature import sign, verify_signature
from plane.integrations.tasks import MAX_BACKOFF, backoff_seconds


@pytest.mark.unit
class TestSignature:
    def test_valid_signature_verifies(self):
        body = b'{"zen":"Keep it logically awesome."}'
        assert verify_signature("s3cret", body, sign("s3cret", body))

    def test_wrong_secret_or_tampered_body_fails(self):
        body = b'{"a":1}'
        header = sign("s3cret", body)
        assert not verify_signature("other", body, header)
        assert not verify_signature("s3cret", b'{"a":2}', header)

    def test_empty_secret_or_header_never_verifies(self):
        assert not verify_signature("", b"x", sign("", b"x"))
        assert not verify_signature("s3cret", b"x", "")


@pytest.mark.unit
class TestConf:
    @pytest.mark.parametrize(
        "host,expected",
        [
            ("github.com", "https://api.github.com"),
            ("", "https://api.github.com"),
            ("acme.ghe.com", "https://api.acme.ghe.com"),
            ("git.example.internal", "https://git.example.internal/api/v3"),
        ],
    )
    def test_api_base_url(self, host, expected):
        assert api_base_url_for(host) == expected

    def test_private_key_accepts_raw_base64_and_escaped_newlines(self):
        pem = "-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----\n"
        assert _decode_private_key(pem) == pem
        assert _decode_private_key(base64.b64encode(pem.encode()).decode()) == pem
        assert _decode_private_key(pem.replace("\n", "\\n")) == pem
        assert _decode_private_key("") == ""


@pytest.mark.unit
class TestRegistry:
    @pytest.fixture(autouse=True)
    def isolated_registry(self):
        snapshot = registry._clear_registry_for_tests()
        yield
        registry._restore_registry_for_tests(snapshot)

    def _ctx(self, event, action=""):
        return registry.EventContext(
            delivery=None, provider="github", host="github.com", event=event, action=action, payload={}
        )

    def test_generic_and_specific_handlers_both_run(self):
        calls = []
        registry.on(Provider.GITHUB, "pull_request")(lambda ctx: calls.append("any"))
        registry.on(Provider.GITHUB, "pull_request", "opened")(lambda ctx: calls.append("opened"))

        assert registry.dispatch(self._ctx("pull_request", "opened"))
        assert calls == ["any", "opened"]

        calls.clear()
        assert registry.dispatch(self._ctx("pull_request", "closed"))
        assert calls == ["any"]

    def test_unhandled_event_returns_false(self):
        assert registry.dispatch(self._ctx("star", "created")) is False

    def test_registering_twice_runs_once(self):
        calls = []

        def handler(ctx):
            calls.append(1)

        registry.on("github", "push")(handler)
        registry.on(Provider.GITHUB, "push")(handler)
        registry.dispatch(self._ctx("push"))
        assert calls == [1]


@pytest.mark.unit
def test_backoff_grows_caps_and_respects_retry_after():
    assert backoff_seconds(1) == 30
    assert backoff_seconds(2) == 60
    assert backoff_seconds(3) == 120
    assert backoff_seconds(50) == MAX_BACKOFF
    assert backoff_seconds(1, retry_after=600) == 600
    assert backoff_seconds(1, retry_after=10 * MAX_BACKOFF) == MAX_BACKOFF
