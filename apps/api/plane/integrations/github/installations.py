# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Linking GitHub App installations to workspaces and keeping their repos in sync."""

import logging
from typing import Any, Dict, Optional

from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from plane.integrations.bot import get_or_create_github_bot
from plane.integrations.conf import ensure_provider
from plane.integrations.constants import Provider, RepositorySelection
from plane.integrations.events.registry import EventContext, on
from plane.integrations.github.client import GitHubClient
from plane.integrations.github.hosts import normalize_host, provider_for_host, repo_url_for
from plane.integrations.models import (
    ExternalEntity,
    IntegrationInstallation,
    IntegrationRepository,
    IntegrationUserAccount,
)

logger = logging.getLogger("plane.integrations")


class InstallationLinkError(Exception):
    """User-facing reason an installation can't be linked."""


def _installation_fields(data: Dict[str, Any]) -> Dict[str, Any]:
    account = data.get("account") or {}
    return {
        "account_id": account.get("id"),
        "account_login": account.get("login") or account.get("slug") or "",
        "account_type": account.get("type") or ("Enterprise" if account.get("slug") else "Organization"),
        "account_avatar_url": account.get("avatar_url") or "",
        "repository_selection": data.get("repository_selection") or RepositorySelection.SELECTED,
        "permissions": data.get("permissions") or {},
        "events": data.get("events") or [],
        "suspended_at": parse_datetime(data["suspended_at"]) if data.get("suspended_at") else None,
    }


def link_installation(
    workspace, external_installation_id: int, user, *, host: str, client: Optional[GitHubClient] = None
):
    """Create or refresh the workspace's link to an installation (after the user's access was verified)."""
    host = normalize_host(host, allow_http=True)
    provider = provider_for_host(host)
    provider_record = ensure_provider(host, allow_http=True)
    client = client or GitHubClient.for_installation(
        external_installation_id, host=host, api_base_url=provider_record.api_base_url
    )
    data = client.get_installation()
    fields = _installation_fields(data)

    existing = IntegrationInstallation.objects.filter(
        workspace=workspace, provider=provider, host=host, external_installation_id=external_installation_id
    ).first()
    other = (
        IntegrationInstallation.objects.filter(
            workspace=workspace, provider=provider, host=host, account_id=fields["account_id"]
        )
        .exclude(external_installation_id=external_installation_id)
        .first()
    )
    if other:
        raise InstallationLinkError(f"{fields['account_login']} is already connected to this workspace.")

    bot = get_or_create_github_bot(workspace)
    try:
        with transaction.atomic():
            installation, _ = IntegrationInstallation.objects.update_or_create(
                workspace=workspace,
                provider=provider,
                host=host,
                external_installation_id=external_installation_id,
                defaults={
                    **fields,
                    "provider_record": provider_record,
                    "bot_user": bot,
                    "installed_by": existing.installed_by if existing else user,
                },
            )
    except IntegrityError as exc:
        raise InstallationLinkError("This GitHub account is already connected to this workspace.") from exc

    sync_repositories(installation, client=client)
    return installation


def upsert_repository(installation: IntegrationInstallation, repo: Dict[str, Any]) -> IntegrationRepository:
    repository, _ = IntegrationRepository.objects.update_or_create(
        installation=installation,
        external_repo_id=repo["id"],
        defaults={
            "workspace_id": installation.workspace_id,
            "full_name": repo["full_name"],
            "default_branch": repo.get("default_branch") or "",
            "is_private": bool(repo.get("private", True)),
            "is_archived": bool(repo.get("archived", False)),
            "html_url": repo.get("html_url")
            or repo_url_for(installation.host, repo["full_name"], web_base_url=installation.resolved_web_base_url),
            "removed_at": None,
        },
    )
    return repository


def sync_repositories(installation: IntegrationInstallation, client: Optional[GitHubClient] = None) -> int:
    """Make the stored repo list match what the installation can access. Returns the number of repos."""
    client = client or GitHubClient.for_installation(installation)
    seen = set()
    for repo in client.list_installation_repositories():
        upsert_repository(installation, repo)
        seen.add(repo["id"])
    IntegrationRepository.objects.filter(installation=installation, removed_at__isnull=True).exclude(
        external_repo_id__in=seen
    ).update(removed_at=timezone.now())
    return len(seen)


def disconnect_installation(installation: IntegrationInstallation, *, uninstall: bool = True) -> None:
    """Remove the workspace's link (and everything tracked through it).

    Uninstalls the App on GitHub only when no other workspace on this instance still uses the
    same external installation."""
    shared_elsewhere = (
        IntegrationInstallation.objects.filter(
            provider=installation.provider,
            host=installation.host,
            external_installation_id=installation.external_installation_id,
        )
        .exclude(pk=installation.pk)
        .exists()
    )
    if uninstall and not shared_elsewhere:
        try:
            GitHubClient.for_installation(installation).delete(
                f"/app/installations/{installation.external_installation_id}"
            )
        except Exception:  # noqa: BLE001 - the local link is removed even if GitHub is unreachable
            logger.warning("Could not uninstall GitHub App installation", exc_info=True)
    ExternalEntity.objects.filter(repository__installation=installation).delete()
    installation.delete()


