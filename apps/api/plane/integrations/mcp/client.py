# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Pure-Python HTTP client for Plane's /api/v1/ development endpoints."""

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple


class PlaneAPIError(Exception):
    """Raised when the Plane public API returns an error or cannot be reached."""

    def __init__(self, status_code: int, message: str, payload: Any = None):
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.payload = payload


TransportFunc = Callable[[str, str, Dict[str, str], Optional[bytes], float], Tuple[int, bytes]]


def _default_transport(
    method: str, url: str, headers: Dict[str, str], body: Optional[bytes], timeout: float
) -> Tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except urllib.error.URLError as exc:
        raise PlaneAPIError(0, f"Could not reach Plane API: {exc.reason}") from exc


class PlaneDevelopmentClient:
    """Calls Plane's /api/v1/ work-item development endpoints using X-API-Key auth."""

    def __init__(
        self,
        host_url: Optional[str] = None,
        api_key: Optional[str] = None,
        *,
        timeout: float = 20.0,
        transport: Optional[TransportFunc] = None,
    ):
        self.host_url = (host_url if host_url is not None else os.environ.get("PLANE_API_HOST_URL", "")).strip()
        self.api_key = (api_key if api_key is not None else os.environ.get("PLANE_API_KEY", "")).strip()
        self.timeout = timeout
        self._transport = transport or _default_transport

    def _headers(self) -> Dict[str, str]:
        if not self.host_url:
            raise PlaneAPIError(0, "PLANE_API_HOST_URL is not configured.")
        if not self.api_key:
            raise PlaneAPIError(0, "PLANE_API_KEY is not configured.")
        return {
            "X-API-Key": self.api_key,
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "plane-development-mcp",
        }

    def _request(self, method: str, path: str, payload: Optional[Dict[str, Any]] = None) -> Any:
        headers = self._headers()
        url = f"{self.host_url.rstrip('/')}/{path.lstrip('/')}"
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        status_code, raw = self._transport(method, url, headers, body, self.timeout)

        parsed: Any = None
        if raw:
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                parsed = raw.decode("utf-8", errors="replace")

        if status_code >= 400:
            if isinstance(parsed, dict):
                message = str(parsed.get("error") or parsed.get("detail") or f"Plane API error ({status_code})")
                suggestions = [str(item) for item in parsed.get("suggestions") or []]
                if suggestions and "Did you mean" not in message:
                    message += f" Suggestions: {', '.join(suggestions)}."
            else:
                message = str(parsed or f"Plane API error ({status_code})")
            raise PlaneAPIError(status_code, message, payload=parsed)
        return parsed

    @staticmethod
    def _work_item_prefix(workspace_slug: str, project_id: Optional[str], work_item_id: str) -> str:
        """UUID route when project_id is given, else the identifier route (work_item_id is KEY-123 or a UUID)."""
        slug = urllib.parse.quote(workspace_slug.strip(), safe="")
        wid = urllib.parse.quote(work_item_id.strip(), safe="")
        if not project_id:
            return f"/api/v1/workspaces/{slug}/work-items/{wid}/development"
        pid = urllib.parse.quote(project_id.strip(), safe="")
        return f"/api/v1/workspaces/{slug}/projects/{pid}/work-items/{wid}/development"

    def list_development_items(
        self, workspace_slug: str, project_id: Optional[str], work_item_id: str
    ) -> Dict[str, Any]:
        prefix = self._work_item_prefix(workspace_slug, project_id, work_item_id)
        return self._request("GET", f"{prefix}/")

    def link_pr(
        self,
        workspace_slug: str,
        project_id: Optional[str],
        work_item_id: str,
        *,
        url: Optional[str] = None,
        repository: Optional[str] = None,
        number: Optional[int] = None,
        branch: Optional[str] = None,
        link_type: str = "closes",
    ) -> Dict[str, Any]:
        prefix = self._work_item_prefix(workspace_slug, project_id, work_item_id)
        body: Dict[str, Any] = {"link_type": link_type}
        if url:
            body["url"] = url
        if repository:
            body["repository"] = repository
        if number is not None:
            body["number"] = number
        if branch:
            body["branch"] = branch
            body["kind"] = "branch"
        return self._request("POST", f"{prefix}/links/", payload=body)

    def unlink_development_item(
        self, workspace_slug: str, project_id: Optional[str], work_item_id: str, link_id: str
    ) -> None:
        prefix = self._work_item_prefix(workspace_slug, project_id, work_item_id)
        lid = urllib.parse.quote(link_id.strip(), safe="")
        self._request("DELETE", f"{prefix}/links/{lid}/")

    def get_branch_name(self, workspace_slug: str, project_id: Optional[str], work_item_id: str) -> Dict[str, Any]:
        prefix = self._work_item_prefix(workspace_slug, project_id, work_item_id)
        return self._request("GET", f"{prefix}/branch-name/")

    # --- agent endpoints (AGENT_PLAN B1-B3); work_item is KEY-123 or a UUID ---------------------------

    def get_work_context(
        self,
        workspace_slug: str,
        work_item: str,
        *,
        sections: Optional[List[str]] = None,
        max_chars: Optional[int] = None,
        review_comments: Optional[bool] = None,
    ) -> Dict[str, Any]:
        slug = urllib.parse.quote(workspace_slug.strip(), safe="")
        wid = urllib.parse.quote(work_item.strip(), safe="")
        query: Dict[str, str] = {}
        if sections:
            query["sections"] = ",".join(sections)
        if max_chars is not None:
            query["max_chars"] = str(int(max_chars))
        if review_comments is not None:
            query["review_comments"] = "true" if review_comments else "false"
        suffix = f"?{urllib.parse.urlencode(query)}" if query else ""
        return self._request("GET", f"/api/v1/workspaces/{slug}/work-items/{wid}/context/{suffix}")

    def preview_links(self, workspace_slug: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        slug = urllib.parse.quote(workspace_slug.strip(), safe="")
        return self._request("POST", f"/api/v1/workspaces/{slug}/development/preview-links/", payload=payload)

    def start_work(self, workspace_slug: str, work_item: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        prefix = self._work_item_prefix(workspace_slug, None, work_item)
        return self._request("POST", f"{prefix}/start/", payload=payload)
