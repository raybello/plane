# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Small, dependency-free GitHub REST client for GitHub Apps.

- App JWT (RS256) for /app endpoints.
- Installation tokens cached in Redis until shortly before they expire.
- Rate limits and 5xx raise retryable errors carrying a retry delay, so the
  Celery task can back off instead of sleeping in a worker.
- Works with github.com, GHE.com and GHES through the credentials' base URL.
"""

import logging
import time
from datetime import datetime, timezone as dt_timezone
from typing import Any, Dict, Iterator, Optional

import jwt
import requests

from plane.integrations.conf import GitHubAppCredentials, get_github_app_credentials
from plane.integrations.github.errors import (
    GitHubAuthError,
    GitHubError,
    GitHubNotConfigured,
    GitHubNotFound,
    GitHubRateLimited,
    GitHubRequestError,
    GitHubServerError,
)

logger = logging.getLogger("plane.integrations")

API_VERSION = "2022-11-28"
USER_AGENT = "plane-integrations"
DEFAULT_TIMEOUT = 20
TOKEN_SAFETY_MARGIN = 60  # seconds before expiry when a cached token is refreshed


def _redis():
    from plane.settings.redis import redis_instance

    return redis_instance()


def build_app_jwt(credentials: GitHubAppCredentials, now: Optional[int] = None) -> str:
    if not credentials.is_complete:
        raise GitHubNotConfigured("GitHub App credentials are not configured")
    now = int(now if now is not None else time.time())
    # iat is backdated 60s for clock drift; GitHub allows at most 10 minutes.
    payload = {"iat": now - 60, "exp": now + 540, "iss": str(credentials.app_id)}
    try:
        return jwt.encode(payload, credentials.private_key, algorithm="RS256")
    except (ValueError, TypeError, jwt.PyJWTError) as exc:
        raise GitHubNotConfigured(f"GitHub App private key is invalid: {exc}") from exc


def _parse_github_time(value: str) -> float:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt_timezone.utc).timestamp()


def raise_for_response(response: requests.Response) -> None:
    status = response.status_code
    if status < 400:
        return
    try:
        message = response.json().get("message", "") or response.text[:300]
    except ValueError:
        message = response.text[:300]

    headers = response.headers
    if status in (403, 429):
        retry_after = headers.get("Retry-After")
        if retry_after is not None:
            raise GitHubRateLimited(f"Secondary rate limit: {message}", status=status, retry_after=float(retry_after))
        if headers.get("X-RateLimit-Remaining") == "0":
            reset = float(headers.get("X-RateLimit-Reset", time.time() + 60))
            raise GitHubRateLimited(
                f"Rate limit exhausted: {message}", status=status, retry_after=max(reset - time.time(), 1)
            )
        if status == 429:
            raise GitHubRateLimited(f"Too many requests: {message}", status=status, retry_after=60)
    if status == 401:
        raise GitHubAuthError(f"Unauthorized: {message}", status=status)
    if status == 404:
        raise GitHubNotFound(f"Not found: {message}", status=status)
    if status >= 500:
        raise GitHubServerError(f"GitHub {status}: {message}", status=status, retry_after=30)
    raise GitHubRequestError(f"GitHub {status}: {message}", status=status)


class GitHubClient:
    """REST client authenticated as the App, an installation, or a user token."""

    def __init__(
        self,
        *,
        credentials: Optional[GitHubAppCredentials] = None,
        installation_id: Optional[int] = None,
        token: Optional[str] = None,
        session: Optional[requests.Session] = None,
    ):
        self.credentials = credentials or get_github_app_credentials()
        self.installation_id = installation_id
        self._static_token = token
        self.session = session or requests.Session()
        self.base_url = self.credentials.api_base_url.rstrip("/")

    # --- constructors -------------------------------------------------
    @classmethod
    def for_app(cls, **kwargs) -> "GitHubClient":
        return cls(**kwargs)

    @classmethod
    def for_installation(
        cls,
        installation,
        *,
        host: Optional[str] = None,
        api_base_url: Optional[str] = None,
        **kwargs,
    ) -> "GitHubClient":
        """Build a client for an IntegrationInstallation instance or raw installation_id."""
        if hasattr(installation, "external_installation_id"):
            installation_id = installation.external_installation_id
            host = host or installation.host
            api_base_url = api_base_url or installation.resolved_api_base_url
            web_base_url = installation.resolved_web_base_url
        else:
            installation_id = installation
            web_base_url = None
        if "credentials" not in kwargs and (host or api_base_url or web_base_url):
            kwargs["credentials"] = get_github_app_credentials(
                host=host, api_base_url=api_base_url, web_base_url=web_base_url
            )
        return cls(installation_id=installation_id, **kwargs)

    @classmethod
    def for_user_token(cls, token: str, **kwargs) -> "GitHubClient":
        return cls(token=token, **kwargs)

    # --- auth ---------------------------------------------------------
    def _token_cache_key(self) -> str:
        return f"integrations:github:{self.credentials.host}:installation:{self.installation_id}:token"

    def installation_token(self, force_refresh: bool = False) -> str:
        if self.installation_id is None:
            raise GitHubError("Client is not bound to an installation")
        key = self._token_cache_key()
        cache = _redis()
        if not force_refresh:
            cached = cache.get(key)
            if cached:
                return cached.decode() if isinstance(cached, bytes) else cached

        response = self.session.post(
            f"{self.base_url}/app/installations/{self.installation_id}/access_tokens",
            headers=self._headers(f"Bearer {build_app_jwt(self.credentials)}"),
            timeout=DEFAULT_TIMEOUT,
        )
        raise_for_response(response)
        body = response.json()
        token = body["token"]
        ttl = int(_parse_github_time(body["expires_at"]) - time.time() - TOKEN_SAFETY_MARGIN)
        if ttl > 0:
            cache.set(key, token, ex=ttl)
        return token

    def invalidate_installation_token(self) -> None:
        if self.installation_id is not None:
            _redis().delete(self._token_cache_key())

    def _authorization(self, path: str, force_refresh: bool = False) -> str:
        if self._static_token:
            return f"Bearer {self._static_token}"
        if self.installation_id is not None and not path.startswith("/app"):
            return f"Bearer {self.installation_token(force_refresh=force_refresh)}"
        return f"Bearer {build_app_jwt(self.credentials)}"

    def _headers(self, authorization: str) -> Dict[str, str]:
        return {
            "Accept": "application/vnd.github+json",
            "Authorization": authorization,
            "User-Agent": USER_AGENT,
            "X-GitHub-Api-Version": API_VERSION,
        }

    # --- requests -----------------------------------------------------
    def _url(self, path_or_url: str) -> str:
        if path_or_url.startswith("http"):
            return path_or_url
        return f"{self.base_url}/{path_or_url.lstrip('/')}"

    def request(self, method: str, path: str, **kwargs) -> requests.Response:
        url = self._url(path)
        api_path = "/" + url[len(self.base_url) :].lstrip("/") if url.startswith(self.base_url) else path
        kwargs.setdefault("timeout", DEFAULT_TIMEOUT)
        extra_headers = kwargs.pop("headers", {}) or {}

        for attempt in (0, 1):
            headers = {**self._headers(self._authorization(api_path, force_refresh=attempt == 1)), **extra_headers}
            try:
                response = self.session.request(method, url, headers=headers, **kwargs)
            except requests.RequestException as exc:
                raise GitHubServerError(f"Network error calling GitHub: {exc}", retry_after=15) from exc
            # A cached installation token can be revoked early; refresh once.
            if (
                response.status_code == 401
                and attempt == 0
                and self.installation_id is not None
                and not self._static_token
            ):
                self.invalidate_installation_token()
                continue
            raise_for_response(response)
            return response
        raise GitHubAuthError("Unauthorized after refreshing the installation token", status=401)

    def get(self, path: str, **kwargs) -> Any:
        return self._json(self.request("GET", path, **kwargs))

    def post(self, path: str, json: Any = None, **kwargs) -> Any:
        return self._json(self.request("POST", path, json=json, **kwargs))

    def patch(self, path: str, json: Any = None, **kwargs) -> Any:
        return self._json(self.request("PATCH", path, json=json, **kwargs))

    def put(self, path: str, json: Any = None, **kwargs) -> Any:
        return self._json(self.request("PUT", path, json=json, **kwargs))

    def delete(self, path: str, **kwargs) -> None:
        self.request("DELETE", path, **kwargs)

    @staticmethod
    def _json(response: requests.Response) -> Any:
        if response.status_code == 204 or not response.content:
            return None
        return response.json()

    def paginate(self, path: str, params: Optional[Dict[str, Any]] = None, item_key: Optional[str] = None) -> Iterator:
        """Yield items across pages, following the Link header.

        item_key handles endpoints that wrap lists, e.g. /installation/repositories -> "repositories".
        """
        params = {"per_page": 100, **(params or {})}
        url: Optional[str] = path
        while url:
            response = self.request("GET", url, params=params)
            body = response.json()
            items = body.get(item_key, []) if item_key else body
            yield from items
            url = response.links.get("next", {}).get("url")
            params = None  # the next URL already carries the query string

    # --- common calls -------------------------------------------------
    def get_installation(self) -> Dict[str, Any]:
        return self.get(f"/app/installations/{self.installation_id}")

    def list_installation_repositories(self) -> Iterator[Dict[str, Any]]:
        return self.paginate("/installation/repositories", item_key="repositories")
