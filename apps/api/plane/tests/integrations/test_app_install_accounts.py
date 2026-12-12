# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""PR-2: GitHub App setup, workspace installs, personal accounts, user mappings and lifecycle webhooks."""

import uuid
from datetime import timedelta
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import pytest
from django.utils import timezone

from plane.db.models import User, WorkspaceMember
from plane.integrations.conf import get_github_app_credentials, is_github_integration_enabled
from plane.integrations.constants import Provider
from plane.integrations.crypto import decrypt_secret, encrypt_secret
from plane.integrations.events.registry import EventContext, dispatch
from plane.integrations.github import app_setup, oauth
from plane.integrations.github.installations import InstallationLinkError, link_installation
from plane.integrations.models import (
    ExternalUserMapping,
    IntegrationInstallation,
    IntegrationRepository,
    IntegrationUserAccount,
)
from plane.integrations.state import consume_state, issue_state
from plane.integrations.users import find_plane_user
from plane.license.models import Instance, InstanceAdmin, InstanceConfiguration

BASE = "https://plane.example.test"


@pytest.fixture(autouse=True)
def web_url(settings):
    settings.WEB_URL = BASE
    settings.APP_BASE_URL = None
    settings.ADMIN_BASE_URL = None
    settings.ADMIN_BASE_PATH = "/god-mode/"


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
def configured_app(db, github_credentials):
    app_setup.save_configuration(
        {
            "GITHUB_APP_ID": github_credentials.app_id,
            "GITHUB_APP_SLUG": "plane-test",
            "GITHUB_APP_CLIENT_ID": "Iv1.test",
            "GITHUB_APP_CLIENT_SECRET": "client-secret",
            "GITHUB_APP_PRIVATE_KEY": github_credentials.private_key,
            "GITHUB_APP_WEBHOOK_SECRET": "test-webhook-secret",
            "GITHUB_APP_HOST": "github.com",
        }
    )
    app_setup.set_enabled(True)
    return get_github_app_credentials()


def installation_payload(installation_id=77, account_id=500, login="acme"):
    return {
        "id": installation_id,
        "account": {"id": account_id, "login": login, "type": "Organization", "avatar_url": "https://avatars/x"},
        "repository_selection": "selected",
        "permissions": {"issues": "write"},
        "events": ["pull_request"],
        "suspended_at": None,
    }


def fake_installation_client(repos, payload=None):
    client = MagicMock()
    client.get_installation.return_value = payload or installation_payload()
    client.list_installation_repositories.return_value = iter(repos)
    return client


def repo(repo_id, name, **extra):
    return {"id": repo_id, "full_name": f"acme/{name}", "default_branch": "main", "private": True, **extra}


# --- configuration -----------------------------------------------------------


@pytest.mark.django_db
class TestAppConfiguration:
    def test_manifest_points_github_at_this_instance(self):
        manifest = app_setup.build_manifest("Plane Test")
        assert manifest["hook_attributes"]["url"] == f"{BASE}/api/integrations/github/webhook/"
        assert manifest["callback_urls"] == [f"{BASE}/api/integrations/github/oauth/callback/"]
        assert manifest["setup_url"] == f"{BASE}/api/integrations/github/install/callback/"
        assert manifest["redirect_url"] == f"{BASE}/api/integrations/github/app/manifest/callback/"
        assert manifest["default_permissions"]["pull_requests"] == "write"
        assert manifest["default_permissions"]["emails"] == "read"
        assert "email_addresses" not in manifest["default_permissions"]
        assert "administration" not in manifest["default_permissions"]
        assert {"pull_request", "push", "issues", "check_run"} <= set(manifest["default_events"])
        assert app_setup.build_manifest("x", allow_autolinks=True)["default_permissions"]["administration"] == "write"

    def test_secrets_are_encrypted_at_rest_and_read_back(self, configured_app, github_credentials):
        row = InstanceConfiguration.objects.get(key="GITHUB_APP_CLIENT_SECRET")
        assert row.is_encrypted and row.value != "client-secret"
        assert InstanceConfiguration.objects.get(key="GITHUB_APP_ID").is_encrypted is False
        assert configured_app.client_secret == "client-secret"
        assert configured_app.private_key.strip() == github_credentials.private_key.strip()
        assert configured_app.is_complete
        assert is_github_integration_enabled()

    def test_clear_removes_credentials_and_disables(self, configured_app):
        app_setup.clear_app()
        assert not get_github_app_credentials().is_complete
        assert not is_github_integration_enabled()

    def test_install_urls_per_host(self):
        assert (
            app_setup.install_url("github.com", "plane", "s")
            == "https://github.com/apps/plane/installations/new?state=s"
        )
        assert app_setup.install_url("git.corp", "plane", "s").startswith("https://git.corp/github-apps/plane/")


