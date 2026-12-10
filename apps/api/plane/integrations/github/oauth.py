# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""User-to-server OAuth for the GitHub App: connects a Plane user's personal
GitHub account, and proves which installations that user can access."""

from datetime import timedelta
from typing import Any, Dict, Optional
from urllib.parse import urlencode

import requests
from django.db import transaction
from django.utils import timezone

from plane.integrations.conf import GitHubAppCredentials, get_github_app_credentials
from plane.integrations.constants import GITHUB_DOT_COM, Provider
from plane.integrations.crypto import decrypt_secret, encrypt_secret
from plane.integrations.github.app_setup import oauth_callback_url, web_base_url_for
from plane.integrations.github.client import GitHubClient, raise_for_response
from plane.integrations.github.errors import GitHubAuthError
from plane.integrations.models import IntegrationUserAccount

REFRESH_MARGIN = timedelta(minutes=5)


def provider_for_host(host: str) -> str:
    return Provider.GITHUB if host == GITHUB_DOT_COM else Provider.GITHUB_ENTERPRISE


def authorize_url(credentials: GitHubAppCredentials, state: str) -> str:
    query = urlencode({"client_id": credentials.client_id, "redirect_uri": oauth_callback_url(), "state": state})
    return f"{web_base_url_for(credentials.host)}/login/oauth/authorize?{query}"


def _token_request(credentials: GitHubAppCredentials, **params) -> Dict[str, Any]:
    response = requests.post(
        f"{web_base_url_for(credentials.host)}/login/oauth/access_token",
        data={"client_id": credentials.client_id, "client_secret": credentials.client_secret, **params},
        headers={"Accept": "application/json"},
        timeout=20,
    )
    raise_for_response(response)
    body = response.json()
    if "error" in body:
        raise GitHubAuthError(f"GitHub OAuth error: {body.get('error_description') or body['error']}")
    return body


def exchange_code(code: str, credentials: Optional[GitHubAppCredentials] = None) -> Dict[str, Any]:
    credentials = credentials or get_github_app_credentials()
    return _token_request(credentials, code=code, redirect_uri=oauth_callback_url())


def _expiry(seconds) -> Optional[Any]:
    return timezone.now() + timedelta(seconds=int(seconds)) if seconds else None


def save_user_account(user, token_body: Dict[str, Any], credentials: GitHubAppCredentials) -> IntegrationUserAccount:
    """Fetch the GitHub user for a token and store it (encrypted) against the Plane user."""
    access_token = token_body["access_token"]
    profile = GitHubClient.for_user_token(access_token, credentials=credentials).get("/user")
    host = credentials.host
    provider = provider_for_host(host)

    with transaction.atomic():
        # A GitHub account can belong to one Plane user: connecting it elsewhere moves it.
        IntegrationUserAccount.objects.filter(provider=provider, host=host, external_user_id=profile["id"]).exclude(
            user=user
        ).delete()
        account, _ = IntegrationUserAccount.objects.update_or_create(
            user=user,
            provider=provider,
            host=host,
            defaults={
                "external_user_id": profile["id"],
                "login": profile["login"],
                "avatar_url": profile.get("avatar_url") or "",
                "access_token": encrypt_secret(access_token),
                "refresh_token": encrypt_secret(token_body.get("refresh_token") or ""),
                "access_token_expires_at": _expiry(token_body.get("expires_in")),
                "refresh_token_expires_at": _expiry(token_body.get("refresh_token_expires_in")),
            },
        )
    return account


def user_access_token(account: IntegrationUserAccount, credentials: Optional[GitHubAppCredentials] = None) -> str:
    """A valid access token for the account, refreshing it when it is about to expire."""
    expires = account.access_token_expires_at
    if expires is None or expires - REFRESH_MARGIN > timezone.now():
        return decrypt_secret(account.access_token)

    refresh = decrypt_secret(account.refresh_token)
    if not refresh:
        raise GitHubAuthError("GitHub user token expired and cannot be refreshed; reconnect the account")
    credentials = credentials or get_github_app_credentials(account.host)
    body = _token_request(credentials, grant_type="refresh_token", refresh_token=refresh)
    account.access_token = encrypt_secret(body["access_token"])
    account.refresh_token = encrypt_secret(body.get("refresh_token") or refresh)
    account.access_token_expires_at = _expiry(body.get("expires_in"))
    account.refresh_token_expires_at = _expiry(body.get("refresh_token_expires_in")) or account.refresh_token_expires_at
    account.save(
        update_fields=[
            "access_token",
            "refresh_token",
            "access_token_expires_at",
            "refresh_token_expires_at",
            "updated_at",
        ]
    )
    return body["access_token"]


def user_client(account: IntegrationUserAccount) -> GitHubClient:
    credentials = get_github_app_credentials(account.host)
    return GitHubClient.for_user_token(user_access_token(account, credentials), credentials=credentials)


def user_can_access_installation(account: IntegrationUserAccount, installation_id: int) -> bool:
    client = user_client(account)
    return any(
        int(item["id"]) == int(installation_id)
        for item in client.paginate("/user/installations", item_key="installations")
    )


def revoke_user_grant(account: IntegrationUserAccount) -> None:
    """Best effort: revoke the OAuth grant on GitHub so the token can't be reused."""
    credentials = get_github_app_credentials(account.host)
    try:
        token = decrypt_secret(account.access_token)
    except Exception:  # noqa: BLE001 - revocation is best effort
        return
    if not token or not credentials.client_id:
        return
    requests.delete(
        f"{credentials.api_base_url}/applications/{credentials.client_id}/grant",
        auth=(credentials.client_id, credentials.client_secret),
        json={"access_token": token},
        headers={"Accept": "application/vnd.github+json"},
        timeout=20,
    )
