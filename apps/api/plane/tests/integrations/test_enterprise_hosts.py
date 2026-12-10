# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""I1: Enterprise hosts — GitHub.com, GitHub Enterprise Cloud (*.ghe.com), and GitHub Enterprise Server (GHES)."""

import json
import uuid
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import pytest
from django.utils import timezone

from plane.db.models import Issue, Project, ProjectMember, State
from plane.integrations.bot import get_or_create_github_bot
from plane.integrations.conf import ensure_provider, get_github_app_credentials
from plane.integrations.constants import (
    DeliveryStatus,
    EntityKind,
    LinkType,
    PREvent,
    Provider,
    SyncDirection,
    SyncTrigger,
)
from plane.integrations.events import registry
from plane.integrations.github import app_setup, issue_sync, oauth
from plane.integrations.github.client import GitHubClient
from plane.integrations.github.hosts import (
    EDITION_GHE_CLOUD,
    EDITION_GHES,
    EDITION_GITHUB_COM,
    api_base_url_for,
    app_html_url_for,
    branch_url_for,
    commit_url_for,
    install_url_for,
    issue_url_for,
    manifest_post_url_for,
    normalize_host,
    parse_github_host,
    pr_url_for,
    repo_url_for,
    user_profile_url_for,
    validate_api_base_url,
    web_base_url_for,
)
from plane.integrations.github.signature import sign
from plane.integrations.models import (
    ExternalEntity,
    IntegrationInstallation,
    IntegrationProvider,
    IntegrationRepoProjectMapping,
    IntegrationRepository,
    IntegrationUserAccount,
    PRAutomationRule,
    WebhookDelivery,
    WorkItemExternalLink,
)
from plane.integrations.tasks import process_webhook_delivery
from plane.license.models import Instance, InstanceAdmin

BASE = "https://plane.example.test"


@pytest.fixture(autouse=True)
def web_url(settings):
    settings.WEB_URL = BASE


@pytest.fixture
def instance_admin(db, create_user):
    instance = Instance.objects.create(
        instance_name="Test",
        instance_id=str(uuid.uuid4()),
        current_version="1.0.0",
        domain=BASE,
        last_checked_at=timezone.now(),
        is_setup_done=True,
    )
    InstanceAdmin.objects.create(user=create_user, instance=instance, role=20)
    return create_user


@pytest.fixture
def private_key_pem(rsa_private_key_pem):
    pem, _ = rsa_private_key_pem
    return pem


def _http_response(status_code=200, json_body=None, text="", headers=None):
    response = MagicMock()
    response.status_code = status_code
    response.headers = headers or {}
    response.links = {}
    if json_body is not None:
        response.json.return_value = json_body
        response.content = json.dumps(json_body).encode()
        response.text = json.dumps(json_body)
    else:
        response.text = text
        response.content = text.encode()
        response.json.side_effect = ValueError("not json")
    return response


# --- 1. Host & URL normalization and validation -----------------------------------------