@pytest.mark.django_db
class TestAdminEndpoints:
    def test_non_admin_is_forbidden(self, session_client):
        assert session_client.get("/api/integrations/github/app/").status_code == 403

    def test_status_never_exposes_secrets(self, session_client, instance_admin, configured_app):
        body = session_client.get("/api/integrations/github/app/").json()
        assert body["configured"] and body["enabled"]
        assert body["urls"]["webhook"] == f"{BASE}/api/integrations/github/webhook/"
        text = str(body)
        assert "client-secret" not in text and "BEGIN" not in text

    def test_manifest_start_and_callback(self, session_client, instance_admin, fake_redis):
        response = session_client.post(
            "/api/integrations/github/app/manifest/", {"name": "Plane Test", "organization": "acme"}, format="json"
        )
        assert response.status_code == 200
        body = response.json()
        assert body["post_url"].startswith("https://github.com/organizations/acme/settings/apps/new?state=")
        state = body["state"]

        conversion = {
            "id": 999,
            "slug": "plane-test",
            "client_id": "Iv1.new",
            "client_secret": "new-secret",
            "pem": "-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----\n",
            "webhook_secret": "hook",
            "html_url": "https://github.com/apps/plane-test",
            "owner": {"login": "acme"},
        }
        with patch("plane.integrations.github.app_setup.exchange_manifest_code", return_value=conversion) as exchange:
            callback = session_client.get(
                "/api/integrations/github/app/manifest/callback/", {"code": "c0de", "state": state}
            )

        exchange.assert_called_once_with("github.com", "c0de")
        assert callback.status_code == 302
        assert callback.url == f"{BASE}/god-mode/integrations/github/?created=1"
        credentials = get_github_app_credentials()
        assert (credentials.app_id, credentials.slug, credentials.client_secret) == ("999", "plane-test", "new-secret")

        # The state is single use.
        again = session_client.get("/api/integrations/github/app/manifest/callback/", {"code": "c0de", "state": state})
        assert "error=" in again.url

    def test_manifest_requires_https_web_url(self, session_client, instance_admin, settings):
        settings.WEB_URL = "http://localhost"
        response = session_client.post("/api/integrations/github/app/manifest/", {"name": "x"}, format="json")
        assert response.status_code == 400

    def test_enable_requires_configured_app(self, session_client, instance_admin):
        assert (
            session_client.patch("/api/integrations/github/app/", {"enabled": True}, format="json").status_code == 400
        )

    def test_manual_setup_keeps_existing_secrets_when_blank(self, session_client, instance_admin, configured_app):
        response = session_client.put(
            "/api/integrations/github/app/",
            {"app_id": "4242", "slug": "renamed", "client_id": "Iv1.x", "client_secret": ""},
            format="json",
        )
        assert response.status_code == 200
        credentials = get_github_app_credentials()
        assert credentials.app_id == "4242" and credentials.client_secret == "client-secret"


# --- workspace install flow ----------------------------------------------------


