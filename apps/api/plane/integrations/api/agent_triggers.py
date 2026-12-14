# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Agent triggers (AGENT_PLAN C1, C3): subscriptions, loop-guard settings, the dispatch log and re-runs.

Session auth (/api/integrations/):
  GET              workspaces/<slug>/agent-triggers/                                   overview (admin)
  GET/PATCH        workspaces/<slug>/projects/<project_id>/agent-triggers/settings/   (admin)
  GET/POST         workspaces/<slug>/projects/<project_id>/agent-triggers/subscriptions/   (admin)
  GET/PATCH/DELETE workspaces/<slug>/projects/<project_id>/agent-triggers/subscriptions/<pk>/   (admin)
  GET              workspaces/<slug>/agent-triggers/dispatches/?project_id=&status=&subscription_id=&page=
  GET              workspaces/<slug>/agent-triggers/dispatches/<pk>/
  POST             workspaces/<slug>/agent-triggers/dispatches/<pk>/replay/
  POST             workspaces/<slug>/agent-triggers/dispatches/replay-failed/
  GET/POST         workspaces/<slug>/work-items/<KEY-123>/agent-dispatch/   loop state / manual re-run (members)

X-API-Key (/api/v1/):
  GET workspaces/<slug>/projects/<project_id>/agent-subscriptions/   settings and subscriptions (no secrets)
  GET workspaces/<slug>/work-items/<KEY-123>/agent-dispatch/          loop state of a work item