class TestHostNormalization:
    @pytest.mark.parametrize("raw", ["", "github.com", "https://github.com", "HTTPS://GITHUB.COM/"])
    def test_github_dot_com(self, raw):
        info = parse_github_host(raw)
        assert info.host == "github.com"
        assert info.edition == EDITION_GITHUB_COM
        assert info.provider == Provider.GITHUB
        assert info.web_base_url == "https://github.com"
        assert info.api_base_url == "https://api.github.com"
        assert info.edition_label == "GitHub.com"

    @pytest.mark.parametrize("raw", ["acme.ghe.com", "https://acme.ghe.com", "HTTPS://ACME.GHE.COM/"])
    def test_ghe_cloud(self, raw):
        info = parse_github_host(raw)
        assert info.host == "acme.ghe.com"
        assert info.edition == EDITION_GHE_CLOUD
        assert info.provider == Provider.GITHUB_ENTERPRISE
        assert info.web_base_url == "https://acme.ghe.com"
        assert info.api_base_url == "https://api.acme.ghe.com"
        assert info.edition_label == "GitHub Enterprise Cloud"

    def test_ghes_default_and_custom_port_and_explicit_api(self):
        standard = parse_github_host("github.corp.example")
        assert standard.host == "github.corp.example"
        assert standard.edition == EDITION_GHES
        assert standard.provider == Provider.GITHUB_ENTERPRISE
        assert standard.web_base_url == "https://github.corp.example"
        assert standard.api_base_url == "https://github.corp.example/api/v3"

        with_port = parse_github_host("https://github.corp.example:8443/")
        assert with_port.host == "github.corp.example:8443"
        assert with_port.web_base_url == "https://github.corp.example:8443"
        assert with_port.api_base_url == "https://github.corp.example:8443/api/v3"

        with_override = parse_github_host(
            "https://github.corp.example:8443", "https://api-proxy.corp.example/gh/api/v3/"
        )
        assert with_override.host == "github.corp.example:8443"
        assert with_override.api_base_url == "https://api-proxy.corp.example/gh/api/v3"

    @pytest.mark.parametrize(
        "raw,expected_host,expected_web,expected_api",
        [
            ("http://localhost:8080", "localhost:8080", "http://localhost:8080", "http://localhost:8080/api/v3"),
            ("http://127.0.0.1:9000/", "127.0.0.1:9000", "http://127.0.0.1:9000", "http://127.0.0.1:9000/api/v3"),
            (
                "http://ghes.example.test",
                "ghes.example.test",
                "http://ghes.example.test",
                "http://ghes.example.test/api/v3",
            ),
        ],
    )
    def test_local_http_allowed(self, raw, expected_host, expected_web, expected_api):
        info = parse_github_host(raw)
        assert info.host == expected_host
        assert info.web_base_url == expected_web
        assert info.api_base_url == expected_api
        assert info.provider == Provider.GITHUB_ENTERPRISE

    @pytest.mark.parametrize(
        "bad_host",
        [
            "ghe.com",
            ".ghe.com",
            "http://github.corp.example",
            "ftp://github.corp.example",
            "javascript:alert(1)",
            "file:///etc/passwd",
            "https://user:pass@github.corp.example",
            "https://github.corp.example/api/v3",
            "https://github.corp.example?foo=bar",
            "https://github.corp.example#frag",
            "https://github.corp.example:99999",
            "bad host.example",
            "notadomain",
            "foo..bar.example",
        ],
    )
    def test_invalid_hosts_rejected(self, bad_host):
        with pytest.raises(ValueError):
            parse_github_host(bad_host)

    @pytest.mark.parametrize(
        "bad_api",
        [
            "github.corp.example/api/v3",
            "http://github.corp.example/api/v3",
            "ftp://github.corp.example/api/v3",
            "https://user:pass@github.corp.example/api/v3",
            "https://github.corp.example/api/v3?token=1",
            "https://github.corp.example/api/v3#frag",
        ],
    )
    def test_invalid_api_base_urls_rejected(self, bad_api):
        with pytest.raises(ValueError):
            validate_api_base_url(bad_api)

    def test_shared_url_builders_across_editions(self):
        assert app_html_url_for("github.com", "plane") == "https://github.com/apps/plane"
        assert app_html_url_for("acme.ghe.com", "plane") == "https://acme.ghe.com/apps/plane"
        assert (
            app_html_url_for("github.corp.example:8443", "plane")
            == "https://github.corp.example:8443/github-apps/plane"
        )

        assert (
            install_url_for("acme.ghe.com", "plane", "st")
            == "https://acme.ghe.com/apps/plane/installations/new?state=st"
        )
        assert (
            install_url_for("github.corp.example", "plane", "st")
            == "https://github.corp.example/github-apps/plane/installations/new?state=st"
        )
        assert manifest_post_url_for("acme.ghe.com", None, "st") == "https://acme.ghe.com/settings/apps/new?state=st"
        assert (
            manifest_post_url_for("github.corp.example", "corp", "st")
            == "https://github.corp.example/organizations/corp/settings/apps/new?state=st"
        )
        assert user_profile_url_for("github.corp.example", "@octo") == "https://github.corp.example/octo"
        assert repo_url_for("acme.ghe.com", "acme/web") == "https://acme.ghe.com/acme/web"
        assert pr_url_for("github.corp.example", "corp/app", 7) == "https://github.corp.example/corp/app/pull/7"
        assert issue_url_for("github.corp.example", "corp/app", 8) == "https://github.corp.example/corp/app/issues/8"
        assert (
            commit_url_for("github.corp.example", "corp/app", "abc123")
            == "https://github.corp.example/corp/app/commit/abc123"
        )
        assert (
            branch_url_for("github.corp.example", "corp/app", "feat/x")
            == "https://github.corp.example/corp/app/tree/feat/x"
        )
        assert normalize_host("https://ACME.GHE.COM/") == "acme.ghe.com"
        assert web_base_url_for("acme.ghe.com") == "https://acme.ghe.com"
        assert api_base_url_for("acme.ghe.com") == "https://api.acme.ghe.com"


# --- 2. Manifest flow & manual configuration with IntegrationProvider -------------------