@pytest.mark.django_db
class TestInstallFlow:
    def test_install_requires_workspace_admin(self, session_client, workspace, create_user, configured_app, fake_redis):
        WorkspaceMember.objects.filter(workspace=workspace, member=create_user).update(role=15)
        response = session_client.post(f"/api/integrations/workspaces/{workspace.slug}/github/install/")
        assert response.status_code == 403

    def test_full_install_flow_links_installation_and_connects_account(
        self, session_client, workspace, create_user, configured_app, fake_redis
    ):
        start = session_client.post(f"/api/integrations/workspaces/{workspace.slug}/github/install/")
        assert start.status_code == 200
        install_url = start.json()["url"]
        assert install_url.startswith("https://github.com/apps/plane-test/installations/new?state=")
        state = parse_qs(urlparse(install_url).query)["state"][0]

        # GitHub redirects back after the install; we bounce through OAuth to verify access.
        callback = session_client.get(
            "/api/integrations/github/install/callback/",
            {"installation_id": "77", "setup_action": "install", "state": state},
        )
        assert callback.status_code == 302
        assert callback.url.startswith("https://github.com/login/oauth/authorize?")
        oauth_state = parse_qs(urlparse(callback.url).query)["state"][0]

        client = fake_installation_client([repo(1, "web"), repo(2, "api")])
        with (
            patch("plane.integrations.github.oauth.exchange_code", return_value={"access_token": "ghu_x"}),
            patch(
                "plane.integrations.github.oauth.GitHubClient.for_user_token",
                return_value=MagicMock(get=MagicMock(return_value={"id": 321, "login": "octo", "avatar_url": ""})),
            ),
            patch("plane.integrations.github.oauth.user_can_access_installation", return_value=True),
            patch("plane.integrations.github.installations.GitHubClient.for_installation", return_value=client),
        ):
            done = session_client.get("/api/integrations/github/oauth/callback/", {"code": "c", "state": oauth_state})

        assert done.status_code == 302
        assert done.url == f"{BASE}/{workspace.slug}/settings/integrations/?github=installed"
        installation = IntegrationInstallation.objects.get(workspace=workspace)
        assert (installation.external_installation_id, installation.account_login) == (77, "acme")
        assert installation.bot_user.is_bot and installation.installed_by == create_user
        assert sorted(installation.repositories.values_list("full_name", flat=True)) == ["acme/api", "acme/web"]

        account = IntegrationUserAccount.objects.get(user=create_user)
        assert account.login == "octo" and decrypt_secret(account.access_token) == "ghu_x"

        listing = session_client.get(f"/api/integrations/workspaces/{workspace.slug}/github/").json()
        assert listing["installations"][0]["account_login"] == "acme"
        assert listing["account"]["login"] == "octo" and listing["is_admin"]

    def test_installation_the_user_cannot_access_is_not_linked(
        self, session_client, workspace, create_user, configured_app, fake_redis
    ):
        state = issue_state(
            "oauth",
            flow="install",
            installation_id=77,
            workspace_id=str(workspace.id),
            workspace_slug=workspace.slug,
            user_id=str(create_user.id),
            host="github.com",
        )
        with (
            patch("plane.integrations.github.oauth.exchange_code", return_value={"access_token": "ghu_x"}),
            patch(
                "plane.integrations.github.oauth.GitHubClient.for_user_token",
                return_value=MagicMock(get=MagicMock(return_value={"id": 321, "login": "octo"})),
            ),
            patch("plane.integrations.github.oauth.user_can_access_installation", return_value=False),
        ):
            done = session_client.get("/api/integrations/github/oauth/callback/", {"code": "c", "state": state})
        assert "github_error=" in done.url
        assert not IntegrationInstallation.objects.exists()

    def test_state_from_another_user_is_rejected(self, session_client, workspace, configured_app, fake_redis):
        state = issue_state(
            "install",
            workspace_id=str(workspace.id),
            workspace_slug=workspace.slug,
            user_id=str(uuid.uuid4()),
            host="github.com",
        )
        response = session_client.get(
            "/api/integrations/github/install/callback/", {"installation_id": "77", "state": state}
        )
        assert "github_error=" in response.url

    def test_org_can_be_shared_across_workspaces(self, workspace, create_user, configured_app):
        from plane.db.models import Workspace

        other = Workspace.objects.create(name="Other", owner=create_user, slug="other-ws")
        first = IntegrationInstallation.objects.create(
            workspace=other, external_installation_id=77, account_id=500, account_login="acme"
        )
        second = link_installation(
            workspace, 77, create_user, host="github.com", client=fake_installation_client([repo(1, "api")])
        )
        assert second.workspace_id == workspace.id
        assert second.external_installation_id == first.external_installation_id == 77
        assert IntegrationInstallation.objects.filter(external_installation_id=77).count() == 2
        assert IntegrationRepository.objects.filter(installation=second, full_name="acme/api").exists()

    def test_same_account_different_installation_in_same_workspace_is_refused(
        self, workspace, create_user, configured_app
    ):
        IntegrationInstallation.objects.create(
            workspace=workspace, external_installation_id=77, account_id=500, account_login="acme"
        )
        with pytest.raises(InstallationLinkError):
            link_installation(workspace, 88, create_user, host="github.com", client=fake_installation_client([]))

    def test_attach_existing_installation_from_other_admin_workspace(
        self, session_client, workspace, create_user, configured_app
    ):
        from plane.db.models import Workspace, WorkspaceMember

        other = Workspace.objects.create(name="Can Adjust", owner=create_user, slug="can-adjust")
        WorkspaceMember.objects.create(workspace=other, member=create_user, role=20)
        other_inst = IntegrationInstallation.objects.create(
            workspace=other, external_installation_id=77, account_id=500, account_login="acme"
        )
        IntegrationRepository.objects.create(
            installation=other_inst, workspace=other, external_repo_id=1, full_name="acme/api"
        )

        # Target workspace sees `acme` in available_installations.
        overview = session_client.get(f"/api/integrations/workspaces/{workspace.slug}/github/")
        assert overview.status_code == 200
        available = overview.json()["available_installations"]
        assert len(available) == 1
        assert available[0]["external_installation_id"] == 77
        assert available[0]["account_login"] == "acme"
        assert available[0]["workspaces"] == ["Can Adjust"]
        assert available[0]["repository_count"] == 1

        # One-click attach connects it without an external GitHub round-trip.
        client = fake_installation_client([repo(1, "api")])
        with patch("plane.integrations.github.installations.GitHubClient.for_installation", return_value=client):
            attach = session_client.post(
                f"/api/integrations/workspaces/{workspace.slug}/github/installations/attach/",
                {"external_installation_id": 77},
                format="json",
            )
        assert attach.status_code == 201
        body = attach.json()
        assert body["external_installation_id"] == 77
        assert body["is_shared"] is True
        assert [r["full_name"] for r in body["repositories"]] == ["acme/api"]

        # Once linked, it disappears from available_installations.
        after = session_client.get(f"/api/integrations/workspaces/{workspace.slug}/github/")
        assert after.json()["available_installations"] == []
        assert after.json()["installations"][0]["is_shared"] is True

    def test_attach_installation_denied_without_access(self, session_client, workspace, configured_app):
        from plane.db.models import User, Workspace

        stranger = User.objects.create(email="stranger@plane.example.test", username="stranger")
        stranger_ws = Workspace.objects.create(name="Stranger WS", owner=stranger, slug="stranger-ws")
        IntegrationInstallation.objects.create(
            workspace=stranger_ws, external_installation_id=99, account_id=999, account_login="secret-org"
        )

        response = session_client.post(
            f"/api/integrations/workspaces/{workspace.slug}/github/installations/attach/",
            {"external_installation_id": 99},
            format="json",
        )
        assert response.status_code == 403
        assert not IntegrationInstallation.objects.filter(workspace=workspace, external_installation_id=99).exists()

    def test_callback_without_state_recovers_pending_install_for_shared_org(
        self, session_client, workspace, create_user, configured_app, fake_redis
    ):
        from plane.db.models import Workspace

        other = Workspace.objects.create(name="Other", owner=create_user, slug="other-ws")
        IntegrationInstallation.objects.create(
            workspace=other, external_installation_id=77, account_id=500, account_login="acme"
        )
        # User clicks Connect GitHub in `workspace`, which stores a pending install fallback.
        start = session_client.post(f"/api/integrations/workspaces/{workspace.slug}/github/install/")
        assert start.status_code == 200

        # GitHub redirects back without `state` after Save on an already-installed App.
        cb = session_client.get(
            "/api/integrations/github/install/callback/", {"installation_id": "77", "setup_action": "update"}
        )
        assert cb.status_code == 302
        assert "github.com/login/oauth/authorize" in cb.url

    def test_disconnect_shared_installation_preserves_github_app_and_other_workspace(
        self, session_client, workspace, create_user, configured_app
    ):
        from plane.db.models import Workspace

        other = Workspace.objects.create(name="Other", owner=create_user, slug="other-ws")
        other_inst = IntegrationInstallation.objects.create(
            workspace=other, external_installation_id=77, account_id=500, account_login="acme"
        )
        mine = IntegrationInstallation.objects.create(
            workspace=workspace, external_installation_id=77, account_id=500, account_login="acme"
        )
        client = MagicMock()
        with patch("plane.integrations.github.installations.GitHubClient.for_installation", return_value=client):
            response = session_client.delete(
                f"/api/integrations/workspaces/{workspace.slug}/github/installations/{mine.id}/"
            )
        assert response.status_code == 204
        client.delete.assert_not_called()
        assert not IntegrationInstallation.objects.filter(pk=mine.pk).exists()
        assert IntegrationInstallation.objects.filter(pk=other_inst.pk).exists()

    def test_webhook_fans_out_to_all_workspaces_sharing_installation(self, workspace, create_user, configured_app):
        from plane.db.models import Workspace
        from plane.integrations.models import WebhookDelivery
        from plane.integrations.tasks import process_webhook_delivery

        other = Workspace.objects.create(name="Other", owner=create_user, slug="other-ws")
        inst_a = IntegrationInstallation.objects.create(
            workspace=workspace, external_installation_id=77, account_id=500, account_login="acme"
        )
        inst_b = IntegrationInstallation.objects.create(
            workspace=other, external_installation_id=77, account_id=500, account_login="acme"
        )
        delivery = WebhookDelivery.objects.create(
            provider="github",
            host="github.com",
            delivery_id="shared-fanout-1",
            event="installation_repositories",
            action="added",
            external_installation_id=77,
            payload={
                "action": "added",
                "repository_selection": "selected",
                "installation": {"id": 77},
                "repositories_added": [{"id": 501, "full_name": "acme/shared-repo", "private": False}],
                "repositories_removed": [],
            },
        )
        result = process_webhook_delivery(str(delivery.id))
        assert result == "processed"
        assert IntegrationRepository.objects.filter(installation=inst_a, external_repo_id=501).exists()
        assert IntegrationRepository.objects.filter(installation=inst_b, external_repo_id=501).exists()

    def test_resync_marks_removed_repos(self, session_client, workspace, configured_app):
        installation = IntegrationInstallation.objects.create(
            workspace=workspace, external_installation_id=77, account_id=500, account_login="acme"
        )
        IntegrationRepository.objects.create(
            installation=installation, workspace=workspace, external_repo_id=1, full_name="acme/old"
        )
        client = fake_installation_client([repo(2, "new")])
        with patch("plane.integrations.github.installations.GitHubClient.for_installation", return_value=client):
            response = session_client.post(
                f"/api/integrations/workspaces/{workspace.slug}/github/installations/{installation.id}/"
            )
        assert response.status_code == 200
        assert [r["full_name"] for r in response.json()["repositories"]] == ["acme/new"]
        assert IntegrationRepository.objects.get(external_repo_id=1).removed_at is not None

    def test_disconnect_uninstalls_and_removes(self, session_client, workspace, configured_app):
        installation = IntegrationInstallation.objects.create(
            workspace=workspace, external_installation_id=77, account_id=500, account_login="acme"
        )
        client = MagicMock()
        with patch("plane.integrations.github.installations.GitHubClient.for_installation", return_value=client):
            response = session_client.delete(
                f"/api/integrations/workspaces/{workspace.slug}/github/installations/{installation.id}/"
            )
        assert response.status_code == 204
        client.delete.assert_called_once_with("/app/installations/77")
        assert not IntegrationInstallation.objects.exists()


