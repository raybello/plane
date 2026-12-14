# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import pytest
from unittest.mock import patch
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from plane.db.models import Issue, Project, ProjectMember, State
from plane.integrations.agents.members import create_agent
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


# --- agent members (D1, D3, D4) ---


@pytest.fixture
def no_queue_task():
    """Work item saves in these tests must not reach the broker."""
    with patch("plane.integrations.agents.queue.reconcile_agent_assignments.apply_async"):
        yield


@pytest.fixture
def agent_env(workspace, create_user, settings, no_queue_task):
    """Two projects (CORE, OTH) with one open item each, and the agent Claude working in CORE."""
    settings.WEB_URL = "https://plane.example.test"
    project = Project.objects.create(name="Core", identifier="CORE", workspace=workspace, created_by=create_user)
    other = Project.objects.create(name="Other", identifier="OTH", workspace=workspace, created_by=create_user)
    for p in (project, other):
        ProjectMember.objects.create(project=p, member=create_user, role=20)
    todo = State.objects.create(name="Todo", project=project, group="unstarted")
    done = State.objects.create(name="Done", project=project, group="completed")
    other_todo = State.objects.create(name="Todo", project=other, group="unstarted")
    issue = Issue.objects.create(name="Build the thing", project=project, state=todo)
    other_issue = Issue.objects.create(name="Elsewhere", project=other, state=other_todo)
    agent = create_agent(
        workspace, name="Claude", github_logins=["Claude[bot]", "@claude-agent"], owner=create_user, projects=[project]
    )
    return {
        "workspace": workspace,
        "user": create_user,
        "project": project,
        "other_project": other,
        "todo": todo,
        "done": done,
        "issue": issue,
        "other_issue": other_issue,
        "agent": agent,
    }


@pytest.fixture
def fresh_api_throttle():
    """Start with an empty cache so the per-API-key rate limit (ApiKeyRateThrottle) doesn't carry request history
    over from earlier tests that used the same key; long runs otherwise get 429s."""
    from django.core.cache import cache

    cache.clear()
    yield