@pytest.mark.django_db
class TestAdminEnterpriseSetup:
    def test_manifest_flow_for_ghe_cloud(self, session_client, instance_admin, private_key_pem, fake_redis):
        start = session_client.post(
            "/api/integrations/github/app/manifest/",
            {"name": "Plane GHE", "host": "https://acme.ghe.com/", "organization": "acme-org"},
            format="json",
        )
        assert start.status_code == 200
        body = start.json()
        assert body["post_url"].startswith("https://acme.ghe.com/organizations/acme-org/settings/apps/new?state=")

        conversion = {
            "id": 9001,
            "slug": "plane-ghe",
            "client_id": "Iv1.ghe",
            "client_secret": "ghe-secret",
            "webhook_secret": "ghe-wh-secret",
            "pem": private_key_pem,
            "html_url": "https://acme.ghe.com/apps/plane-ghe",
            "owner": {"login": "acme-org"},
        }
        with patch("plane.integrations.github.app_setup.requests.post") as post:
            post.return_value = _http_response(201, conversion)
            done = session_client.get(
                "/api/integrations/github/app/manifest/callback/",
                {"code": "ghe-code", "state": body["state"]},
            )
        assert done.status_code == 302 and "created=1" in done["Location"]
        assert post.call_args.args[0] == "https://api.acme.ghe.com/app-manifests/ghe-code/conversions"

        provider = IntegrationProvider.objects.get(host="acme.ghe.com")
        assert provider.provider == Provider.GITHUB_ENTERPRISE
        assert provider.web_base_url == "https://acme.ghe.com"
        assert provider.api_base_url == "https://api.acme.ghe.com"

        status_resp = session_client.get("/api/integrations/github/app/").json()
        assert status_resp["host"] == "acme.ghe.com"
        assert status_resp["provider"] == Provider.GITHUB_ENTERPRISE
        assert status_resp["edition"] == EDITION_GHE_CLOUD
        assert status_resp["edition_label"] == "GitHub Enterprise Cloud"
        assert status_resp["api_base_url"] == "https://api.acme.ghe.com"

    def test_manifest_flow_for_ghes_with_custom_api_base_url(
        self, session_client, instance_admin, private_key_pem, fake_redis
    ):
        start = session_client.post(
            "/api/integrations/github/app/manifest/",
            {
                "name": "Plane GHES",
                "host": "https://github.corp.example:8443/",
                "api_base_url": "https://api-proxy.corp.example/gh/api/v3/",
            },
            format="json",
        )
        assert start.status_code == 200
        body = start.json()
        assert body["post_url"].startswith("https://github.corp.example:8443/settings/apps/new?state=")

        conversion = {
            "id": 9002,
            "slug": "plane-ghes",
            "client_id": "Iv1.ghes",
            "client_secret": "ghes-secret",
            "webhook_secret": "ghes-wh-secret",
            "pem": private_key_pem,
            "html_url": "https://github.corp.example:8443/github-apps/plane-ghes",
            "owner": {"login": "corp"},
        }
        with patch("plane.integrations.github.app_setup.requests.post") as post:
            post.return_value = _http_response(201, conversion)
            done = session_client.get(
                "/api/integrations/github/app/manifest/callback/",
                {"code": "ghes-code", "state": body["state"]},
            )
        assert done.status_code == 302 and "created=1" in done["Location"]
        assert post.call_args.args[0] == "https://api-proxy.corp.example/gh/api/v3/app-manifests/ghes-code/conversions"

        provider = IntegrationProvider.objects.get(host="github.corp.example:8443")
        assert provider.provider == Provider.GITHUB_ENTERPRISE
        assert provider.web_base_url == "https://github.corp.example:8443"
        assert provider.api_base_url == "https://api-proxy.corp.example/gh/api/v3"

        status_resp = session_client.get("/api/integrations/github/app/").json()
        assert status_resp["edition"] == EDITION_GHES
        assert status_resp["has_custom_api_base_url"] is True
        assert status_resp["api_base_url"] == "https://api-proxy.corp.example/gh/api/v3"

    def test_manual_setup_creates_provider_and_rejects_invalid_hosts(
        self, session_client, instance_admin, private_key_pem
    ):
        bad = session_client.put(
            "/api/integrations/github/app/",
            {
                "app_id": "10",
                "slug": "plane",
                "client_id": "Iv1.x",
                "client_secret": "s",
                "webhook_secret": "w",
                "private_key": private_key_pem,
                "host": "http://github.corp.example",
            },
            format="json",
        )
        assert bad.status_code == 400

        ok = session_client.put(
            "/api/integrations/github/app/",
            {
                "app_id": "10",
                "slug": "plane-corp",
                "client_id": "Iv1.corp",
                "client_secret": "s",
                "webhook_secret": "w",
                "private_key": private_key_pem,
                "host": "https://github.corp.example/",
                "api_base_url": "https://github.corp.example/custom/api/v3",
            },
            format="json",
        )
        assert ok.status_code == 200
        body = ok.json()
        assert body["host"] == "github.corp.example"
        assert body["html_url"] == "https://github.corp.example/github-apps/plane-corp"
        assert body["api_base_url"] == "https://github.corp.example/custom/api/v3"
        assert body["edition"] == EDITION_GHES

        provider = IntegrationProvider.objects.get(host="github.corp.example")
        assert provider.api_base_url == "https://github.corp.example/custom/api/v3"
        assert provider.provider == Provider.GITHUB_ENTERPRISE