# --- webhook handlers --------------------------------------------------------


def _installation_from(ctx: EventContext) -> Optional[IntegrationInstallation]:
    if ctx.installation is not None:
        return ctx.installation
    installation_id = (ctx.payload.get("installation") or {}).get("id")
    if not installation_id:
        return None
    return IntegrationInstallation.objects.filter(host=ctx.host, external_installation_id=installation_id).first()


@on(Provider.GITHUB, "installation")
@on(Provider.GITHUB_ENTERPRISE, "installation")
def handle_installation(ctx: EventContext):
    installation = _installation_from(ctx)
    if installation is None:
        # Installed on GitHub but not linked to a workspace (yet): the install callback links it.
        return "unlinked"

    action = ctx.action
    if action == "deleted":
        ExternalEntity.objects.filter(repository__installation=installation).delete()
        installation.delete()
        return "deleted"
    if action == "suspend":
        installation.suspended_at = timezone.now()
        installation.save(update_fields=["suspended_at", "updated_at"])
        return "suspended"
    if action == "unsuspend":
        installation.suspended_at = None
        installation.save(update_fields=["suspended_at", "updated_at"])
        return "unsuspended"

    # created / new_permissions_accepted: refresh details and repos.
    fields = _installation_fields(ctx.payload.get("installation") or {})
    for field, value in fields.items():
        if value is not None:
            setattr(installation, field, value)
    installation.save()
    for repo in ctx.payload.get("repositories") or []:
        # Installation payloads carry a short repo form; fetch full details on the next sync.
        IntegrationRepository.objects.update_or_create(
            installation=installation,
            external_repo_id=repo["id"],
            defaults={
                "workspace_id": installation.workspace_id,
                "full_name": repo["full_name"],
                "is_private": bool(repo.get("private", True)),
                "removed_at": None,
            },
        )
    return action or "updated"


@on(Provider.GITHUB, "installation_repositories")
@on(Provider.GITHUB_ENTERPRISE, "installation_repositories")
def handle_installation_repositories(ctx: EventContext):
    installation = _installation_from(ctx)
    if installation is None:
        return "unlinked"
    installation.repository_selection = ctx.payload.get("repository_selection") or installation.repository_selection
    installation.save(update_fields=["repository_selection", "updated_at"])

    for repo in ctx.payload.get("repositories_added") or []:
        IntegrationRepository.objects.update_or_create(
            installation=installation,
            external_repo_id=repo["id"],
            defaults={
                "workspace_id": installation.workspace_id,
                "full_name": repo["full_name"],
                "is_private": bool(repo.get("private", True)),
                "removed_at": None,
            },
        )
    removed_ids = [repo["id"] for repo in ctx.payload.get("repositories_removed") or []]
    if removed_ids:
        IntegrationRepository.objects.filter(installation=installation, external_repo_id__in=removed_ids).update(
            removed_at=timezone.now()
        )
    return "synced"


@on(Provider.GITHUB, "repository")
@on(Provider.GITHUB_ENTERPRISE, "repository")
def handle_repository(ctx: EventContext):
    installation = _installation_from(ctx)
    repo = ctx.payload.get("repository") or {}
    if installation is None or not repo.get("id"):
        return "unlinked"
    repository = IntegrationRepository.objects.filter(installation=installation, external_repo_id=repo["id"]).first()
    if repository is None:
        return "unknown-repo"
    if ctx.action == "deleted":
        repository.removed_at = timezone.now()
        repository.save(update_fields=["removed_at", "updated_at"])
        return "removed"
    repository.full_name = repo.get("full_name") or repository.full_name
    repository.default_branch = repo.get("default_branch") or repository.default_branch
    repository.is_private = bool(repo.get("private", repository.is_private))
    repository.is_archived = bool(repo.get("archived", repository.is_archived))
    repository.html_url = repo.get("html_url") or repository.html_url
    repository.save()
    return "updated"


@on(Provider.GITHUB, "github_app_authorization", "revoked")
@on(Provider.GITHUB_ENTERPRISE, "github_app_authorization", "revoked")
def handle_authorization_revoked(ctx: EventContext):
    sender_id = (ctx.payload.get("sender") or {}).get("id")
    if sender_id:
        IntegrationUserAccount.objects.filter(host=ctx.host, external_user_id=sender_id).delete()
    return "revoked"
