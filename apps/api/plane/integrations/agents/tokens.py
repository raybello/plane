# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Scoped, expiring agent tokens (D3).

An agent token is an ordinary upstream APIToken owned by the agent's bot user, plus an
IntegrationAgentTokenScope row that limits it to some projects and endpoint groups. Upstream
authentication (expiry, is_active, last_used) is untouched. Scope is enforced by one hook:

- AgentTokenScopeMiddleware (listed in settings.MIDDLEWARE) runs process_view for every request
  that carries an X-Api-Key. When that key has a scope row, the route must belong to an allowed
  endpoint group, the workspace slug must be the token's workspace, and any project in the URL
  must be one of the token's projects. Otherwise the request is refused with 403 before the view
  runs. A key without a scope row is left alone, so ordinary API keys behave exactly as before.
- Integration views that find the project from something other than the URL (an identifier like
  PROJ-12) call project_scope_denial() once they know the project.

An agent token never acts as a workspace admin: its bot user is a plain member, and the
middleware refuses the token if someone promotes the bot.
"""

from datetime import timedelta
from typing import Iterable, List, Optional

from django.http import JsonResponse
from django.utils import timezone

from plane.db.models import APIToken, Project, WorkspaceMember
from plane.integrations.bot import ensure_bot_project_member
from plane.integrations.constants import AgentTokenScope
from plane.integrations.models import IntegrationAgentTokenScope

ADMIN_ROLE = 20
DEFAULT_EXPIRY_DAYS = 30
MAX_EXPIRY_DAYS = 365
ALL_SCOPES = [choice.value for choice in AgentTokenScope]

READ = frozenset({"GET", "HEAD", "OPTIONS"})
READ_WRITE = READ | {"POST", "PATCH"}

# Upstream /api/v1 routes by URL name. Several old routes share a name ("issue", "comment" ...),
# which is why the allowed methods matter.
UPSTREAM_ROUTES = {
    AgentTokenScope.WORK_ITEMS_READ: {
        "work-item-list": READ,
        "work-item-detail": READ,
        "work-item-by-identifier": READ,
        "issue": READ,
        "issue-by-identifier": READ,
        "work-item-activity-list": READ,
        "work-item-activity-detail": READ,
        "activity": READ,
        "work-item-link-list": READ,
        "work-item-link-detail": READ,
        "link": READ,
        "work-item-relation-list": READ,
    },
    AgentTokenScope.COMMENTS: {
        "work-item-comment-list": READ_WRITE,
        "work-item-comment-detail": READ_WRITE,
        "comment": READ_WRITE,
    },
}
# Every agent token may ask who it is.
ALWAYS_ALLOWED = {"users": READ}
INTEGRATIONS_MODULE = "plane.integrations."


class TokenScopeError(ValueError):
    pass


def clean_scopes(scopes) -> List[str]:
    if scopes is None:
        return list(ALL_SCOPES)
    if not isinstance(scopes, (list, tuple)) or not scopes:
        raise TokenScopeError(f"scopes must be a non-empty list of: {', '.join(ALL_SCOPES)}.")
    unknown = [scope for scope in scopes if scope not in ALL_SCOPES]
    if unknown:
        raise TokenScopeError(f"Unknown scope '{unknown[0]}'. Use any of: {', '.join(ALL_SCOPES)}.")
    return [scope for scope in ALL_SCOPES if scope in scopes]


def clean_expiry(expires_in_days) -> timedelta:
    if expires_in_days in (None, ""):
        return timedelta(days=DEFAULT_EXPIRY_DAYS)
    try:
        days = int(expires_in_days)
    except (TypeError, ValueError):
        raise TokenScopeError("expires_in_days must be a whole number of days.")
    if not 1 <= days <= MAX_EXPIRY_DAYS:
        raise TokenScopeError(f"expires_in_days must be between 1 and {MAX_EXPIRY_DAYS}.")
    return timedelta(days=days)


def create_agent_token(agent, *, projects: Iterable, scopes=None, expires_in_days=None, label="", created_by=None):
    """Create an APIToken for the agent's bot user with its scope row. Returns (token, scope)."""
    if not agent.is_active:
        raise TokenScopeError("This agent is deactivated; reactivate it before creating tokens.")
    projects = list(projects)
    if not projects:
        raise TokenScopeError("Choose at least one project the token may use (project_ids).")
    scopes = clean_scopes(scopes)
    expiry = clean_expiry(expires_in_days)

    # The bot must be a member of the token's projects for upstream permission checks to pass.
    for project in projects:
        ensure_bot_project_member(project, agent.bot_user)

    token = APIToken.objects.create(
        user=agent.bot_user,
        user_type=1,
        workspace_id=agent.workspace_id,
        label=(str(label or "").strip() or f"{agent.name} agent token")[:255],
        description=f"Agent token for {agent.name}",
        expired_at=timezone.now() + expiry,
    )
    scope = IntegrationAgentTokenScope.objects.create(
        token=token,
        agent=agent,
        workspace_id=agent.workspace_id,
        project_ids=[str(project.id) for project in projects],
        scopes=scopes,
        created_by=created_by,
    )
    return token, scope


