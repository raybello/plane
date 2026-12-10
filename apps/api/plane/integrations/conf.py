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
from plane.license.utils.instance_value import get_configuration_value

TRUTHY = {"1", "true", "yes", "on"}


def _flag(key: str) -> bool:
    (value,) = get_configuration_value([{"key": key, "default": os.environ.get(key, "0")}])
    return str(value or "").strip().lower() in TRUTHY


def is_github_integration_enabled() -> bool:
    return _flag("ENABLE_GITHUB_INTEGRATION")


def api_base_url_for(host: str) -> str:
    """REST base URL for github.com, GHE.com (data residency) or a GHES host."""
    host = (host or GITHUB_DOT_COM).strip().lower()
    if host == GITHUB_DOT_COM:
        return "https://api.github.com"
    if host.endswith(".ghe.com"):
        return f"https://api.{host}"
    return f"https://{host}/api/v3"


@dataclass(frozen=True)
class GitHubAppCredentials:
    app_id: str
    slug: str
    client_id: str
    client_secret: str
    private_key: str  # PEM
    webhook_secret: str
    host: str = GITHUB_DOT_COM

    @property
    def api_base_url(self) -> str:
        return api_base_url_for(self.host)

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


def get_github_app_credentials(host: Optional[str] = None) -> GitHubAppCredentials:
    app_id, slug, client_id, client_secret, private_key, webhook_secret, configured_host = get_configuration_value(
        [
            {"key": "GITHUB_APP_ID", "default": os.environ.get("GITHUB_APP_ID", "")},
            {"key": "GITHUB_APP_SLUG", "default": os.environ.get("GITHUB_APP_SLUG", "")},
            {"key": "GITHUB_APP_CLIENT_ID", "default": os.environ.get("GITHUB_APP_CLIENT_ID", "")},
            {"key": "GITHUB_APP_CLIENT_SECRET", "default": os.environ.get("GITHUB_APP_CLIENT_SECRET", "")},
            {"key": "GITHUB_APP_PRIVATE_KEY", "default": os.environ.get("GITHUB_APP_PRIVATE_KEY", "")},
            {"key": "GITHUB_APP_WEBHOOK_SECRET", "default": os.environ.get("GITHUB_APP_WEBHOOK_SECRET", "")},
            {"key": "GITHUB_APP_HOST", "default": os.environ.get("GITHUB_APP_HOST", GITHUB_DOT_COM)},
        ]
    )
    return GitHubAppCredentials(
        app_id=str(app_id or ""),
        slug=slug or "",
        client_id=client_id or "",
        client_secret=client_secret or "",
        private_key=_decode_private_key(private_key or ""),
        webhook_secret=webhook_secret or "",
        host=(host or configured_host or GITHUB_DOT_COM).lower(),
    )
