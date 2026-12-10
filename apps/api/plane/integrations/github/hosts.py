# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Host normalization, validation, and URL builders for GitHub.com, GHE.com, and GHES."""

import ipaddress
import re
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlsplit

from plane.integrations.constants import GITHUB_DOT_COM, Provider

EDITION_GITHUB_COM = "github_com"
EDITION_GHE_CLOUD = "ghe_cloud"
EDITION_GHES = "ghes"

EDITION_LABELS = {
    EDITION_GITHUB_COM: "GitHub.com",
    EDITION_GHE_CLOUD: "GitHub Enterprise Cloud",
    EDITION_GHES: "GitHub Enterprise Server",
}

_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_LOCAL_SUFFIXES = (".localhost", ".local", ".test")


@dataclass(frozen=True)
class GitHubHostInfo:
    host: str
    edition: str
    provider: str
    web_base_url: str
    api_base_url: str

    @property
    def edition_label(self) -> str:
        return EDITION_LABELS[self.edition]


def _is_local_hostname(hostname: str) -> bool:
    host = (hostname or "").strip().lower().strip("[]")
    if not host:
        return False
    if host == "localhost" or any(host.endswith(suffix) for suffix in _LOCAL_SUFFIXES):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_loopback
    except ValueError:
        return False


def _validate_hostname(hostname: str) -> str:
    if not hostname or len(hostname) > 253:
        raise ValueError("Invalid GitHub host.")
    if any(ch.isspace() or ord(ch) < 32 for ch in hostname):
        raise ValueError("Invalid GitHub host.")
    # Allow IPv4/IPv6 loopback or IP literals for local/GHES setups.
    bare = hostname.strip("[]")
    try:
        ipaddress.ip_address(bare)
        return hostname.lower()
    except ValueError:
        pass
    if hostname.startswith(".") or hostname.endswith(".") or ".." in hostname:
        raise ValueError("Invalid GitHub host.")
    labels = hostname.lower().split(".")
    if any(not _LABEL_RE.match(label) for label in labels):
        raise ValueError("Invalid GitHub host.")
    # Require a dot for non-local hostnames (allow single-label "localhost").
    if len(labels) == 1 and labels[0] != "localhost":
        raise ValueError("GitHub host must be a valid domain name.")
    return ".".join(labels)


def _format_netloc(hostname: str, port: Optional[int], scheme: str) -> str:
    host_part = f"[{hostname}]" if ":" in hostname else hostname
    if port is None:
        return host_part
    if (scheme == "https" and port == 443) or (scheme == "http" and port == 80):
        return host_part
    return f"{host_part}:{port}"


def _parse_url_parts(raw: str, *, allow_path: bool, allow_http: bool, label: str):
    value = (raw or "").strip()
    if not value:
        raise ValueError(f"{label} is required.")
    if any(ch.isspace() or ord(ch) < 32 for ch in value):
        raise ValueError(f"{label} contains invalid whitespace or control characters.")

    has_scheme = "://" in value
    if not has_scheme:
        # Catch non-http schemes like javascript:foo or mailto:foo without "://"
        colon = value.find(":")
        if colon != -1:
            after = value[colon + 1 :]
            if not after.split("/", 1)[0].isdigit():
                raise ValueError(f"Unsupported URL scheme in {label}.")
        candidate = f"https://{value}"
    else:
        candidate = value

    parts = urlsplit(candidate)
    scheme = parts.scheme.lower()
    if scheme not in ("https", "http"):
        raise ValueError(f"Only https:// URLs are allowed for {label}.")
    if parts.username or parts.password:
        raise ValueError(f"{label} must not contain credentials.")
    if parts.query or parts.fragment:
        raise ValueError(f"{label} must not contain a query string or fragment.")

    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError(f"Invalid port in {label}.") from exc
    if port is not None and not (1 <= port <= 65535):
        raise ValueError(f"Invalid port in {label}.")

    hostname = _validate_hostname(parts.hostname or "")
    if scheme == "http" and not (allow_http or _is_local_hostname(hostname)):
        raise ValueError(f"Only https:// URLs are allowed for non-local {label}.")

    path = parts.path or ""
    if not allow_path and path not in ("", "/"):
        raise ValueError(f"{label} must not include a path.")
    path = path.rstrip("/")

    netloc = _format_netloc(hostname, port, scheme)
    return scheme, hostname, port, netloc, path


def edition_for_host(host: str) -> str:
    normalized = (host or GITHUB_DOT_COM).strip().lower()
    if normalized == GITHUB_DOT_COM:
        return EDITION_GITHUB_COM
    if normalized.endswith(".ghe.com"):
        return EDITION_GHE_CLOUD
    return EDITION_GHES


def edition_label_for_host(host: str) -> str:
    return EDITION_LABELS[edition_for_host(host)]


def provider_for_host(host: str) -> str:
    normalized = (host or GITHUB_DOT_COM).strip().lower()
    return Provider.GITHUB if normalized == GITHUB_DOT_COM else Provider.GITHUB_ENTERPRISE


def normalize_host(host: Optional[str], *, allow_http: bool = False) -> str:
    """Validate and normalize a GitHub host input into canonical host[:port] form."""
    if not (host or "").strip():
        return GITHUB_DOT_COM
    _scheme, hostname, _port, netloc, _path = _parse_url_parts(
        host, allow_path=False, allow_http=allow_http, label="GitHub host"
    )
    if hostname == "ghe.com":
        raise ValueError("GitHub Enterprise Cloud host must include your tenant subdomain (e.g. acme.ghe.com).")
    return netloc