# --- personal accounts, user mappings ---------------------------------------------


@pytest.mark.django_db
class TestAccounts:
    def test_connect_returns_authorize_url_with_safe_next_path(self, session_client, configured_app, fake_redis):
        response = session_client.post(
            "/api/integrations/users/me/github/connect/", {"next_path": "https://evil.example/x"}, format="json"
        )
        url = response.json()["url"]
        query = parse_qs(urlparse(url).query)
        assert url.startswith("https://github.com/login/oauth/authorize?")
        assert query["client_id"] == ["Iv1.test"]
        context = consume_state(query["state"][0], "oauth")
        # Only the path survives: an external URL can never become the redirect target.
        assert context["flow"] == "connect" and context["next_path"] == "/x"

    def test_disconnect_revokes_and_deletes(self, session_client, create_user, configured_app):
        IntegrationUserAccount.objects.create(
            user=create_user, external_user_id=1, login="octo", access_token=encrypt_secret("ghu_x")
        )
        with patch("plane.integrations.github.oauth.requests.delete") as delete:
            assert session_client.delete("/api/integrations/users/me/github/").status_code == 204
        delete.assert_called_once()
        assert not IntegrationUserAccount.objects.exists()

    def test_expiring_token_is_refreshed(self, create_user, configured_app):
        account = IntegrationUserAccount.objects.create(
            user=create_user,
            external_user_id=1,
            login="octo",
            access_token=encrypt_secret("old"),
            refresh_token=encrypt_secret("refresh-1"),
            access_token_expires_at=timezone.now() + timedelta(minutes=1),
        )
        body = {"access_token": "new", "refresh_token": "refresh-2", "expires_in": 28800}
        with patch("plane.integrations.github.oauth._token_request", return_value=body) as request:
            assert oauth.user_access_token(account) == "new"
        assert request.call_args.kwargs == {"grant_type": "refresh_token", "refresh_token": "refresh-1"}
        account.refresh_from_db()
        assert decrypt_secret(account.refresh_token) == "refresh-2"
        assert account.access_token_expires_at > timezone.now() + timedelta(hours=7)

    def test_mapping_wins_over_connected_account(self, workspace, create_user):
        other = User.objects.create(email="dev@example.test", username="dev")
        WorkspaceMember.objects.create(workspace=workspace, member=other, role=15)
        IntegrationUserAccount.objects.create(user=create_user, external_user_id=5, login="octo")
        assert find_plane_user(workspace.id, provider="github", host="github.com", external_user_id=5) == create_user

        ExternalUserMapping.objects.create(workspace=workspace, external_user_id=5, login="octo", user=other)
        assert find_plane_user(workspace.id, provider="github", host="github.com", external_user_id=5) == other
        assert find_plane_user(workspace.id, provider="github", host="github.com", login="OCTO") == other
        assert find_plane_user(workspace.id, provider="github", host="github.com", external_user_id=6) is None

    def test_admin_adds_user_mapping(self, session_client, workspace, create_user, configured_app):
        IntegrationInstallation.objects.create(
            workspace=workspace, external_installation_id=77, account_id=500, account_login="acme"
        )
        client = MagicMock(get=MagicMock(return_value={"id": 42, "login": "Hubot"}))
        with patch("plane.integrations.github.client.GitHubClient.for_installation", return_value=client):
            response = session_client.post(
                f"/api/integrations/workspaces/{workspace.slug}/github/user-mappings/",
                {"login": "@hubot", "user_id": str(create_user.id)},
                format="json",
            )
        assert response.status_code == 201
        assert ExternalUserMapping.objects.get(workspace=workspace).external_user_id == 42


