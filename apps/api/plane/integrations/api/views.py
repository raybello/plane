# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""HTTP API for the GitHub integration: instance setup (God Mode), workspace
installs, personal accounts, user mappings and the GitHub browser callbacks."""

import logging
from urllib.parse import urlencode

from django.http import HttpResponseRedirect
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from plane.authentication.session import BaseSessionAuthentication
from plane.db.models import User, Workspace, WorkspaceMember
from plane.integrations.conf import ensure_provider, get_github_app_credentials, is_github_integration_enabled
from plane.integrations.constants import GITHUB_DOT_COM
from plane.integrations.github import app_setup, oauth
from plane.integrations.github.errors import GitHubError
from plane.integrations.github.hosts import (
    app_html_url_for,
    edition_for_host,
    edition_label_for_host,
    parse_github_host,
)
from plane.integrations.github.installations import (
    InstallationLinkError,
    disconnect_installation,
    link_installation,
    sync_repositories,
)
from plane.integrations.models import ExternalUserMapping, IntegrationInstallation, IntegrationUserAccount
from plane.integrations.state import (
    consume_pending_install,
    consume_state,
    issue_state,
    remember_pending_install,
)
from plane.license.api.permissions import InstanceAdminPermission
from plane.utils.host import base_host
from plane.utils.path_validator import validate_next_path

logger = logging.getLogger("plane.integrations")

ADMIN = 20
MEMBER = 15


# --- helpers -----------------------------------------------------------------


class SessionAPIView(APIView):
    authentication_classes = [BaseSessionAuthentication]
    permission_classes = [IsAuthenticated]


def workspace_role(user, slug):
    member = (
        WorkspaceMember.objects.filter(workspace__slug=slug, member=user, is_active=True)
        .select_related("workspace")
        .first()
    )
    return (member.workspace, member.role) if member else (None, None)


def forbidden():
    return Response({"error": "You don't have permission to do this."}, status=status.HTTP_403_FORBIDDEN)


def app_status():
    credentials = get_github_app_credentials()
    custom_api_base_url = app_setup.stored_value("GITHUB_APP_API_BASE_URL")
    return {
        "configured": credentials.is_complete and bool(credentials.client_id),
        "enabled": is_github_integration_enabled(),
        "app_id": credentials.app_id,
        "slug": credentials.slug,
        "host": credentials.host,
        "provider": credentials.provider,
        "edition": credentials.edition,
        "edition_label": credentials.edition_label,
        "web_base_url": credentials.web_base_url,
        "api_base_url": credentials.api_base_url,
        "has_custom_api_base_url": bool(custom_api_base_url),
        "html_url": app_setup.stored_value("GITHUB_APP_HTML_URL"),
        "owner": app_setup.stored_value("GITHUB_APP_OWNER"),
        "client_id": credentials.client_id,
        "has_private_key": bool(credentials.private_key),
        "has_webhook_secret": bool(credentials.webhook_secret),
        "has_client_secret": bool(credentials.client_secret),
        "urls": {
            "plane": app_setup.plane_base_url(),
            "webhook": app_setup.webhook_url(),
            "oauth_callback": app_setup.oauth_callback_url(),
            "setup": app_setup.install_callback_url(),
        },
    }


def serialize_account(account):
    if account is None:
        return None
    return {
        "id": str(account.id),
        "login": account.login,
        "avatar_url": account.avatar_url,
        "host": account.host,
        "external_user_id": account.external_user_id,
        "connected_at": account.created_at,
    }


def serialize_installation(installation, *, is_shared=None):
    repos = installation.repositories.filter(removed_at__isnull=True).order_by("full_name")
    if is_shared is None:
        is_shared = (
            IntegrationInstallation.objects.filter(
                provider=installation.provider,
                host=installation.host,
                external_installation_id=installation.external_installation_id,
            )
            .exclude(pk=installation.pk)
            .exists()
        )
    return {
        "id": str(installation.id),
        "provider": installation.provider,
        "host": installation.host,
        "edition": edition_for_host(installation.host),
        "edition_label": edition_label_for_host(installation.host),
        "web_base_url": installation.resolved_web_base_url,
        "api_base_url": installation.resolved_api_base_url,
        "external_installation_id": installation.external_installation_id,
        "account_login": installation.account_login,
        "account_type": installation.account_type,
        "account_avatar_url": installation.account_avatar_url,
        "repository_selection": installation.repository_selection,
        "suspended": installation.suspended_at is not None,
        "is_shared": bool(is_shared),
        "installed_by": str(installation.installed_by_id) if installation.installed_by_id else None,
        "created_at": installation.created_at,
        "settings_url": _installation_settings_url(installation),
        "last_resync": (installation.config or {}).get("last_resync"),
        "repositories": [
            {
                "id": str(repo.id),
                "external_repo_id": repo.external_repo_id,
                "full_name": repo.full_name,
                "default_branch": repo.default_branch,
                "is_private": repo.is_private,
                "is_archived": repo.is_archived,
                "html_url": repo.html_url,
            }
            for repo in repos
        ],
    }


def _available_installations_for(user, workspace, host):
    """Existing installations on this host from the user's other admin workspaces not yet linked here."""
    already_linked = set(
        IntegrationInstallation.objects.filter(workspace=workspace, host=host).values_list(
            "external_installation_id", flat=True
        )
    )
    admin_workspace_ids = list(
        WorkspaceMember.objects.filter(member=user, role=ADMIN, is_active=True)
        .exclude(workspace=workspace)
        .values_list("workspace_id", flat=True)
    )
    if not admin_workspace_ids:
        return []
    candidates = (
        IntegrationInstallation.objects.filter(workspace_id__in=admin_workspace_ids, host=host)
        .exclude(external_installation_id__in=already_linked)
        .select_related("workspace")
        .order_by("created_at")
    )
    grouped = {}
    for inst in candidates:
        entry = grouped.get(inst.external_installation_id)
        if entry is None:
            entry = {
                "external_installation_id": inst.external_installation_id,
                "account_login": inst.account_login,
                "account_type": inst.account_type,
                "account_avatar_url": inst.account_avatar_url,
                "host": inst.host,
                "edition": edition_for_host(inst.host),
                "edition_label": edition_label_for_host(inst.host),
                "suspended": inst.suspended_at is not None,
                "repository_count": inst.repositories.filter(removed_at__isnull=True).count(),
                "workspaces": [inst.workspace.name],
            }
            grouped[inst.external_installation_id] = entry
        elif inst.workspace.name not in entry["workspaces"]:
            entry["workspaces"].append(inst.workspace.name)
    return list(grouped.values())