# --- 3. OAuth, install URLs, and per-installation GitHubClient --------------------------


@pytest.mark.django_db
class TestEnterpriseOAuthInstallAndClient:
    def test_oauth_and_install_urls_use_enterprise_host(
        self, session_client, workspace, create_user, private_key_pem, fake_redis
    ):
        app_setup.save_configuration(
            {
                "GITHUB_APP_ID": "20",
                "GITHUB_APP_SLUG": "plane-corp",
                "GITHUB_APP_CLIENT_ID": "Iv1.corp",
                "GITHUB_APP_CLIENT_SECRET": "corp-secret",
                "GITHUB_APP_PRIVATE_KEY": private_key_pem,
                "GITHUB_APP_WEBHOOK_SECRET": "corp-wh",
                "GITHUB_APP_HOST": "github.corp.example:8443",
                "GITHUB_APP_API_BASE_URL": "https://api-proxy.corp.example/api/v3",
            }
        )
        ensure_provider("github.corp.example:8443", "https://api-proxy.corp.example/api/v3")
        app_setup.set_enabled(True)

        install = session_client.post(f"/api/integrations/workspaces/{workspace.slug}/github/install/")
        assert install.status_code == 200
        assert install.json()["url"].startswith(
            "https://github.corp.example:8443/github-apps/plane-corp/installations/new?state="
        )

        connect = session_client.post("/api/integrations/users/me/github/connect/", {}, format="json")
        assert connect.status_code == 200
        auth_url = urlparse(connect.json()["url"])
        assert f"{auth_url.scheme}://{auth_url.netloc}{auth_url.path}" == (
            "https://github.corp.example:8443/login/oauth/authorize"
        )
        assert parse_qs(auth_url.query)["client_id"] == ["Iv1.corp"]

        credentials = get_github_app_credentials()
        with patch("plane.integrations.github.oauth.requests.post") as post:
            post.return_value = _http_response(200, {"access_token": "ghu_ent"})
            token = oauth.exchange_code("code-1", credentials)
        assert token["access_token"] == "ghu_ent"
        assert post.call_args.args[0] == "https://github.corp.example:8443/login/oauth/access_token"

        account = IntegrationUserAccount.objects.create(
            user=create_user,
            provider=Provider.GITHUB_ENTERPRISE,
            host="github.corp.example:8443",
            external_user_id=55,
            login="octo",
            access_token=oauth.encrypt_secret("ghu_ent"),
        )
        with patch("plane.integrations.github.oauth.requests.delete") as delete:
            delete.return_value = _http_response(204)
            oauth.revoke_user_grant(account)
        assert delete.call_args.args[0] == "https://api-proxy.corp.example/api/v3/applications/Iv1.corp/grant"

    def test_client_resolves_per_installation_provider_base_url(self, session_client, workspace, private_key_pem):
        # Instance default is github.com, but the installations belong to GHE.com and GHES.
        app_setup.save_configuration(
            {
                "GITHUB_APP_ID": "30",
                "GITHUB_APP_SLUG": "plane",
                "GITHUB_APP_CLIENT_ID": "Iv1.default",
                "GITHUB_APP_CLIENT_SECRET": "sec",
                "GITHUB_APP_PRIVATE_KEY": private_key_pem,
                "GITHUB_APP_WEBHOOK_SECRET": "wh",
                "GITHUB_APP_HOST": "github.com",
            }
        )
        app_setup.set_enabled(True)
        ghe_provider = ensure_provider("acme.ghe.com")
        ghes_provider = ensure_provider("github.corp.example:8443", "https://api-proxy.corp.example/gh/api/v3")

        ghe_install = IntegrationInstallation.objects.create(
            workspace=workspace,
            provider=Provider.GITHUB_ENTERPRISE,
            provider_record=ghe_provider,
            host="acme.ghe.com",
            external_installation_id=101,
            account_id=1001,
            account_login="acme",
        )
        ghes_install = IntegrationInstallation.objects.create(
            workspace=workspace,
            provider=Provider.GITHUB_ENTERPRISE,
            provider_record=ghes_provider,
            host="github.corp.example:8443",
            external_installation_id=102,
            account_id=1002,
            account_login="corp",
        )

        ghe_client = GitHubClient.for_installation(ghe_install)
        ghes_client = GitHubClient.for_installation(ghes_install)
        assert ghe_client.base_url == "https://api.acme.ghe.com"
        assert ghes_client.base_url == "https://api-proxy.corp.example/gh/api/v3"
        assert ghes_install.resolved_web_base_url == "https://github.corp.example:8443"
        assert ghes_install.resolved_api_base_url == "https://api-proxy.corp.example/gh/api/v3"

        ws_resp = session_client.get(f"/api/integrations/workspaces/{workspace.slug}/github/").json()
        assert ws_resp["app"]["edition"] == EDITION_GITHUB_COM
        assert ws_resp["app"]["edition_label"] == "GitHub.com"
        by_login = {item["account_login"]: item for item in ws_resp["installations"]}
        assert by_login["acme"]["edition"] == EDITION_GHE_CLOUD
        assert by_login["acme"]["api_base_url"] == "https://api.acme.ghe.com"
        assert by_login["corp"]["edition"] == EDITION_GHES
        assert by_login["corp"]["api_base_url"] == "https://api-proxy.corp.example/gh/api/v3"
        assert by_login["corp"]["settings_url"].startswith("https://github.corp.example:8443/")