# --- lifecycle webhooks --------------------------------------------------------------


@pytest.mark.django_db
class TestLifecycleHandlers:
    @pytest.fixture
    def installation(self, workspace):
        installation = IntegrationInstallation.objects.create(
            workspace=workspace, external_installation_id=77, account_id=500, account_login="acme"
        )
        IntegrationRepository.objects.create(
            installation=installation, workspace=workspace, external_repo_id=1, full_name="acme/web"
        )
        return installation

    def run(self, event, action, payload, installation=None):
        ctx = EventContext(
            delivery=None,
            provider=Provider.GITHUB,
            host="github.com",
            event=event,
            action=action,
            payload={"action": action, **payload},
            installation=installation,
        )
        assert dispatch(ctx)
        return ctx.results

    def test_suspend_unsuspend_and_delete(self, installation):
        self.run("installation", "suspend", {"installation": installation_payload()}, installation)
        installation.refresh_from_db()
        assert installation.suspended_at is not None
        self.run("installation", "unsuspend", {"installation": installation_payload()}, installation)
        installation.refresh_from_db()
        assert installation.suspended_at is None
        self.run("installation", "deleted", {"installation": installation_payload()}, installation)
        assert not IntegrationInstallation.objects.exists()

    def test_unlinked_installation_is_ignored(self, db):
        assert self.run("installation", "created", {"installation": installation_payload(9)}) == ["unlinked"]

    def test_repositories_added_and_removed(self, installation):
        self.run(
            "installation_repositories",
            "added",
            {"repositories_added": [{"id": 2, "full_name": "acme/api", "private": False}], "repositories_removed": []},
            installation,
        )
        self.run(
            "installation_repositories",
            "removed",
            {"repositories_added": [], "repositories_removed": [{"id": 1, "full_name": "acme/web"}]},
            installation,
        )
        active = IntegrationRepository.objects.filter(installation=installation, removed_at__isnull=True)
        assert list(active.values_list("full_name", flat=True)) == ["acme/api"]

    def test_repository_rename(self, installation):
        self.run(
            "repository",
            "renamed",
            {"repository": {"id": 1, "full_name": "acme/website", "default_branch": "trunk"}},
            installation,
        )
        repository = IntegrationRepository.objects.get(external_repo_id=1)
        assert (repository.full_name, repository.default_branch) == ("acme/website", "trunk")

    def test_authorization_revoked_removes_account(self, create_user):
        IntegrationUserAccount.objects.create(user=create_user, external_user_id=321, login="octo")
        self.run("github_app_authorization", "revoked", {"sender": {"id": 321}})
        assert not IntegrationUserAccount.objects.exists()
