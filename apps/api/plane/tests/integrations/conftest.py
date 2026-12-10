# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from plane.integrations.conf import GitHubAppCredentials

WEBHOOK_SECRET = "test-webhook-secret"


@pytest.fixture(scope="session")
def rsa_private_key_pem():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    public_pem = (
        key.public_key()
        .public_bytes(encoding=serialization.Encoding.PEM, format=serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )
    return pem, public_pem


@pytest.fixture
def github_credentials(rsa_private_key_pem):
    private_pem, _ = rsa_private_key_pem
    return GitHubAppCredentials(
        app_id="12345",
        slug="plane-test",
        client_id="Iv1.test",
        client_secret="client-secret",
        private_key=private_pem,
        webhook_secret=WEBHOOK_SECRET,
    )


class FakeRedis:
    """Dict-backed stand-in for the handful of redis calls the client makes."""

    def __init__(self):
        self.store = {}
        self.ttls = {}

    def get(self, key):
        return self.store.get(key)

    def set(self, key, value, ex=None):
        self.store[key] = value
        self.ttls[key] = ex
        return True

    def delete(self, key):
        self.store.pop(key, None)
        return 1


@pytest.fixture
def fake_redis(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr("plane.integrations.github.client._redis", lambda: fake)
    monkeypatch.setattr("plane.integrations.state._redis", lambda: fake)
    return fake


@pytest.fixture(autouse=True)
def no_opportunistic_prune():
    """Webhook ingress queues a retention prune at most hourly; keep it out of unrelated tests."""
    from unittest.mock import patch

    with patch("plane.integrations.webhooks.views.schedule_prune", return_value=False):
        yield