"""

from django.db import transaction
from django.db.models import Count, Q
from django.urls import path
from rest_framework import status
from rest_framework.response import Response

from plane.api.views.base import BaseAPIView
from plane.db.models import Project, ProjectMember
from plane.integrations.agents import events
from plane.integrations.agents.access import AccessDenied, work_item_for
from plane.integrations.agents.dispatch import (
    RedispatchError,
    agents_for,
    can_replay,
    dispatch_queryset,
    loop_state,
    redispatch,
    replay_dispatch,
    serialize_dispatch,
)
from plane.integrations.agents.resolve import WorkItemNotFound
from plane.integrations.agents.subscriptions import (
    SUBSCRIBABLE_EVENTS,
    SubscriptionError,
    save_subscription,
    serialize_settings,
    serialize_subscription,
    trigger_settings,
    update_settings,
)
from plane.integrations.agents.tokens import project_scope_denial
from plane.integrations.api.views import ADMIN, SessionAPIView, forbidden, workspace_role
from plane.integrations.constants import AgentDispatchStatus, AgentTargetType
from plane.integrations.models import (
    IntegrationAgentDispatch,
    IntegrationAgentSubscription,
    IntegrationAgentTriggerSettings,
    IntegrationRepository,
)

MAX_PER_PAGE = 100
DEFAULT_PER_PAGE = 25
BULK_REPLAY_LIMIT = 200
GUEST = 5


def _error(message: str, code=status.HTTP_400_BAD_REQUEST) -> Response:
    return Response({"error": message}, status=code)


def _int(value, default, low, high):
    try:
        return min(max(int(value), low), high)
    except (TypeError, ValueError):
        return default


def _admin_workspace(request, slug):
    workspace, role = workspace_role(request.user, slug)
    return workspace if role == ADMIN else None


def _project(workspace, project_id):
    return Project.objects.filter(workspace=workspace, pk=project_id, archived_at__isnull=True).first()


def _project_not_found():
    return _error("Project not found in this workspace.", status.HTTP_404_NOT_FOUND)


class WorkspaceAgentTriggersEndpoint(SessionAPIView):
    """Overview for the Agent triggers tab: projects with their settings, and the choices for the form."""

    def get(self, request, slug):
        workspace = _admin_workspace(request, slug)
        if workspace is None:
            return forbidden()
        projects = Project.objects.filter(workspace=workspace, archived_at__isnull=True).order_by("name")
        settings_by_project = {
            row.project_id: row for row in IntegrationAgentTriggerSettings.objects.filter(workspace=workspace)
        }
        subscription_counts = dict(
            IntegrationAgentSubscription.objects.filter(workspace=workspace)
            .values("project_id")
            .annotate(n=Count("id"))
            .values_list("project_id", "n")
        )
        failing_counts = dict(
            IntegrationAgentDispatch.objects.filter(workspace=workspace, status=AgentDispatchStatus.DEAD)
            .values("project_id")
            .annotate(n=Count("id"))
            .values_list("project_id", "n")
        )
        result = []
        for project in projects:
            row = settings_by_project.get(project.id) or trigger_settings(project)
            result.append(
                {
                    "id": str(project.id),
                    "name": project.name,
                    "identifier": project.identifier,
                    "settings": serialize_settings(row),
                    "subscription_count": subscription_counts.get(project.id, 0),
                    "dead_dispatch_count": failing_counts.get(project.id, 0),
                }
            )
        repositories = sorted(
            IntegrationRepository.objects.filter(workspace=workspace, removed_at__isnull=True).values_list(
                "full_name", flat=True
            ),
            key=str.lower,
        )
        return Response(
            {
                "projects": result,
                "agents": agents_for(workspace),
                "repositories": repositories,
                "events": SUBSCRIBABLE_EVENTS,
                "target_types": list(AgentTargetType.values),
            }
        )


class ProjectAgentTriggerSettingsEndpoint(SessionAPIView):
    def get(self, request, slug, project_id):
        workspace = _admin_workspace(request, slug)
        if workspace is None:
            return forbidden()
        project = _project(workspace, project_id)
        if project is None:
            return _project_not_found()
        return Response(serialize_settings(trigger_settings(project)))

    def patch(self, request, slug, project_id):
        workspace = _admin_workspace(request, slug)
        if workspace is None:
            return forbidden()
        project = _project(workspace, project_id)
        if project is None:
            return _project_not_found()
        try:
            row = update_settings(project, request.data, user=request.user)
        except SubscriptionError as exc:
            return _error(str(exc))
        return Response(serialize_settings(row))


class ProjectAgentSubscriptionsEndpoint(SessionAPIView):
    def get(self, request, slug, project_id):
        workspace = _admin_workspace(request, slug)
        if workspace is None:
            return forbidden()
        project = _project(workspace, project_id)
        if project is None:
            return _project_not_found()
        subs = IntegrationAgentSubscription.objects.filter(project=project)
        return Response([serialize_subscription(sub) for sub in subs])

    def post(self, request, slug, project_id):
        workspace = _admin_workspace(request, slug)
        if workspace is None:
            return forbidden()
        project = _project(workspace, project_id)
        if project is None:
            return _project_not_found()
        try:
            sub, secret = save_subscription(project, request.data, user=request.user)
        except SubscriptionError as exc:
            return _error(str(exc))
        return Response(serialize_subscription(sub, secret=secret), status=status.HTTP_201_CREATED)


class ProjectAgentSubscriptionDetailEndpoint(SessionAPIView):
    def _subscription(self, request, slug, project_id, pk):
        workspace = _admin_workspace(request, slug)
        if workspace is None:
            return None, None, forbidden()
        project = _project(workspace, project_id)
        if project is None:
            return None, None, _project_not_found()
        sub = IntegrationAgentSubscription.objects.filter(project=project, pk=pk).first()
        if sub is None:
            return None, None, _error("Subscription not found.", status.HTTP_404_NOT_FOUND)
        return project, sub, None

    def get(self, request, slug, project_id, pk):
        _, sub, error = self._subscription(request, slug, project_id, pk)
        return error or Response(serialize_subscription(sub))

    def patch(self, request, slug, project_id, pk):
        project, sub, error = self._subscription(request, slug, project_id, pk)
        if error:
            return error
        try:
            sub, secret = save_subscription(project, request.data, instance=sub, user=request.user)
        except SubscriptionError as exc:
            return _error(str(exc))
        return Response(serialize_subscription(sub, secret=secret))

    def delete(self, request, slug, project_id, pk):
        _, sub, error = self._subscription(request, slug, project_id, pk)
        if error:
            return error
        sub.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


def filter_dispatches(workspace, params):
    queryset = dispatch_queryset().filter(workspace=workspace)
    project_id = params.get("project_id")
    if project_id:
        queryset = queryset.filter(project_id=project_id)
    statuses = [value for value in (params.get("status") or "").split(",") if value in AgentDispatchStatus.values]
    if statuses:
        queryset = queryset.filter(status__in=statuses)
    if params.get("subscription_id"):
        queryset = queryset.filter(subscription_id=params["subscription_id"])
    if params.get("event") in events.EVENTS:
        queryset = queryset.filter(event=params["event"])
    return queryset


def _uuid_params_ok(params) -> bool:
    import uuid

    for key in ("project_id", "subscription_id"):
        value = params.get(key)
        if value:
            try:
                uuid.UUID(str(value))
            except ValueError:
                return False
    return True


class WorkspaceAgentDispatchesEndpoint(SessionAPIView):
    def get(self, request, slug):
        workspace = _admin_workspace(request, slug)
        if workspace is None:
            return forbidden()
        if not _uuid_params_ok(request.query_params):
            return _error("project_id and subscription_id must be UUIDs.")
        queryset = filter_dispatches(workspace, request.query_params)
        per_page = _int(request.query_params.get("per_page"), DEFAULT_PER_PAGE, 1, MAX_PER_PAGE)
        page = _int(request.query_params.get("page"), 1, 1, 100_000)
        total = queryset.count()
        rows = list(queryset.defer("payload", "event_data")[(page - 1) * per_page : page * per_page])
        return Response(
            {
                "results": [serialize_dispatch(row) for row in rows],
                "count": total,
                "page": page,
                "per_page": per_page,
                "total_pages": max((total + per_page - 1) // per_page, 1),
            }
        )


class WorkspaceAgentDispatchDetailEndpoint(SessionAPIView):
    def get(self, request, slug, pk):
        workspace = _admin_workspace(request, slug)
        if workspace is None:
            return forbidden()
        dispatch = dispatch_queryset().filter(workspace=workspace, pk=pk).first()
        if dispatch is None:
            return _error("Dispatch not found.", status.HTTP_404_NOT_FOUND)
        return Response(serialize_dispatch(dispatch, detail=True))


class WorkspaceAgentDispatchReplayEndpoint(SessionAPIView):
    def post(self, request, slug, pk):
        workspace = _admin_workspace(request, slug)
        if workspace is None:
            return forbidden()
        with transaction.atomic():
            dispatch = IntegrationAgentDispatch.objects.select_for_update().filter(workspace=workspace, pk=pk).first()
            if dispatch is None:
                return _error("Dispatch not found.", status.HTTP_404_NOT_FOUND)
            if dispatch.status == AgentDispatchStatus.SKIPPED:
                return _error(
                    "A loop guard skipped this dispatch, so there is nothing to resend. Use Re-run agent on the "
                    "work item instead.",
                    status.HTTP_409_CONFLICT,
                )
            if not can_replay(dispatch):
                return _error("This dispatch is being sent right now.", status.HTTP_409_CONFLICT)
            replay_dispatch(dispatch, rebuild=bool(request.data.get("rebuild")))
        dispatch = dispatch_queryset().get(pk=dispatch.pk)
        return Response(serialize_dispatch(dispatch), status=status.HTTP_202_ACCEPTED)


class WorkspaceAgentDispatchBulkReplayEndpoint(SessionAPIView):
    def post(self, request, slug):
        workspace = _admin_workspace(request, slug)
        if workspace is None:
            return forbidden()
        queryset = IntegrationAgentDispatch.objects.filter(
            workspace=workspace, status__in=[AgentDispatchStatus.FAILED, AgentDispatchStatus.DEAD]
        )
        project_id = request.data.get("project_id")
        if project_id:
            if not _uuid_params_ok({"project_id": project_id}):
                return _error("project_id must be a UUID.")
            queryset = queryset.filter(project_id=project_id)
        count = 0
        with transaction.atomic():
            for dispatch in queryset.order_by("created_at")[:BULK_REPLAY_LIMIT]:
                replay_dispatch(dispatch)
                count += 1
        return Response({"replayed": count}, status=status.HTTP_202_ACCEPTED)


def _work_item(request, slug, work_item, *, write=False):
    try:
        return work_item_for(request.user, slug, work_item, write=write, request=request), None
    except WorkItemNotFound as exc:
        return None, Response(exc.as_dict(), status=status.HTTP_404_NOT_FOUND)
    except AccessDenied as exc:
        return None, _error(exc.message, exc.status)


class WorkItemAgentDispatchEndpoint(SessionAPIView):
    """GET: loop-guard counters and recent dispatches. POST {event?, subscription_id?}: re-run the agent."""

    def get(self, request, slug, work_item):
        issue, error = _work_item(request, slug, work_item)
        if error:
            return error
        return Response(loop_state(issue))

    def post(self, request, slug, work_item):
        issue, error = _work_item(request, slug, work_item, write=True)
        if error:
            return error
        subscription_id = request.data.get("subscription_id") or None
        if subscription_id and not _uuid_params_ok({"subscription_id": subscription_id}):
            return _error("subscription_id must be a UUID.")
        try:
            rows = redispatch(
                issue, request.user, event=request.data.get("event") or None, subscription_id=subscription_id
            )
        except RedispatchError as exc:
            return _error(exc.message, exc.status)
        rows = list(dispatch_queryset().filter(pk__in=[row.pk for row in rows]))
        return Response(
            {"dispatches": [serialize_dispatch(row) for row in rows], **loop_state(issue)},
            status=status.HTTP_202_ACCEPTED,
        )


# --- X-API-Key ------------------------------------------------------------------------------


class ProjectAgentSubscriptionsPublicAPIEndpoint(BaseAPIView):
    def get(self, request, slug, project_id):
        workspace, role = workspace_role(request.user, slug)
        if workspace is None:
            return _error("You don't have permission to access this workspace.", status.HTTP_403_FORBIDDEN)
        project = _project(workspace, project_id)
        if project is None:
            return _project_not_found()
        denial = project_scope_denial(request, project.id)
        if denial:
            return _error(denial, status.HTTP_403_FORBIDDEN)
        is_member = ProjectMember.objects.filter(
            Q(role__gte=GUEST), project=project, member=request.user, is_active=True
        ).exists()
        if not is_member and role != ADMIN:
            return _error(
                f"You aren't a member of project {project.identifier}. Ask a project admin to add you.",
                status.HTTP_403_FORBIDDEN,
            )
        subs = IntegrationAgentSubscription.objects.filter(project=project)
        return Response(
            {
                "settings": serialize_settings(trigger_settings(project)),
                "subscriptions": [serialize_subscription(sub) for sub in subs],
            }
        )


class WorkItemAgentDispatchPublicAPIEndpoint(BaseAPIView):
    def get(self, request, slug, work_item):
        issue, error = _work_item(request, slug, work_item)
        if error:
            return error
        return Response(loop_state(issue))


public_urlpatterns = [
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/agent-subscriptions/",
        ProjectAgentSubscriptionsPublicAPIEndpoint.as_view(http_method_names=["get"]),
        name="public-project-agent-subscriptions",
    ),
    path(
        "workspaces/<str:slug>/work-items/<str:work_item>/agent-dispatch/",
        WorkItemAgentDispatchPublicAPIEndpoint.as_view(http_method_names=["get"]),
        name="public-work-item-agent-dispatch",
    ),
]

urlpatterns = [
    path(
        "workspaces/<str:slug>/agent-triggers/",
        WorkspaceAgentTriggersEndpoint.as_view(),
        name="integrations-ws-agent-triggers",
    ),
    path(
        "workspaces/<str:slug>/agent-triggers/dispatches/",
        WorkspaceAgentDispatchesEndpoint.as_view(),
        name="integrations-ws-agent-dispatches",
    ),
    path(
        "workspaces/<str:slug>/agent-triggers/dispatches/replay-failed/",
        WorkspaceAgentDispatchBulkReplayEndpoint.as_view(),
        name="integrations-ws-agent-dispatches-replay",
    ),
    path(
        "workspaces/<str:slug>/agent-triggers/dispatches/<uuid:pk>/",
        WorkspaceAgentDispatchDetailEndpoint.as_view(),
        name="integrations-ws-agent-dispatch",
    ),
    path(
        "workspaces/<str:slug>/agent-triggers/dispatches/<uuid:pk>/replay/",
        WorkspaceAgentDispatchReplayEndpoint.as_view(),
        name="integrations-ws-agent-dispatch-replay",
    ),
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/agent-triggers/settings/",
        ProjectAgentTriggerSettingsEndpoint.as_view(),
        name="integrations-project-agent-trigger-settings",
    ),
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/agent-triggers/subscriptions/",
        ProjectAgentSubscriptionsEndpoint.as_view(),
        name="integrations-project-agent-subscriptions",
    ),
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/agent-triggers/subscriptions/<uuid:pk>/",
        ProjectAgentSubscriptionDetailEndpoint.as_view(),
        name="integrations-project-agent-subscription",
    ),
    path(
        "workspaces/<str:slug>/work-items/<str:work_item>/agent-dispatch/",
        WorkItemAgentDispatchEndpoint.as_view(),
        name="integrations-work-item-agent-dispatch",
    ),
]
