# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Creating and storing the instance's GitHub App.

The App is created with GitHub's manifest flow: we post a manifest from the
admin's browser, GitHub creates the App and redirects back with a one-time
code, and we exchange that code for the App id, keys and secrets. Credentials
are stored in InstanceConfiguration, encrypted where secret.
"""

from typing import Any, Dict, Optional

import requests
from django.conf import settings

from plane.integrations.conf import GITHUB_DOT_COM, api_base_url_for
from plane.integrations.github.client import raise_for_response
from plane.license.models import InstanceConfiguration
from plane.license.utils.encryption import encrypt_data

CATEGORY = "GITHUB_APP"

# key -> is_encrypted
CREDENTIAL_KEYS = {
    "GITHUB_APP_ID": False,
    "GITHUB_APP_SLUG": False,
    "GITHUB_APP_CLIENT_ID": False,
    "GITHUB_APP_CLIENT_SECRET": True,
    "GITHUB_APP_PRIVATE_KEY": True,
    "GITHUB_APP_WEBHOOK_SECRET": True,
    "GITHUB_APP_HOST": False,
    "GITHUB_APP_HTML_URL": False,
    "GITHUB_APP_OWNER": False,
}
ENABLE_KEY = "ENABLE_GITHUB_INTEGRATION"

APP_PERMISSIONS = {
    "issues": "write",
    "pull_requests": "write",
    "contents": "read",  # push, create and delete events need it
    "checks": "read",
    "statuses": "read",
    "deployments": "read",
    "merge_queues": "read",
    "metadata": "read",
    "members": "read",  # team review requests
    "email_addresses": "read",
}
AUTOLINK_PERMISSIONS = {"administration": "write"}  # repository autolinks API

APP_EVENTS = [
    "issues",
    "issue_comment",
    "label",
    "milestone",
    "sub_issues",
    "pull_request",
    "pull_request_review",
    "pull_request_review_comment",
    "pull_request_review_thread",
    "push",
    "create",
    "delete",
    "check_run",
    "check_suite",
    "status",
    "deployment",
    "deployment_status",
    "merge_group",
    "repository",
]


def web_base_url_for(host: str) -> str:
    host = (host or GITHUB_DOT_COM).strip().lower()
    return f"https://{host}"


def plane_base_url() -> str:
    return (settings.WEB_URL or settings.APP_BASE_URL or "").rstrip("/")


def webhook_url() -> str:
    return f"{plane_base_url()}/api/integrations/github/webhook/"


def oauth_callback_url() -> str:
    return f"{plane_base_url()}/api/integrations/github/oauth/callback/"


def install_callback_url() -> str:
    return f"{plane_base_url()}/api/integrations/github/install/callback/"


def manifest_callback_url() -> str:
    return f"{plane_base_url()}/api/integrations/github/app/manifest/callback/"


BRANCH_PERMISSIONS = {"contents": "write"}  # create branches and draft PRs from Plane


def build_manifest(
    name: str, *, public: bool = True, allow_autolinks: bool = False, allow_branches: bool = False
) -> Dict[str, Any]:
    permissions = {
        **APP_PERMISSIONS,
        **(AUTOLINK_PERMISSIONS if allow_autolinks else {}),
        **(BRANCH_PERMISSIONS if allow_branches else {}),
    }
    return {
        "name": name,
        "url": plane_base_url(),
        "description": "Links Plane work items with branches, pull requests, commits and issues.",
        "hook_attributes": {"url": webhook_url(), "active": True},
        "redirect_url": manifest_callback_url(),
        "callback_urls": [oauth_callback_url()],
        "setup_url": install_callback_url(),
        "setup_on_update": True,
        "request_oauth_on_install": False,
        "public": public,
        "default_permissions": permissions,
        "default_events": APP_EVENTS,
    }


def manifest_post_url(host: str, organization: Optional[str], state: str) -> str:
    base = web_base_url_for(host)
    if organization:
        return f"{base}/organizations/{organization}/settings/apps/new?state={state}"
    return f"{base}/settings/apps/new?state={state}"


def exchange_manifest_code(host: str, code: str) -> Dict[str, Any]:
    response = requests.post(
        f"{api_base_url_for(host)}/app-manifests/{code}/conversions",
        headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"},
        timeout=20,
    )
    raise_for_response(response)
    return response.json()


def save_configuration(values: Dict[str, Optional[str]]) -> None:
    """Upsert instance configuration rows, encrypting secret keys. None leaves a key unchanged."""
    for key, value in values.items():
        if value is None:
            continue
        is_encrypted = CREDENTIAL_KEYS.get(key, False)
        value = str(value).strip()
        stored = encrypt_data(value) if (is_encrypted and value) else value
        InstanceConfiguration.objects.update_or_create(
            key=key, defaults={"value": stored, "category": CATEGORY, "is_encrypted": is_encrypted}
        )


def save_app_from_conversion(host: str, data: Dict[str, Any]) -> None:
    save_configuration(
        {
            "GITHUB_APP_ID": str(data["id"]),
            "GITHUB_APP_SLUG": data.get("slug", ""),
            "GITHUB_APP_CLIENT_ID": data.get("client_id", ""),
            "GITHUB_APP_CLIENT_SECRET": data.get("client_secret", ""),
            "GITHUB_APP_PRIVATE_KEY": data.get("pem", ""),
            "GITHUB_APP_WEBHOOK_SECRET": data.get("webhook_secret", ""),
            "GITHUB_APP_HOST": host,
            "GITHUB_APP_HTML_URL": data.get("html_url", ""),
            "GITHUB_APP_OWNER": (data.get("owner") or {}).get("login", ""),
        }
    )


def clear_app() -> None:
    InstanceConfiguration.objects.filter(key__in=list(CREDENTIAL_KEYS)).delete()
    set_enabled(False)


def set_enabled(enabled: bool) -> None:
    InstanceConfiguration.objects.update_or_create(
        key=ENABLE_KEY, defaults={"value": "1" if enabled else "0", "category": CATEGORY, "is_encrypted": False}
    )


def stored_value(key: str) -> str:
    row = InstanceConfiguration.objects.filter(key=key).first()
    return (row.value or "") if row and not row.is_encrypted else ""


def install_url(host: str, slug: str, state: str) -> str:
    base = web_base_url_for(host)
    if host == GITHUB_DOT_COM or host.endswith(".ghe.com"):
        return f"{base}/apps/{slug}/installations/new?state={state}"
    return f"{base}/github-apps/{slug}/installations/new?state={state}"