def _installation_settings_url(installation):
    base = installation.resolved_web_base_url
    if installation.account_type == "Organization":
        org = installation.account_login
        return f"{base}/organizations/{org}/settings/installations/{installation.external_installation_id}"
    return f"{base}/settings/installations/{installation.external_installation_id}"


def serialize_mapping(mapping):
    return {
        "id": str(mapping.id),
        "login": mapping.login,
        "external_user_id": mapping.external_user_id,
        "user": {
            "id": str(mapping.user_id),
            "display_name": mapping.user.display_name,
            "email": mapping.user.email,
        },
    }


def web_redirect(request, path="", **params):
    base = base_host(request, is_app=True).rstrip("/")
    query = f"?{urlencode(params)}" if params else ""
    return HttpResponseRedirect(f"{base}/{path.lstrip('/')}{query}")


def admin_redirect(request, **params):
    base = base_host(request, is_admin=True).rstrip("/")
    query = f"?{urlencode(params)}" if params else ""
    return HttpResponseRedirect(f"{base}/integrations/github/{query}")


def settings_path(slug):
    return f"{slug}/settings/integrations/"


# --- God Mode: the instance GitHub App ------------------------------------------


class GitHubAppAdminEndpoint(SessionAPIView):
    permission_classes = [InstanceAdminPermission]

    def get(self, request):
        return Response(app_status())

    def put(self, request):
        """Manual setup: store credentials of an App created by hand. Blank secrets keep their stored value."""
        data = request.data
        raw_api_base_url = str(data.get("api_base_url") or "").strip()
        try:
            host_info = parse_github_host(str(data.get("host") or GITHUB_DOT_COM), raw_api_base_url or None)
        except ValueError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        required = ["app_id", "slug", "client_id"]
        missing = [key for key in required if not str(data.get(key) or "").strip()]
        current = get_github_app_credentials()
        for key, has_value in (
            ("client_secret", current.client_secret),
            ("private_key", current.private_key),
            ("webhook_secret", current.webhook_secret),
        ):
            if not str(data.get(key) or "").strip() and not has_value:
                missing.append(key)
        if missing:
            return Response({"error": f"Missing: {', '.join(missing)}"}, status=status.HTTP_400_BAD_REQUEST)

        explicit_api = host_info.api_base_url if raw_api_base_url else ""
        app_setup.save_configuration(
            {
                "GITHUB_APP_ID": str(data["app_id"]).strip(),
                "GITHUB_APP_SLUG": data["slug"],
                "GITHUB_APP_CLIENT_ID": data["client_id"],
                "GITHUB_APP_CLIENT_SECRET": data.get("client_secret") or None,
                "GITHUB_APP_PRIVATE_KEY": data.get("private_key") or None,
                "GITHUB_APP_WEBHOOK_SECRET": data.get("webhook_secret") or None,
                "GITHUB_APP_HOST": host_info.host,
                "GITHUB_APP_API_BASE_URL": explicit_api,
                "GITHUB_APP_HTML_URL": app_html_url_for(
                    host_info.host, str(data["slug"]).strip(), web_base_url=host_info.web_base_url
                ),
            }
        )
        ensure_provider(host_info.host, explicit_api or None)
        return Response(app_status())

    def patch(self, request):
        if "enabled" not in request.data:
            return Response({"error": "Nothing to update"}, status=status.HTTP_400_BAD_REQUEST)
        enabled = bool(request.data.get("enabled"))
        if enabled and not app_status()["configured"]:
            return Response({"error": "Set up the GitHub App first."}, status=status.HTTP_400_BAD_REQUEST)
        app_setup.set_enabled(enabled)
        return Response(app_status())

    def delete(self, request):
        app_setup.clear_app()
        return Response(status=status.HTTP_204_NO_CONTENT)