# --- 4. Event registry parity + full feature matrix on enterprise hosts -----------------


def test_every_github_handler_is_registered_for_github_enterprise():
    import plane.integrations.github.handlers  # noqa: F401 - ensure all modules are loaded

    github_keys = {
        (event, action): list(fns)
        for (prov, event, action), fns in registry._REGISTRY.items()
        if prov == Provider.GITHUB
    }
    assert github_keys, "Expected GitHub handlers to be registered"
    for (event, action), fns in github_keys.items():
        ent_fns = registry._REGISTRY.get((str(Provider.GITHUB_ENTERPRISE), event, action), [])
        for fn in fns:
            assert fn in ent_fns, f"Handler {fn.__qualname__} for ({event}, {action}) missing for GITHUB_ENTERPRISE"


@pytest.mark.django_db
class TestEnterpriseFeatureParityMatrix:
    def _configure_app(self, host, private_key_pem, secret="ent-webhook-secret", api_base_url=""):
        app_setup.save_configuration(
            {
                "GITHUB_APP_ID": "50",
                "GITHUB_APP_SLUG": "plane-ent",
                "GITHUB_APP_CLIENT_ID": "Iv1.ent",
                "GITHUB_APP_CLIENT_SECRET": "ent-client-secret",
                "GITHUB_APP_PRIVATE_KEY": private_key_pem,
                "GITHUB_APP_WEBHOOK_SECRET": secret,
                "GITHUB_APP_HOST": host,
                "GITHUB_APP_API_BASE_URL": api_base_url,
            }
        )
        app_setup.set_enabled(True)
        return ensure_provider(host, api_base_url or None)

    def _post_enterprise_webhook(self, client, *, host, event, payload, delivery_id, secret="ent-webhook-secret"):
        body = json.dumps(payload).encode()
        return client.post(
            "/api/integrations/github/webhook/",
            data=body,
            content_type="application/json",
            HTTP_X_GITHUB_EVENT=event,
            HTTP_X_GITHUB_DELIVERY=delivery_id,
            HTTP_X_GITHUB_ENTERPRISE_HOST=host,
            HTTP_X_HUB_SIGNATURE_256=sign(secret, body),
        )

    def test_pr3_linking_and_linkback_on_ghes_via_webhook(
        self, client, workspace, create_user, private_key_pem, fake_redis
    ):
        """PR-3 parity on GHES: webhook ingestion, HMAC, PR linking, and linkback hitting GHES api_base_url."""
        host = "github.corp.example:8443"
        custom_api = "https://api-proxy.corp.example/gh/api/v3"
        provider = self._configure_app(host, private_key_pem, api_base_url=custom_api)

        project = Project.objects.create(name="Core", identifier="COR", workspace=workspace, created_by=create_user)
        ProjectMember.objects.create(project=project, member=create_user, role=20)
        todo = State.objects.create(name="Todo", project=project, group="unstarted")
        State.objects.create(name="In Progress", project=project, group="started")
        issue = Issue.objects.create(name="Support GHES", project=project, state=todo)

        installation = IntegrationInstallation.objects.create(
            workspace=workspace,
            provider=Provider.GITHUB_ENTERPRISE,
            provider_record=provider,
            host=host,
            external_installation_id=700,
            account_id=7000,
            account_login="corp",
            bot_user=get_or_create_github_bot(workspace),
        )
        IntegrationRepository.objects.create(
            installation=installation,
            workspace=workspace,
            external_repo_id=71,
            full_name="corp/app",
            html_url=f"https://{host}/corp/app",
            default_branch="main",
        )

        payload = {
            "action": "opened",
            "installation": {"id": 700},
            "repository": {"id": 71, "full_name": "corp/app", "html_url": f"https://{host}/corp/app"},
            "pull_request": {
                "id": 4200,
                "node_id": "PR_GHES_42",
                "number": 42,
                "title": f"Closes COR-{issue.sequence_id}: enterprise linking",
                "body": "",
                "state": "open",
                "draft": False,
                "merged": False,
                "html_url": f"https://{host}/corp/app/pull/42",
                "updated_at": "2026-12-10T10:00:00Z",
                "user": {"id": 11, "login": "alice", "avatar_url": ""},
                "head": {"ref": f"feat/cor-{issue.sequence_id}", "sha": "deadbeef"},
                "base": {"ref": "main"},
                "labels": [],
                "requested_reviewers": [],
                "requested_teams": [],
            },
        }

        with patch("plane.integrations.webhooks.views.enqueue_delivery"):
            resp = self._post_enterprise_webhook(
                client, host=host, event="pull_request", payload=payload, delivery_id="ghes-del-1"
            )
        assert resp.status_code == 202
        delivery = WebhookDelivery.objects.get(delivery_id="ghes-del-1")
        assert delivery.provider == Provider.GITHUB_ENTERPRISE
        assert delivery.host == host

        outbound_urls = []

        def fake_session_post(url, **kwargs):
            outbound_urls.append(("POST", url))
            return _http_response(201, {"token": "ghs_ghes", "expires_at": "2099-01-01T00:00:00Z"})

        def fake_session_request(method, url, **kwargs):
            outbound_urls.append((method, url))
            return _http_response(201, {"id": 8801})

        with (
            patch("plane.integrations.github.client._redis", return_value=fake_redis),
            patch("requests.Session.post", side_effect=fake_session_post),
            patch("requests.Session.request", side_effect=fake_session_request),
            patch("plane.bgtasks.issue_activities_task.issue_activity.delay"),
        ):
            outcome = process_webhook_delivery(str(delivery.id))

        assert outcome == "processed"
        delivery.refresh_from_db()
        assert delivery.status == DeliveryStatus.PROCESSED

        entity = ExternalEntity.objects.get(
            provider=Provider.GITHUB_ENTERPRISE, kind=EntityKind.PULL_REQUEST, number=42
        )
        assert entity.url == f"https://{host}/corp/app/pull/42"
        link = WorkItemExternalLink.objects.get(issue=issue, entity=entity)
        assert link.link_type == LinkType.CLOSES

        assert ("POST", f"{custom_api}/app/installations/700/access_tokens") in outbound_urls
        assert ("POST", f"{custom_api}/repos/corp/app/issues/42/comments") in outbound_urls
        assert all("api.github.com" not in url for _, url in outbound_urls)

    def test_a1_pr_state_automation_on_ghe_cloud(self, client, workspace, create_user, private_key_pem, fake_redis):
        """A1 parity on GHE.com: opened -> merged transitions move work item states and hit api.acme.ghe.com."""
        host = "acme.ghe.com"
        provider = self._configure_app(host, private_key_pem)

        project = Project.objects.create(name="Cloud", identifier="CLD", workspace=workspace, created_by=create_user)
        ProjectMember.objects.create(project=project, member=create_user, role=20)
        todo = State.objects.create(name="Todo", project=project, group="unstarted", sequence=1000)
        in_progress = State.objects.create(name="In Progress", project=project, group="started", sequence=2000)
        done = State.objects.create(name="Done", project=project, group="completed", sequence=3000)
        issue = Issue.objects.create(name="Automate GHE", project=project, state=todo)

        PRAutomationRule.objects.create(project=project, event=PREvent.OPENED, target_state=in_progress)
        PRAutomationRule.objects.create(project=project, event=PREvent.MERGED, target_state=done)

        installation = IntegrationInstallation.objects.create(
            workspace=workspace,
            provider=Provider.GITHUB_ENTERPRISE,
            provider_record=provider,
            host=host,
            external_installation_id=800,
            account_id=8000,
            account_login="acme",
            bot_user=get_or_create_github_bot(workspace),
        )
        IntegrationRepository.objects.create(
            installation=installation,
            workspace=workspace,
            external_repo_id=81,
            full_name="acme/service",
            html_url=f"https://{host}/acme/service",
            default_branch="main",
        )

        outbound_urls = []

        def fake_session_post(url, **kwargs):
            outbound_urls.append(("POST", url))
            return _http_response(201, {"token": "ghs_ghe", "expires_at": "2099-01-01T00:00:00Z"})

        def fake_session_request(method, url, **kwargs):
            outbound_urls.append((method, url))
            return _http_response(200, {"id": 9901})

        def send_pr(action, *, merged, delivery_id, updated_at):
            payload = {
                "action": action,
                "installation": {"id": 800},
                "repository": {"id": 81, "full_name": "acme/service", "html_url": f"https://{host}/acme/service"},
                "pull_request": {
                    "id": 5500,
                    "node_id": "PR_GHE_55",
                    "number": 55,
                    "title": f"Fixes CLD-{issue.sequence_id}",
                    "body": "",
                    "state": "closed" if merged else "open",
                    "draft": False,
                    "merged": merged,
                    "merged_at": updated_at if merged else None,
                    "html_url": f"https://{host}/acme/service/pull/55",
                    "updated_at": updated_at,
                    "user": {"id": 12, "login": "bob", "avatar_url": ""},
                    "head": {"ref": f"feat/cld-{issue.sequence_id}", "sha": "cafebabe"},
                    "base": {"ref": "main"},
                    "labels": [],
                    "requested_reviewers": [],
                    "requested_teams": [],
                },
            }
            with patch("plane.integrations.webhooks.views.enqueue_delivery"):
                resp = self._post_enterprise_webhook(
                    client, host=host, event="pull_request", payload=payload, delivery_id=delivery_id
                )
            assert resp.status_code == 202
            delivery = WebhookDelivery.objects.get(delivery_id=delivery_id)
            with (
                patch("plane.integrations.github.client._redis", return_value=fake_redis),
                patch("requests.Session.post", side_effect=fake_session_post),
                patch("requests.Session.request", side_effect=fake_session_request),
                patch("plane.bgtasks.issue_activities_task.issue_activity.delay"),
            ):
                assert process_webhook_delivery(str(delivery.id)) == "processed"

        send_pr("opened", merged=False, delivery_id="ghe-a1-open", updated_at="2026-12-10T10:00:00Z")
        issue.refresh_from_db()
        assert issue.state_id == in_progress.id

        send_pr("closed", merged=True, delivery_id="ghe-a1-merge", updated_at="2026-12-10T10:05:00Z")
        issue.refresh_from_db()
        assert issue.state_id == done.id

        assert ("POST", "https://api.acme.ghe.com/repos/acme/service/issues/55/comments") in outbound_urls
        assert ("PATCH", "https://api.acme.ghe.com/repos/acme/service/issues/comments/9901") in outbound_urls
        assert all(url.startswith("https://api.acme.ghe.com/") for _, url in outbound_urls)

    def test_d1_inbound_and_outbound_issue_sync_on_ghes(
        self, client, workspace, create_user, private_key_pem, fake_redis
    ):
        """D1 parity on GHES: inbound webhook and outbound sync both hit https://<ghes>/api/v3."""
        host = "github.corp.example"
        provider = self._configure_app(host, private_key_pem)

        project = Project.objects.create(name="Sync", identifier="SYN", workspace=workspace, created_by=create_user)
        ProjectMember.objects.create(project=project, member=create_user, role=20)
        todo = State.objects.create(name="Todo", project=project, group="unstarted")
        done = State.objects.create(name="Done", project=project, group="completed")

        installation = IntegrationInstallation.objects.create(
            workspace=workspace,
            provider=Provider.GITHUB_ENTERPRISE,
            provider_record=provider,
            host=host,
            external_installation_id=900,
            account_id=9000,
            account_login="corp",
            bot_user=get_or_create_github_bot(workspace),
        )
        repository = IntegrationRepository.objects.create(
            installation=installation,
            workspace=workspace,
            external_repo_id=91,
            full_name="corp/tracker",
            html_url=f"https://{host}/corp/tracker",
            default_branch="main",
        )
        IntegrationRepoProjectMapping.objects.create(
            repository=repository,
            project=project,
            issue_sync_direction=SyncDirection.BIDIRECTIONAL,
            issue_sync_trigger=SyncTrigger.ALL,
            state_map={"open": str(todo.id), "completed": str(done.id)},
            field_map={"labels": False, "assignees": False, "priority": False, "parent": False, "milestone": "none"},
        )

        outbound_urls = []

        def fake_session_post(url, **kwargs):
            outbound_urls.append(("POST", url))
            return _http_response(201, {"token": "ghs_sync", "expires_at": "2099-01-01T00:00:00Z"})

        def fake_session_request(method, url, **kwargs):
            outbound_urls.append((method, url))
            if url.endswith("/markdown"):
                return _http_response(200, text="<p>Enterprise issue body</p>")
            if method == "POST" and url.endswith("/repos/corp/tracker/issues"):
                body = kwargs.get("json") or {}
                return _http_response(
                    201,
                    {
                        "id": 9102,
                        "node_id": "I_GHES_11",
                        "number": 11,
                        "title": body.get("title", ""),
                        "body": body.get("body", ""),
                        "state": "open",
                        "html_url": f"https://{host}/corp/tracker/issues/11",
                        "updated_at": "2026-12-10T11:00:00Z",
                        "user": {"id": 99, "login": "bot"},
                        "labels": [],
                        "assignees": [],
                    },
                )
            if method == "POST" and url.endswith("/comments"):
                return _http_response(201, {"id": 9199})
            return _http_response(200, {})

        # Inbound: GitHub Enterprise issue opened -> creates Plane work item
        inbound_payload = {
            "action": "opened",
            "installation": {"id": 900},
            "repository": {"id": 91, "full_name": "corp/tracker", "html_url": f"https://{host}/corp/tracker"},
            "issue": {
                "id": 9101,
                "node_id": "I_GHES_10",
                "number": 10,
                "title": "GHES inbound bug",
                "body": "Enterprise issue body",
                "state": "open",
                "html_url": f"https://{host}/corp/tracker/issues/10",
                "updated_at": "2026-12-10T10:30:00Z",
                "user": {"id": 15, "login": "carol"},
                "labels": [],
                "assignees": [],
            },
        }
        with patch("plane.integrations.webhooks.views.enqueue_delivery"):
            resp = self._post_enterprise_webhook(
                client, host=host, event="issues", payload=inbound_payload, delivery_id="ghes-d1-in"
            )
        assert resp.status_code == 202
        delivery = WebhookDelivery.objects.get(delivery_id="ghes-d1-in")

        with (
            patch("plane.integrations.github.client._redis", return_value=fake_redis),
            patch("requests.Session.post", side_effect=fake_session_post),
            patch("requests.Session.request", side_effect=fake_session_request),
            patch("plane.bgtasks.issue_activities_task.issue_activity.delay"),
        ):
            assert process_webhook_delivery(str(delivery.id)) == "processed"

        inbound_entity = ExternalEntity.objects.get(
            provider=Provider.GITHUB_ENTERPRISE, kind=EntityKind.ISSUE, number=10
        )
        assert inbound_entity.url == f"https://{host}/corp/tracker/issues/10"
        inbound_link = WorkItemExternalLink.objects.get(entity=inbound_entity, link_type=LinkType.SYNCED)
        assert inbound_link.issue.name == "GHES inbound bug"
        assert ("POST", f"https://{host}/api/v3/markdown") in outbound_urls

        # Outbound: Plane work item -> creates GHES issue via https://github.corp.example/api/v3
        plane_issue = Issue.objects.create(
            name="Plane outbound task",
            description_html="<p>Ship to GHES</p>",
            project=project,
            state=todo,
        )
        with (
            patch("plane.integrations.github.client._redis", return_value=fake_redis),
            patch("requests.Session.post", side_effect=fake_session_post),
            patch("requests.Session.request", side_effect=fake_session_request),
            patch("plane.bgtasks.issue_activities_task.issue_activity.delay"),
        ):
            result = issue_sync.sync_outbound(plane_issue)

        assert result["created"] is True
        outbound_entity = ExternalEntity.objects.get(
            provider=Provider.GITHUB_ENTERPRISE, kind=EntityKind.ISSUE, number=11
        )
        assert outbound_entity.url == f"https://{host}/corp/tracker/issues/11"
        assert ("POST", f"https://{host}/api/v3/repos/corp/tracker/issues") in outbound_urls
        assert all(url.startswith(f"https://{host}/api/v3/") for _, url in outbound_urls)
