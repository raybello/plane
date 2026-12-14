# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""MCP streamable HTTP transport, served by the API at /api/integrations/mcp/ (AGENT_PLAN A3).

    POST /api/integrations/mcp/
    X-API-Key: plane_api_...            (or Authorization: Bearer plane_api_...)
    X-Workspace-Slug: <slug>            (default workspace for the tools)
    Content-Type: application/json
    Accept: application/json, text/event-stream

A stateless server: each POST carries one JSON-RPC message (or a batch) and gets a JSON reply, or
202 Accepted when it only carried notifications. There is no server-initiated SSE stream (GET is 405)
and no session (DELETE is 405).

Tool calls go to the /api/v1/ REST endpoints in-process (no network hop) with the caller's API key, so
they get exactly the REST endpoints' authentication, permissions, rate limits and agent token scopes.
"""

import json
import logging
import urllib.parse
from typing import Dict, Optional, Tuple

from django.conf import settings
from django.http import HttpResponse, JsonResponse
from django.test.client import RequestFactory
from django.urls import Resolver404, resolve
from django.views.decorators.csrf import csrf_exempt
from rest_framework.exceptions import AuthenticationFailed

from plane.api.middleware.api_authentication import APIKeyAuthentication
from plane.db.models import WorkspaceMember
from plane.integrations.agents.tokens import AgentTokenScopeMiddleware
from plane.integrations.mcp.client import PlaneDevelopmentClient
from plane.integrations.mcp.server import INVALID_REQUEST, PARSE_ERROR, SUPPORTED_PROTOCOL_VERSIONS, MCPServer

logger = logging.getLogger("plane.integrations")

WORKSPACE_HEADERS = ("X-Workspace-Slug", "X-Plane-Workspace-Slug")
INTERNAL_HOST_URL = "http://plane-api.internal"
MAX_BODY_BYTES = 2 * 1024 * 1024
AUTH_ERROR = -32001


def _jsonrpc_error(code: int, message: str, status: int, headers: Optional[Dict[str, str]] = None) -> JsonResponse:
    response = JsonResponse({"jsonrpc": "2.0", "id": None, "error": {"code": code, "message": message}}, status=status)
    for key, value in (headers or {}).items():
        response[key] = value
    return response


class InProcessTransport:
    """A PlaneDevelopmentClient transport that dispatches to the API's own URL routes without a network hop."""

    def __init__(self, request):
        self.meta = {
            key: request.META[key]
            for key in ("HTTP_HOST", "SERVER_NAME", "SERVER_PORT", "REMOTE_ADDR", "HTTP_X_FORWARDED_FOR")
            if request.META.get(key)
        }
        self.secure = request.is_secure()
        self.factory = RequestFactory()
        self.scope_check = AgentTokenScopeMiddleware(lambda request: None)

    def __call__(
        self, method: str, url: str, headers: Dict[str, str], body: Optional[bytes], timeout: float
    ) -> Tuple[int, bytes]:
        parts = urllib.parse.urlsplit(url)
        path = parts.path
        try:
            match = resolve(path)
        except Resolver404:
            return 404, json.dumps({"error": f"No API route for {path}."}).encode()
        extra = {f"HTTP_{key.upper().replace('-', '_')}": value for key, value in headers.items()}
        extra.pop("HTTP_CONTENT_TYPE", None)
        extra.update(self.meta)
        request = self.factory.generic(
            method,
            f"{path}?{parts.query}" if parts.query else path,
            data=body or b"",
            content_type="application/json",
            secure=self.secure,
            **extra,
        )
        request.resolver_match = match
        # Middleware doesn't run for in-process calls: apply the scoped agent token check (D3) the same way.
        response = self.scope_check.process_view(request, match.func, match.args, match.kwargs)
        if response is None:
            response = match.func(request, *match.args, **match.kwargs)
        if hasattr(response, "render") and callable(response.render):
            response = response.render()
        return response.status_code, bytes(response.content or b"")


def _token(request) -> Optional[str]:
    token = request.headers.get("X-API-Key")
    if token:
        return token.strip()
    authorization = request.headers.get("Authorization") or ""
    scheme, _, value = authorization.partition(" ")
    if scheme.lower() == "bearer" and value.strip():
        return value.strip()
    return None


def _origin_allowed(request) -> bool:
    """Reject browser cross-site requests (DNS rebinding): an Origin must be this host or the web app."""
    origin = request.headers.get("Origin")
    if not origin:
        return True
    origin_host = urllib.parse.urlsplit(origin).netloc.lower()
    allowed = {request.get_host().lower()}
    for base in (getattr(settings, "WEB_URL", None), getattr(settings, "APP_BASE_URL", None)):
        if base:
            allowed.add(urllib.parse.urlsplit(base).netloc.lower())
    return origin_host in allowed


@csrf_exempt
def mcp_endpoint(request):
    if request.method != "POST":
        response = HttpResponse(status=405)
        response["Allow"] = "POST"
        return response
    if not _origin_allowed(request):
        return _jsonrpc_error(INVALID_REQUEST, "Origin not allowed.", 403)

    token = _token(request)
    if not token:
        return _jsonrpc_error(
            AUTH_ERROR,
            "Authentication required: send your Plane API key as 'X-API-Key: plane_api_…' or "
            "'Authorization: Bearer plane_api_…' (create one in Profile settings → API tokens).",
            401,
            {"WWW-Authenticate": 'Bearer realm="plane"'},
        )
    try:
        user, token = APIKeyAuthentication().validate_api_token(token)
    except AuthenticationFailed:
        return _jsonrpc_error(
            AUTH_ERROR, "That API key isn't valid (or has expired).", 401, {"WWW-Authenticate": 'Bearer realm="plane"'}
        )
    request.api_key_authenticated = True  # for the API token request log

    slug = next((request.headers.get(name) for name in WORKSPACE_HEADERS if request.headers.get(name)), None)
    slug = (slug or request.GET.get("workspace") or "").strip()
    if not slug:
        return _jsonrpc_error(
            INVALID_REQUEST,
            "Missing workspace: send the 'X-Workspace-Slug: <slug>' header (the first part of your Plane URLs).",
            400,
        )
    if not WorkspaceMember.objects.filter(workspace__slug=slug, member=user, is_active=True).exists():
        return _jsonrpc_error(
            AUTH_ERROR, f"You aren't a member of workspace '{slug}'. Check the X-Workspace-Slug header.", 403
        )

    version = request.headers.get("MCP-Protocol-Version")
    if version and version not in SUPPORTED_PROTOCOL_VERSIONS:
        return _jsonrpc_error(
            INVALID_REQUEST,
            f"Unsupported MCP-Protocol-Version {version}. Supported: {', '.join(SUPPORTED_PROTOCOL_VERSIONS)}.",
            400,
        )

    if len(request.body or b"") > MAX_BODY_BYTES:
        return _jsonrpc_error(INVALID_REQUEST, "Request body too large.", 413)
    try:
        payload = json.loads(request.body or b"")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return _jsonrpc_error(PARSE_ERROR, "Parse error: the body must be a JSON-RPC message.", 400)

    client = PlaneDevelopmentClient(host_url=INTERNAL_HOST_URL, api_key=token, transport=InProcessTransport(request))
    reply = MCPServer(client=client, workspace_slug=slug).handle_payload(payload)
    if reply is None:
        return HttpResponse(status=202)
    return JsonResponse(reply, safe=False)