class GitHubAppManifestEndpoint(SessionAPIView):
    permission_classes = [InstanceAdminPermission]

    def post(self, request):
        name = str(request.data.get("name") or "").strip()
        if not name or len(name) > 34:
            return Response(
                {"error": "App name is required and must be at most 34 characters."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not app_setup.plane_base_url().startswith("https://"):
            return Response(
                {"error": "WEB_URL must be a public https URL so GitHub can reach this instance."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        raw_api_base_url = str(request.data.get("api_base_url") or "").strip()
        try:
            host_info = parse_github_host(str(request.data.get("host") or GITHUB_DOT_COM), raw_api_base_url or None)
        except ValueError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        organization = str(request.data.get("organization") or "").strip() or None
        manifest = app_setup.build_manifest(
            name,
            public=bool(request.data.get("public", True)),
            allow_autolinks=bool(request.data.get("allow_autolinks", False)),
            allow_branches=bool(request.data.get("allow_branches", False)),
        )
        explicit_api = host_info.api_base_url if raw_api_base_url else ""
        state = issue_state("manifest", user_id=str(request.user.id), host=host_info.host, api_base_url=explicit_api)
        return Response(
            {
                "post_url": app_setup.manifest_post_url_for(
                    host_info.host, organization, state, web_base_url=host_info.web_base_url
                ),
                "manifest": manifest,
                "state": state,
            }
        )


class GitHubAppManifestCallbackEndpoint(SessionAPIView):
    permission_classes = [InstanceAdminPermission]

    def get(self, request):
        context = consume_state(request.GET.get("state", ""), "manifest")
        code = request.GET.get("code", "")
        if not context or context.get("user_id") != str(request.user.id) or not code:
            return admin_redirect(request, error="The GitHub App setup link expired. Start again.")
        api_base_url = context.get("api_base_url") or None
        try:
            if api_base_url:
                data = app_setup.exchange_manifest_code(context["host"], code, api_base_url=api_base_url)
            else:
                data = app_setup.exchange_manifest_code(context["host"], code)
        except GitHubError as exc:
            logger.warning("GitHub App manifest conversion failed", exc_info=True)
            return admin_redirect(request, error=f"GitHub refused the app setup: {exc}")
        app_setup.save_app_from_conversion(context["host"], data, api_base_url=api_base_url)
        return admin_redirect(request, created="1")


# --- Workspace: installs, repositories, user mappings ---------------------------


class WorkspaceGitHubEndpoint(SessionAPIView):
    def get(self, request, slug):
        workspace, role = workspace_role(request.user, slug)
        if workspace is None:
            return forbidden()
        status_data = app_status()
        app = {
            key: status_data[key]
            for key in (
                "configured",
                "enabled",
                "slug",
                "host",
                "provider",
                "edition",
                "edition_label",
                "web_base_url",
                "api_base_url",
                "html_url",
            )
        }
        account = IntegrationUserAccount.objects.filter(user=request.user, host=status_data["host"]).first()
        installations = []
        available_installations = []
        if status_data["enabled"]:
            installations = [
                serialize_installation(installation)
                for installation in IntegrationInstallation.objects.filter(workspace=workspace).order_by("created_at")
            ]
            if role == ADMIN:
                available_installations = _available_installations_for(request.user, workspace, status_data["host"])
        return Response(
            {
                "app": app,
                "installations": installations,
                "available_installations": available_installations,
                "account": serialize_account(account),
                "is_admin": role == ADMIN,
            }
        )


class WorkspaceGitHubInstallEndpoint(SessionAPIView):
    def post(self, request, slug):
        workspace, role = workspace_role(request.user, slug)
        if role != ADMIN:
            return forbidden()
        status_data = app_status()
        if not (status_data["configured"] and status_data["enabled"]):
            return Response({"error": "The GitHub integration is not enabled on this instance."}, status=400)
        install_ctx = {
            "workspace_id": str(workspace.id),
            "workspace_slug": workspace.slug,
            "user_id": str(request.user.id),
            "host": status_data["host"],
        }
        state = issue_state("install", **install_ctx)
        remember_pending_install(**install_ctx)
        return Response(
            {
                "url": app_setup.install_url(
                    status_data["host"],
                    status_data["slug"],
                    state,
                    web_base_url=status_data["web_base_url"],
                )
            }
        )


class WorkspaceGitHubAttachInstallationEndpoint(SessionAPIView):
    """Connect an already-installed GitHub App installation from another admin workspace (or accessible via OAuth)."""

    def post(self, request, slug):
        workspace, role = workspace_role(request.user, slug)
        if role != ADMIN:
            return forbidden()
        status_data = app_status()
        if not (status_data["configured"] and status_data["enabled"]):
            return Response({"error": "The GitHub integration is not enabled on this instance."}, status=400)
        raw_id = request.data.get("external_installation_id")
        try:
            external_installation_id = int(raw_id)
        except (TypeError, ValueError):
            return Response({"error": "external_installation_id is required."}, status=status.HTTP_400_BAD_REQUEST)

        host = status_data["host"]
        # Verify the admin already administers another workspace with this installation, or proves access via OAuth.
        admin_workspace_ids = WorkspaceMember.objects.filter(
            member=request.user, role=ADMIN, is_active=True
        ).values_list("workspace_id", flat=True)
        can_attach = IntegrationInstallation.objects.filter(
            workspace_id__in=admin_workspace_ids,
            host=host,
            external_installation_id=external_installation_id,
        ).exists()
        if not can_attach:
            account = IntegrationUserAccount.objects.filter(user=request.user, host=host).first()
            if account is not None:
                try:
                    can_attach = oauth.user_can_access_installation(account, external_installation_id)
                except GitHubError as exc:
                    return Response({"error": f"GitHub error: {exc}"}, status=status.HTTP_502_BAD_GATEWAY)
        if not can_attach:
            return Response(
                {"error": "You don't have access to that GitHub installation."},
                status=status.HTTP_403_FORBIDDEN,
            )

        try:
            installation = link_installation(workspace, external_installation_id, request.user, host=host)
        except InstallationLinkError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except GitHubError as exc:
            logger.warning("Attaching shared GitHub installation failed", exc_info=True)
            return Response({"error": f"GitHub error: {exc}"}, status=status.HTTP_502_BAD_GATEWAY)
        return Response(serialize_installation(installation), status=status.HTTP_201_CREATED)


class WorkspaceGitHubInstallationEndpoint(SessionAPIView):
    def _get(self, request, slug, pk):
        workspace, role = workspace_role(request.user, slug)
        if role != ADMIN:
            return None
        return IntegrationInstallation.objects.filter(workspace=workspace, pk=pk).first()

    def delete(self, request, slug, pk):
        installation = self._get(request, slug, pk)
        if installation is None:
            return forbidden()
        disconnect_installation(installation, uninstall=request.query_params.get("uninstall", "1") != "0")
        return Response(status=status.HTTP_204_NO_CONTENT)

    def post(self, request, slug, pk):
        """Re-sync the repository list from GitHub."""
        installation = self._get(request, slug, pk)
        if installation is None:
            return forbidden()
        try:
            sync_repositories(installation)
        except GitHubError as exc:
            return Response({"error": f"GitHub error: {exc}"}, status=status.HTTP_502_BAD_GATEWAY)
        installation.refresh_from_db()
        return Response(serialize_installation(installation))


class WorkspaceGitHubUserMappingEndpoint(SessionAPIView):
    def get(self, request, slug):
        workspace, role = workspace_role(request.user, slug)
        if role != ADMIN:
            return forbidden()
        mappings = ExternalUserMapping.objects.filter(workspace=workspace).select_related("user").order_by("login")
        return Response([serialize_mapping(mapping) for mapping in mappings])

    def post(self, request, slug):
        workspace, role = workspace_role(request.user, slug)
        if role != ADMIN:
            return forbidden()
        login = str(request.data.get("login") or "").strip().lstrip("@")
        user_id = request.data.get("user_id")
        if not login or not user_id:
            return Response({"error": "login and user_id are required"}, status=status.HTTP_400_BAD_REQUEST)
        if not WorkspaceMember.objects.filter(workspace=workspace, member_id=user_id, is_active=True).exists():
            return Response({"error": "That user is not a member of this workspace."}, status=400)
        installation = IntegrationInstallation.objects.filter(workspace=workspace).first()
        if installation is None:
            return Response({"error": "Connect a GitHub organization first."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            from plane.integrations.github.client import GitHubClient

            profile = GitHubClient.for_installation(installation).get(f"/users/{login}")
        except GitHubError:
            return Response({"error": f"GitHub user '{login}' was not found."}, status=status.HTTP_400_BAD_REQUEST)
        mapping, _ = ExternalUserMapping.objects.update_or_create(
            workspace=workspace,
            provider=installation.provider,
            host=installation.host,
            external_user_id=profile["id"],
            defaults={"login": profile["login"], "user": User.objects.get(pk=user_id)},
        )
        return Response(serialize_mapping(mapping), status=status.HTTP_201_CREATED)


class WorkspaceGitHubUserMappingDetailEndpoint(SessionAPIView):
    def delete(self, request, slug, pk):
        workspace, role = workspace_role(request.user, slug)
        if role != ADMIN:
            return forbidden()
        ExternalUserMapping.objects.filter(workspace=workspace, pk=pk).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


# --- Personal GitHub account -------------------------------------------------------


class UserGitHubAccountEndpoint(SessionAPIView):
    def get(self, request):
        host = get_github_app_credentials().host
        account = IntegrationUserAccount.objects.filter(user=request.user, host=host).first()
        return Response({"account": serialize_account(account)})

    def delete(self, request):
        host = get_github_app_credentials().host
        account = IntegrationUserAccount.objects.filter(user=request.user, host=host).first()
        if account:
            try:
                oauth.revoke_user_grant(account)
            except Exception:  # noqa: BLE001 - disconnecting must work even if GitHub is unreachable
                logger.warning("Could not revoke GitHub grant", exc_info=True)
            account.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class UserGitHubConnectEndpoint(SessionAPIView):
    def post(self, request):
        credentials = get_github_app_credentials()
        if not (is_github_integration_enabled() and credentials.client_id):
            return Response({"error": "The GitHub integration is not enabled on this instance."}, status=400)
        next_path = validate_next_path(str(request.data.get("next_path") or ""))
        state = issue_state("oauth", flow="connect", user_id=str(request.user.id), next_path=next_path)
        return Response({"url": oauth.authorize_url(credentials, state)})


# --- GitHub browser callbacks ---------------------------------------------------------


class GitHubInstallCallbackEndpoint(SessionAPIView):
    """GitHub's post-install redirect (the App's setup URL)."""

    def get(self, request):
        installation_id = request.GET.get("installation_id")
        setup_action = request.GET.get("setup_action", "install")
        context = consume_state(request.GET.get("state", ""), "install")

        if context is None:
            # GitHub drops `state` when the user clicks Save on an already-installed App.
            # Recover a recent pending install started by this user if that workspace doesn't have it yet.
            pending = (
                consume_pending_install(str(request.user.id)) if installation_id and installation_id.isdigit() else None
            )
            if (
                pending
                and pending.get("workspace_id")
                and not IntegrationInstallation.objects.filter(
                    workspace_id=pending["workspace_id"], external_installation_id=int(installation_id)
                ).exists()
            ):
                context = pending
            else:
                # Configuration change started on GitHub (no state): refresh every linked workspace installation.
                installations = (
                    list(
                        IntegrationInstallation.objects.filter(external_installation_id=installation_id)
                        .select_related("workspace")
                        .order_by("created_at")
                    )
                    if installation_id and installation_id.isdigit()
                    else []
                )
                if not installations:
                    return web_redirect(
                        request, "", github_error="This GitHub installation isn't linked to a workspace."
                    )
                redirect_slug = installations[0].workspace.slug
                for installation in installations:
                    _, role = workspace_role(request.user, installation.workspace.slug)
                    if role is not None:
                        redirect_slug = installation.workspace.slug
                        try:
                            sync_repositories(installation)
                        except GitHubError:
                            logger.warning("Repository sync after install update failed", exc_info=True)
                return web_redirect(request, settings_path(redirect_slug), github="updated")

        slug = context["workspace_slug"]
        if context.get("user_id") != str(request.user.id):
            return web_redirect(
                request, settings_path(slug), github_error="Sign in as the user who started the install."
            )
        if setup_action == "request":
            return web_redirect(request, settings_path(slug), github="requested")
        if not (installation_id and installation_id.isdigit()):
            return web_redirect(request, settings_path(slug), github_error="GitHub didn't return an installation.")

        # Prove the user can access this installation before linking it (installation ids are guessable).
        credentials = get_github_app_credentials(context["host"])
        install_context = {key: value for key, value in context.items() if key != "purpose"}
        state = issue_state("oauth", flow="install", installation_id=int(installation_id), **install_context)
        return HttpResponseRedirect(oauth.authorize_url(credentials, state))


class GitHubOAuthCallbackEndpoint(SessionAPIView):
    def get(self, request):
        context = consume_state(request.GET.get("state", ""), "oauth")
        if context is None:
            return web_redirect(request, "", github_error="The GitHub sign-in link expired. Try again.")
        flow = context.get("flow")
        slug = context.get("workspace_slug")
        back = settings_path(slug) if slug else (context.get("next_path") or "")

        if context.get("user_id") != str(request.user.id):
            return web_redirect(request, back, github_error="Sign in as the user who started the connection.")
        if request.GET.get("error"):
            return web_redirect(request, back, github_error="GitHub authorization was cancelled.")

        credentials = get_github_app_credentials(context.get("host"))
        try:
            token = oauth.exchange_code(request.GET.get("code", ""), credentials)
            account = oauth.save_user_account(request.user, token, credentials)
        except GitHubError as exc:
            logger.warning("GitHub OAuth failed", exc_info=True)
            return web_redirect(request, back, github_error=f"GitHub sign-in failed: {exc}")

        if flow != "install":
            return web_redirect(request, back, github="account-connected")

        workspace = Workspace.objects.filter(pk=context["workspace_id"]).first()
        _, role = workspace_role(request.user, slug)
        if workspace is None or role != ADMIN:
            return web_redirect(request, back, github_error="Only workspace admins can connect GitHub.")
        try:
            if not oauth.user_can_access_installation(account, context["installation_id"]):
                return web_redirect(request, back, github_error="Your GitHub account can't access that installation.")
            link_installation(workspace, context["installation_id"], request.user, host=credentials.host)
        except InstallationLinkError as exc:
            return web_redirect(request, back, github_error=str(exc))
        except GitHubError as exc:
            logger.warning("Linking GitHub installation failed", exc_info=True)
            return web_redirect(request, back, github_error=f"GitHub error: {exc}")
        return web_redirect(request, back, github="installed")
