# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import time
from datetime import datetime, timedelta, timezone

import jwt
import pytest
import requests

from plane.integrations.conf import GitHubAppCredentials
from plane.integrations.github.client import GitHubClient, build_app_jwt, raise_for_response
from plane.integrations.github.errors import (
    GitHubAuthError,
    GitHubNotConfigured,
    GitHubNotFound,
    GitHubRateLimited,
    GitHubRequestError,
    GitHubServerError,
)


def make_response(status=200, json_body=None, headers=None, url="https://api.github.com/x"):
    response = requests.Response()
    response.status_code = status
    response.url = url
    response.headers.update(headers or {})
    if json_body is not None:
        import json

        response._content = json.dumps(json_body).encode()
        response.headers.setdefault("Content-Type", "application/json")
    else:
        response._content = b""
    return response


class FakeSession:
    """Records requests and replays queued responses."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def _next(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, **kwargs})
        return self.responses.pop(0)

    def request(self, method, url, **kwargs):
        return self._next(method, url, **kwargs)

    def post(self, url, **kwargs):
        return self._next("POST", url, **kwargs)


def token_response(token="ghs_installation", minutes=60):
    expires = (datetime.now(timezone.utc) + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return make_response(201, {"token": token, "expires_at": expires})


@pytest.mark.unit
class TestAppJwt:
    def test_jwt_is_rs256_signed_with_app_id_issuer(self, github_credentials, rsa_private_key_pem):
        _, public_pem = rsa_private_key_pem
        now = int(time.time())
        token = build_app_jwt(github_credentials, now=now)
        claims = jwt.decode(token, public_pem, algorithms=["RS256"])
        assert claims["iss"] == "12345"
        assert claims["iat"] == now - 60
        assert claims["exp"] - claims["iat"] <= 600

    def test_missing_credentials_raise_not_configured(self):
        empty = GitHubAppCredentials("", "", "", "", "", "")
        with pytest.raises(GitHubNotConfigured):
            build_app_jwt(empty)

    def test_invalid_key_raises_not_configured(self, github_credentials):
        bad = GitHubAppCredentials(**{**github_credentials.__dict__, "private_key": "not a key"})
        with pytest.raises(GitHubNotConfigured):
            build_app_jwt(bad)


@pytest.mark.unit
class TestRaiseForResponse:
    def test_success_passes(self):
        raise_for_response(make_response(200, {}))

    def test_primary_rate_limit_uses_reset_header(self):
        reset = int(time.time()) + 120
        response = make_response(
            403, {"message": "API rate limit exceeded"}, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(reset)}
        )
        with pytest.raises(GitHubRateLimited) as info:
            raise_for_response(response)
        assert 100 < info.value.retry_after <= 120
        assert info.value.retryable

    def test_secondary_rate_limit_uses_retry_after(self):
        with pytest.raises(GitHubRateLimited) as info:
            raise_for_response(make_response(403, {"message": "secondary"}, {"Retry-After": "42"}))
        assert info.value.retry_after == 42

    @pytest.mark.parametrize(
        "status,error",
        [
            (401, GitHubAuthError),
            (404, GitHubNotFound),
            (422, GitHubRequestError),
            (403, GitHubRequestError),
            (502, GitHubServerError),
        ],
    )
    def test_status_mapping(self, status, error):
        with pytest.raises(error):
            raise_for_response(make_response(status, {"message": "nope"}))

    def test_only_rate_limits_and_server_errors_are_retryable(self):
        assert GitHubServerError("x").retryable
        assert not GitHubRequestError("x").retryable
        assert not GitHubAuthError("x").retryable


@pytest.mark.unit
class TestInstallationClient:
    def test_installation_token_is_fetched_once_and_cached(self, github_credentials, fake_redis):
        session = FakeSession([token_response("ghs_1"), make_response(200, {"ok": 1}), make_response(200, {"ok": 2})])
        client = GitHubClient.for_installation(7, credentials=github_credentials, session=session)

        assert client.get("/repos/o/r") == {"ok": 1}
        assert client.get("/repos/o/r") == {"ok": 2}

        token_calls = [c for c in session.calls if c["url"].endswith("/app/installations/7/access_tokens")]
        assert len(token_calls) == 1
        assert token_calls[0]["headers"]["Authorization"].startswith("Bearer ey")  # app JWT
        assert session.calls[1]["headers"]["Authorization"] == "Bearer ghs_1"
        key = "integrations:github:github.com:installation:7:token"
        assert fake_redis.store[key] == "ghs_1"
        assert 0 < fake_redis.ttls[key] <= 3600 - 60

    def test_revoked_token_is_refreshed_once_on_401(self, github_credentials, fake_redis):
        fake_redis.set("integrations:github:github.com:installation:7:token", "ghs_stale")
        session = FakeSession(
            [
                make_response(401, {"message": "Bad credentials"}),
                token_response("ghs_new"),
                make_response(200, {"ok": 1}),
            ]
        )
        client = GitHubClient.for_installation(7, credentials=github_credentials, session=session)

        assert client.get("/repos/o/r") == {"ok": 1}
        assert session.calls[0]["headers"]["Authorization"] == "Bearer ghs_stale"
        assert session.calls[2]["headers"]["Authorization"] == "Bearer ghs_new"

    def test_app_endpoints_use_the_app_jwt(self, github_credentials, fake_redis):
        session = FakeSession([make_response(200, {"id": 7})])
        client = GitHubClient.for_installation(7, credentials=github_credentials, session=session)
        assert client.get_installation() == {"id": 7}
        assert session.calls[0]["url"] == "https://api.github.com/app/installations/7"
        assert session.calls[0]["headers"]["Authorization"].startswith("Bearer ey")

    def test_network_errors_are_retryable(self, github_credentials):
        class BrokenSession(FakeSession):
            def request(self, method, url, **kwargs):
                raise requests.ConnectionError("boom")

        client = GitHubClient.for_user_token("gho_user", credentials=github_credentials, session=BrokenSession([]))
        with pytest.raises(GitHubServerError) as info:
            client.get("/user")
        assert info.value.retryable

    def test_paginate_follows_link_header(self, github_credentials):
        page1 = make_response(
            200,
            {"repositories": [{"id": 1}, {"id": 2}]},
            {"Link": '<https://api.github.com/installation/repositories?page=2&per_page=100>; rel="next"'},
        )
        page2 = make_response(200, {"repositories": [{"id": 3}]})
        session = FakeSession([page1, page2])
        client = GitHubClient.for_user_token("t", credentials=github_credentials, session=session)

        ids = [r["id"] for r in client.paginate("/installation/repositories", item_key="repositories")]
        assert ids == [1, 2, 3]
        assert session.calls[0]["params"] == {"per_page": 100}
        assert session.calls[1]["url"].endswith("page=2&per_page=100")
        assert session.calls[1]["params"] is None

    def test_enterprise_server_base_url(self, github_credentials):
        ghes = GitHubAppCredentials(**{**github_credentials.__dict__, "host": "git.example.internal"})
        session = FakeSession([make_response(200, {"login": "me"})])
        client = GitHubClient.for_user_token("t", credentials=ghes, session=session)
        client.get("/user")
        assert session.calls[0]["url"] == "https://git.example.internal/api/v3/user"