def serialize_token(scope, *, include_secret: bool = False) -> dict:
    token = scope.token
    now = timezone.now()
    expired = bool(token.expired_at and token.expired_at <= now)
    data = {
        "id": str(token.id),
        "agent_id": str(scope.agent_id),
        "label": token.label,
        "token_hint": f"…{token.token[-4:]}",
        "project_ids": list(scope.project_ids or []),
        "scopes": list(scope.scopes or []),
        "created_at": token.created_at,
        "expired_at": token.expired_at,
        "last_used": token.last_used,
        "is_active": token.is_active,
        "status": "revoked" if not token.is_active else ("expired" if expired else "active"),
    }
    if include_secret:
        data["token"] = token.token
    return data


# --- enforcement ----------------------------------------------------------------


def scope_for_key(key: str) -> Optional[IntegrationAgentTokenScope]:
    if not key:
        return None
    return (
        IntegrationAgentTokenScope.objects.filter(token__token=key)
        .select_related("token", "workspace", "agent")
        .first()
    )


def request_scope(request) -> Optional[IntegrationAgentTokenScope]:
    """The scope the middleware attached to this request (DRF requests proxy to the Django one)."""
    return getattr(request, "agent_token_scope", None)


def project_scope_denial(request, project_id) -> Optional[str]:
    """An error message when the request's agent token may not touch project_id, else None."""
    scope = request_scope(request)
    if scope is None:
        return None
    if str(project_id) not in set(scope.project_ids or []):
        return (
            "This agent token isn't allowed to access that project. Ask a workspace admin for a token that includes it."
        )
    return None


def _route_group(view_func, url_name: Optional[str], method: str):
    """(group, allowed) for the route: group is None when no endpoint group covers it."""
    view_class = getattr(view_func, "view_class", None) or getattr(view_func, "cls", None)
    module = getattr(view_class or view_func, "__module__", "") or ""
    if module.startswith(INTEGRATIONS_MODULE):
        return AgentTokenScope.DEVELOPMENT, True
    if url_name in ALWAYS_ALLOWED:
        return "always", method in ALWAYS_ALLOWED[url_name]
    for group, routes in UPSTREAM_ROUTES.items():
        if url_name in routes:
            return group, method in routes[url_name]
    return None, False


def check_request(scope, request, view_func, view_kwargs) -> Optional[str]:
    """Why this scoped token may not make this request, or None when it may."""
    method = request.method.upper()
    match = getattr(request, "resolver_match", None)
    url_name = match.url_name if match else None
    group, method_ok = _route_group(view_func, url_name, method)
    if group is None:
        return (
            "This agent token can only call development, work item read and comment endpoints. "
            "Use a personal API key for anything else."
        )
    if group != "always" and group not in (scope.scopes or []):
        return f"This agent token doesn't include the '{group}' scope. Ask a workspace admin for a token with it."
    if not method_ok:
        return f"This agent token can't use {method} on this endpoint."

    slug = view_kwargs.get("slug")
    if slug is not None and slug != scope.workspace.slug:
        return "This agent token belongs to another workspace."

    if WorkspaceMember.objects.filter(
        workspace_id=scope.workspace_id, member_id=scope.token.user_id, role__gte=ADMIN_ROLE
    ).exists():
        return "Agent tokens can't act as a workspace admin. Make the agent's bot user a member again."

    project_id = view_kwargs.get("project_id")
    if project_id is None and view_kwargs.get("project_identifier"):
        project_id = (
            Project.objects.filter(
                workspace_id=scope.workspace_id, identifier__iexact=view_kwargs["project_identifier"]
            )
            .values_list("id", flat=True)
            .first()
        )
        if project_id is None:
            return "This agent token isn't allowed to access that project."
    if project_id is not None:
        return project_scope_denial(request, project_id)
    return None


class AgentTokenScopeMiddleware:
    """Refuses requests made with a scoped agent token outside its scope. See the module docstring."""

    header = "X-Api-Key"

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        key = request.headers.get(self.header)
        if not key:
            return None
        scope = scope_for_key(key)
        if scope is None:
            return None
        request.agent_token_scope = scope
        error = check_request(scope, request, view_func, view_kwargs)
        if error:
            return JsonResponse({"error": error}, status=403)
        return None
