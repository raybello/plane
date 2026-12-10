# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Instance-level integration configuration.

Values come from InstanceConfiguration (encrypted where marked), falling back to
environment variables, through Plane's own get_configuration_value. Keys use a
GITHUB_APP_ prefix so they never collide with the GitHub *login* settings
(GITHUB_CLIENT_ID / GITHUB_CLIENT_SECRET).
"""

import os
from dataclasses import dataclass
from typing import Optional

from plane.integrations.constants import GITHUB_DOT_COM
from plane.integrations.github.hosts import (
    api_base_url_for,
    edition_for_host,
    edition_label_for_host,
    normalize_host,
    parse_github_host,
    provider_for_host,
    web_base_url_for,
)
from plane.license.utils.instance_value import get_configuration_value

TRUTHY = {"1", "true", "yes", "on"}


def _flag(key: str) -> bool:
    (value,) = get_configuration_value([{"key": key, "default": os.environ.get(key, "0")}])
    return str(value or "").strip().lower() in TRUTHY


def is_github_integration_enabled() -> bool:
    return _flag("ENABLE_GITHUB_INTEGRATION")


@dataclass(frozen=True)
class GitHubAppCredentials:
    app_id: str
    slug: str
    client_id: str
    client_secret: str
    private_key: str  # PEM
    webhook_secret: str
    host: str = GITHUB_DOT_COM
    api_base_url_override: str = ""
    web_base_url_override: str = ""

    @property
    def api_base_url(self) -> str:
        if self.api_base_url_override:
            return self.api_base_url_override.rstrip("/")
        return api_base_url_for(self.host)

    @property
    def web_base_url(self) -> str:
        if self.web_base_url_override:
            return self.web_base_url_override.rstrip("/")
        return web_base_url_for(self.host)

    @property
    def provider(self) -> str:
        return provider_for_host(self.host)

    @property
    def edition(self) -> str:
        return edition_for_host(self.host)

    @property
    def edition_label(self) -> str:
        return edition_label_for_host(self.host)

    @property
    def is_complete(self) -> bool:
        return bool(self.app_id and self.private_key and self.webhook_secret)


def _decode_private_key(value: str) -> str:
    """Accept a raw PEM, a PEM with escaped newlines, or a base64-encoded PEM (the form GitHub's docs suggest
    for env vars). Returns the PEM ending in a single newline, or "" when unset."""
    import base64
    import binascii

    value = (value or "").strip()
    if not value:
        return ""
    if not value.startswith("-----BEGIN"):
        try:
            decoded = base64.b64decode(value, validate=True).decode()
        except (binascii.Error, UnicodeDecodeError):
            return value
        if not decoded.lstrip().startswith("-----BEGIN"):
            return value
        value = decoded
    return value.replace("\\n", "\n").strip() + "\n"


def ensure_provider(host: Optional[str], api_base_url: Optional[str] = None, *, allow_http: bool = False):
    """Create or update the IntegrationProvider record for a GitHub host."""
    from plane.integrations.models import IntegrationProvider

    info = parse_github_host(host, api_base_url, allow_http=allow_http)
    provider_record, _ = IntegrationProvider.objects.update_or_create(
        host=info.host,
        defaults={
            "provider": info.provider,
            "web_base_url": info.web_base_url,
            "api_base_url": info.api_base_url,
        },
    )
    return provider_record


def _lookup_provider(host: str):
    """Best-effort lookup of a stored IntegrationProvider record for a host."""
    try:
        from plane.integrations.models import IntegrationProvider

        return IntegrationProvider.objects.filter(host=host).first()
    except Exception:  # noqa: BLE001 - safe fallback when called outside DB context
        return None


def get_github_app_credentials(
    host: Optional[str] = None,
    api_base_url: Optional[str] = None,
    web_base_url: Optional[str] = None,
) -> GitHubAppCredentials:
    (
        app_id,
        slug,
        client_id,
        client_secret,
        private_key,
        webhook_secret,
        configured_host,
        configured_api_base_url,
    ) = get_configuration_value(
        [
            {"key": "GITHUB_APP_ID", "default": os.environ.get("GITHUB_APP_ID", "")},
            {"key": "GITHUB_APP_SLUG", "default": os.environ.get("GITHUB_APP_SLUG", "")},
            {"key": "GITHUB_APP_CLIENT_ID", "default": os.environ.get("GITHUB_APP_CLIENT_ID", "")},
            {"key": "GITHUB_APP_CLIENT_SECRET", "default": os.environ.get("GITHUB_APP_CLIENT_SECRET", "")},
            {"key": "GITHUB_APP_PRIVATE_KEY", "default": os.environ.get("GITHUB_APP_PRIVATE_KEY", "")},
            {"key": "GITHUB_APP_WEBHOOK_SECRET", "default": os.environ.get("GITHUB_APP_WEBHOOK_SECRET", "")},
            {"key": "GITHUB_APP_HOST", "default": os.environ.get("GITHUB_APP_HOST", GITHUB_DOT_COM)},
            {"key": "GITHUB_APP_API_BASE_URL", "default": os.environ.get("GITHUB_APP_API_BASE_URL", "")},
        ]
    )
    raw_host = host or configured_host or GITHUB_DOT_COM
    try:
        resolved_host = normalize_host(raw_host, allow_http=True)
    except ValueError:
        resolved_host = str(raw_host).strip().lower() or GITHUB_DOT_COM

    resolved_api = (api_base_url or "").strip().rstrip("/")
    resolved_web = (web_base_url or "").strip().rstrip("/")
    provider_record = _lookup_provider(resolved_host) if (not resolved_api or not resolved_web) else None
    if not resolved_api:
        if provider_record and provider_record.api_base_url:
            resolved_api = provider_record.api_base_url.rstrip("/")
        elif (
            not host or resolved_host == (configured_host or GITHUB_DOT_COM).strip().lower()
        ) and configured_api_base_url:
            resolved_api = str(configured_api_base_url).strip().rstrip("/")
    if not resolved_web and provider_record and provider_record.web_base_url:
        resolved_web = provider_record.web_base_url.rstrip("/")

    return GitHubAppCredentials(
        app_id=str(app_id or ""),
        slug=slug or "",
        client_id=client_id or "",
        client_secret=client_secret or "",
        private_key=_decode_private_key(private_key or ""),
        webhook_secret=webhook_secret or "",
        host=resolved_host,
        api_base_url_override=resolved_api,
        web_base_url_override=resolved_web,
    )