def validate_api_base_url(url: str, *, allow_http: bool = False) -> str:
    """Validate an explicit GitHub REST API base URL override."""
    if "://" not in (url or "").strip():
        raise ValueError("API base URL must start with https://.")
    scheme, _hostname, _port, netloc, path = _parse_url_parts(
        url, allow_path=True, allow_http=allow_http, label="API base URL"
    )
    return f"{scheme}://{netloc}{path}"


def parse_github_host(
    host: Optional[str],
    api_base_url: Optional[str] = None,
    *,
    allow_http: bool = False,
) -> GitHubHostInfo:
    """Parse and validate a GitHub host (and optional explicit API base URL) for all 3 editions."""
    raw_host = (host or "").strip()
    if not raw_host:
        scheme, hostname, netloc = "https", GITHUB_DOT_COM, GITHUB_DOT_COM
    else:
        scheme, hostname, _port, netloc, _path = _parse_url_parts(
            raw_host, allow_path=False, allow_http=allow_http, label="GitHub host"
        )
        if hostname == "ghe.com":
            raise ValueError("GitHub Enterprise Cloud host must include your tenant subdomain (e.g. acme.ghe.com).")

    edition = edition_for_host(netloc)
    provider = provider_for_host(netloc)
    web_base = f"{scheme}://{netloc}"

    explicit_api = (api_base_url or "").strip()
    if explicit_api:
        resolved_api = validate_api_base_url(explicit_api, allow_http=allow_http)
    elif edition == EDITION_GITHUB_COM:
        resolved_api = "https://api.github.com"
    elif edition == EDITION_GHE_CLOUD:
        resolved_api = f"{scheme}://api.{netloc}"
    else:
        resolved_api = f"{web_base}/api/v3"

    return GitHubHostInfo(
        host=netloc,
        edition=edition,
        provider=provider,
        web_base_url=web_base,
        api_base_url=resolved_api,
    )


def web_base_url_for(host: Optional[str], *, allow_http: bool = False) -> str:
    raw = (host or "").strip()
    if not raw:
        return f"https://{GITHUB_DOT_COM}"
    if raw.startswith(("http://", "https://")):
        return parse_github_host(raw, allow_http=allow_http).web_base_url
    return f"https://{raw.lower().rstrip('/')}"


def api_base_url_for(
    host: Optional[str],
    explicit_api_base_url: Optional[str] = None,
    *,
    allow_http: bool = False,
) -> str:
    """REST base URL for github.com, GHE.com (data residency), or a GHES host."""
    if (explicit_api_base_url or "").strip():
        return validate_api_base_url(explicit_api_base_url, allow_http=allow_http)
    raw = (host or GITHUB_DOT_COM).strip()
    if raw.startswith(("http://", "https://")):
        return parse_github_host(raw, allow_http=allow_http).api_base_url
    normalized = raw.lower().rstrip("/")
    if normalized == GITHUB_DOT_COM:
        return "https://api.github.com"
    if normalized.endswith(".ghe.com"):
        return f"https://api.{normalized}"
    return f"https://{normalized}/api/v3"


def app_path_prefix_for(host: str) -> str:
    """GitHub.com and GHE.com mount Apps under /apps/; GHES mounts them under /github-apps/."""
    return "/github-apps/" if edition_for_host(host) == EDITION_GHES else "/apps/"


def app_html_url_for(host: str, slug: str, *, web_base_url: Optional[str] = None) -> str:
    base = (web_base_url or web_base_url_for(host)).rstrip("/")
    return f"{base}{app_path_prefix_for(host)}{slug.strip()}"


def install_url_for(host: str, slug: str, state: str, *, web_base_url: Optional[str] = None) -> str:
    return f"{app_html_url_for(host, slug, web_base_url=web_base_url)}/installations/new?state={state}"


def manifest_post_url_for(
    host: str, organization: Optional[str], state: str, *, web_base_url: Optional[str] = None
) -> str:
    base = (web_base_url or web_base_url_for(host)).rstrip("/")
    if organization:
        return f"{base}/organizations/{organization}/settings/apps/new?state={state}"
    return f"{base}/settings/apps/new?state={state}"


def user_profile_url_for(host: str, login: str, *, web_base_url: Optional[str] = None) -> str:
    base = (web_base_url or web_base_url_for(host)).rstrip("/")
    return f"{base}/{login.lstrip('@')}"


def repo_url_for(host: str, full_name: str, *, web_base_url: Optional[str] = None) -> str:
    base = (web_base_url or web_base_url_for(host)).rstrip("/")
    return f"{base}/{full_name.strip('/')}"


def pr_url_for(host: str, full_name: str, number: int, *, web_base_url: Optional[str] = None) -> str:
    return f"{repo_url_for(host, full_name, web_base_url=web_base_url)}/pull/{number}"


def issue_url_for(host: str, full_name: str, number: int, *, web_base_url: Optional[str] = None) -> str:
    return f"{repo_url_for(host, full_name, web_base_url=web_base_url)}/issues/{number}"


def commit_url_for(host: str, full_name: str, sha: str, *, web_base_url: Optional[str] = None) -> str:
    return f"{repo_url_for(host, full_name, web_base_url=web_base_url)}/commit/{sha}"


def branch_url_for(host: str, full_name: str, branch: str, *, web_base_url: Optional[str] = None) -> str:
    return f"{repo_url_for(host, full_name, web_base_url=web_base_url)}/tree/{branch}"
