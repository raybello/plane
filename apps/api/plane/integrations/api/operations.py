# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Operations API (F1.8): the instance health page in God Mode and the workspace
admin tools (resync, sync errors, reset)."""

import json

from django.db import transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.response import Response

from plane.integrations import operations
from plane.integrations.api.views import ADMIN, SessionAPIView, forbidden, serialize_installation, workspace_role
from plane.integrations.constants import DeliveryStatus
from plane.integrations.github.client import GitHubClient
from plane.integrations.github.errors import GitHubError
from plane.integrations.github.installations import sync_repositories
from plane.integrations.models import IntegrationInstallation, SyncRecord, WebhookDelivery
from plane.integrations.tasks import replay_delivery, resync_installation_pull_requests
from plane.integrations.workitems import work_item_key
from plane.license.api.permissions import InstanceAdminPermission

MAX_PER_PAGE = 100
DEFAULT_PER_PAGE = 25
PAYLOAD_PREVIEW_BYTES = 20_000


def _github_error(exc: GitHubError) -> Response:
    return Response({"error": f"GitHub error: {exc}"}, status=status.HTTP_502_BAD_GATEWAY)


def _int(value, default, low, high):
    try:
        return min(max(int(value), low), high)
    except (TypeError, ValueError):
        return default


def serialize_delivery(delivery: WebhookDelivery, logins=None, detail=False):
    data = {
        "id": str(delivery.id),
        "delivery_id": delivery.delivery_id,
        "event": delivery.event,
        "action": delivery.action,
        "host": delivery.host,
        "status": delivery.status,
        "attempts": delivery.attempts,
        "external_installation_id": delivery.external_installation_id,
        "account_login": (logins or {}).get(delivery.external_installation_id),
        "last_error": delivery.last_error if detail else delivery.last_error[:300],
        "created_at": delivery.created_at,
        "updated_at": delivery.updated_at,
        "processed_at": delivery.processed_at,
        "can_replay": operations.can_replay(delivery),
    }
    if detail:
        payload = json.dumps(delivery.payload or {}, indent=2, sort_keys=True)
        data["summary"] = operations.payload_summary(delivery)
        data["payload"] = payload[:PAYLOAD_PREVIEW_BYTES]
        data["payload_truncated"] = len(payload) > PAYLOAD_PREVIEW_BYTES
    return data


# --- God Mode: health page ---------------------------------------------------------


class AdminSessionAPIView(SessionAPIView):
    permission_classes = [InstanceAdminPermission]


class IntegrationHealthEndpoint(AdminSessionAPIView):
    def get(self, request):
        return Response(operations.health_summary())

    def patch(self, request):
        if "retention_days" not in request.data:
            return Response({"error": "Nothing to update"}, status=status.HTTP_400_BAD_REQUEST)
        try:
            days = int(request.data.get("retention_days"))
        except (TypeError, ValueError):
            return Response({"error": "retention_days must be a number"}, status=status.HTTP_400_BAD_REQUEST)
        if not 1 <= days <= operations.MAX_RETENTION_DAYS:
            return Response(
                {"error": f"Keep deliveries for 1 to {operations.MAX_RETENTION_DAYS} days."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        operations.set_retention_days(days)
        return Response(operations.health_summary())


class DeliveryListEndpoint(AdminSessionAPIView):
    def get(self, request):
        queryset = operations.filter_deliveries(request.query_params)
        per_page = _int(request.query_params.get("per_page"), DEFAULT_PER_PAGE, 1, MAX_PER_PAGE)
        page = _int(request.query_params.get("page"), 1, 1, 100_000)
        total = queryset.count()
        rows = list(queryset.defer("payload")[(page - 1) * per_page : page * per_page])
        logins = operations.installation_logins(row.external_installation_id for row in rows)
        return Response(
            {
                "results": [serialize_delivery(row, logins) for row in rows],
                "count": total,
                "page": page,
                "per_page": per_page,
                "total_pages": max((total + per_page - 1) // per_page, 1),
            }
        )


class DeliveryDetailEndpoint(AdminSessionAPIView):
    def get(self, request, pk):
        delivery = WebhookDelivery.objects.filter(pk=pk).first()
        if delivery is None:
            return Response({"error": "Delivery not found"}, status=status.HTTP_404_NOT_FOUND)
        logins = operations.installation_logins([delivery.external_installation_id])
        return Response(serialize_delivery(delivery, logins, detail=True))


class DeliveryReplayEndpoint(AdminSessionAPIView):
    def post(self, request, pk):
        with transaction.atomic():
            delivery = WebhookDelivery.objects.select_for_update().filter(pk=pk).first()
            if delivery is None:
                return Response({"error": "Delivery not found"}, status=status.HTTP_404_NOT_FOUND)
            if not operations.can_replay(delivery):
                return Response(
                    {"error": "This delivery is being processed right now."}, status=status.HTTP_409_CONFLICT
                )
            replay_delivery(delivery)
        return Response(serialize_delivery(delivery), status=status.HTTP_202_ACCEPTED)


class DeliveryBulkReplayEndpoint(AdminSessionAPIView):
    def post(self, request):
        statuses = request.data.get("statuses") or [DeliveryStatus.FAILED, DeliveryStatus.DEAD]
        if isinstance(statuses, str):
            statuses = [statuses]
        allowed = {DeliveryStatus.FAILED, DeliveryStatus.DEAD}
        if not statuses or any(value not in allowed for value in statuses):
            return Response(
                {"error": "Only failed and dead deliveries can be replayed in bulk."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        with transaction.atomic():
            count = operations.bulk_replay(list(statuses))
        return Response({"replayed": count}, status=status.HTTP_202_ACCEPTED)


class DeliveryPruneEndpoint(AdminSessionAPIView):
    def post(self, request):
        return Response({"deleted": operations.prune_deliveries(), "retention_days": operations.retention_days()})


class GitHubHookDeliveriesEndpoint(AdminSessionAPIView):
    """GitHub's own delivery log for the App webhook, so deliveries that never reached Plane are visible."""

    def get(self, request):
        try:
            data = operations.github_deliveries(
                GitHubClient.for_app(),
                per_page=_int(request.query_params.get("per_page"), 50, 1, 100),
                cursor=request.query_params.get("cursor") or None,
            )
        except GitHubError as exc:
            return _github_error(exc)
        return Response(data)


class GitHubHookRedeliverEndpoint(AdminSessionAPIView):
    def post(self, request, hook_delivery_id):
        try:
            operations.redeliver(GitHubClient.for_app(), hook_delivery_id)
        except GitHubError as exc:
            return _github_error(exc)
        return Response({"redelivered": hook_delivery_id}, status=status.HTTP_202_ACCEPTED)


class GitHubHookTestEndpoint(AdminSessionAPIView):
    def post(self, request):
        try:
            result = operations.send_test_delivery(GitHubClient.for_app())
        except GitHubError as exc:
            return _github_error(exc)
        if not result:
            return Response(
                {"error": "GitHub has no deliveries to resend yet. Install the App on an account first."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response({"redelivered": result}, status=status.HTTP_202_ACCEPTED)


class RateLimitEndpoint(AdminSessionAPIView):
    MAX_INSTALLATIONS = 50

    def get(self, request):
        rows = IntegrationInstallation.objects.select_related("workspace").order_by("account_login", "created_at")
        unique_installations = []
        workspaces_by_ext_id = {}
        for installation in rows:
            ext_id = installation.external_installation_id
            if ext_id not in workspaces_by_ext_id:
                if len(unique_installations) >= self.MAX_INSTALLATIONS:
                    continue
                unique_installations.append(installation)
                workspaces_by_ext_id[ext_id] = [installation.workspace.slug]
            elif installation.workspace.slug not in workspaces_by_ext_id[ext_id]:
                workspaces_by_ext_id[ext_id].append(installation.workspace.slug)
        results = []
        for installation in unique_installations:
            entry = operations.rate_limit_for(installation)
            slugs = workspaces_by_ext_id[installation.external_installation_id]
            entry["workspace"] = ", ".join(slugs)
            entry["workspaces"] = slugs
            results.append(entry)
        return Response({"installations": results})


# --- Workspace admin: resync, sync errors, reset --------------------------------------


def _admin_workspace(request, slug):
    workspace, role = workspace_role(request.user, slug)
    return workspace if role == ADMIN else None


class InstallationResyncEndpoint(SessionAPIView):
    def post(self, request, slug, pk):
        workspace = _admin_workspace(request, slug)
        if workspace is None:
            return forbidden()
        installation = IntegrationInstallation.objects.filter(workspace=workspace, pk=pk).first()
        if installation is None:
            return Response({"error": "Installation not found"}, status=status.HTTP_404_NOT_FOUND)
        if installation.suspended_at:
            return Response({"error": "This installation is suspended on GitHub."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            repositories = sync_repositories(installation)
        except GitHubError as exc:
            return _github_error(exc)
        now = timezone.now().isoformat()
        include_prs = bool(request.data.get("pull_requests", True))
        operations.set_resync_status(
            installation,
            started_at=now,
            repositories=repositories,
            status="queued" if include_prs else "done",
            finished_at=None if include_prs else now,
            pull_requests=None,
            error="",
        )
        if include_prs:
            installation_id = str(installation.id)
            transaction.on_commit(lambda: resync_installation_pull_requests.delay(installation_id))
        installation.refresh_from_db()
        return Response(serialize_installation(installation), status=status.HTTP_202_ACCEPTED)


def serialize_sync_error(record: SyncRecord):
    entity = record.entity
    issue = record.issue
    return {
        "id": str(record.id),
        "kind": "comment" if record.comment_id else "issue",
        "error": record.last_error,
        "updated_at": record.updated_at,
        "last_synced_at": record.last_synced_at,
        "issue": (
            {
                "id": str(issue.id),
                "project_id": str(issue.project_id),
                "key": work_item_key(issue),
                "name": issue.name,
            }
            if issue is not None
            else None
        ),
        "entity": {
            "kind": entity.kind,
            "repository": entity.repository.full_name if entity.repository_id else "",
            "number": entity.number,
            "url": entity.url,
        },
    }


class SyncErrorsEndpoint(SessionAPIView):
    def get(self, request, slug):
        workspace = _admin_workspace(request, slug)
        if workspace is None:
            return forbidden()
        return Response([serialize_sync_error(record) for record in operations.sync_errors(workspace)])


class SyncErrorRetryAllEndpoint(SessionAPIView):
    def post(self, request, slug):
        workspace = _admin_workspace(request, slug)
        if workspace is None:
            return forbidden()
        with transaction.atomic():
            count = sum(1 for record in operations.sync_errors(workspace) if operations.retry_sync_record(record))
        return Response({"retried": count}, status=status.HTTP_202_ACCEPTED)


class SyncErrorDetailEndpoint(SessionAPIView):
    def _record(self, request, slug, pk):
        workspace = _admin_workspace(request, slug)
        if workspace is None:
            return None, forbidden()
        record = SyncRecord.objects.filter(workspace=workspace, pk=pk).exclude(last_error="").first()
        if record is None:
            return None, Response({"error": "Sync error not found"}, status=status.HTTP_404_NOT_FOUND)
        return record, None

    def post(self, request, slug, pk):
        """Retry: clear the error and queue the sync again."""
        record, error = self._record(request, slug, pk)
        if error:
            return error
        with transaction.atomic():
            kind = operations.retry_sync_record(record)
        return Response({"retried": kind}, status=status.HTTP_202_ACCEPTED)

    def delete(self, request, slug, pk):
        """Dismiss: clear the error without retrying."""
        record, error = self._record(request, slug, pk)
        if error:
            return error
        SyncRecord.objects.filter(pk=record.pk).update(last_error="", updated_at=timezone.now())
        return Response(status=status.HTTP_204_NO_CONTENT)


class WorkspaceResetEndpoint(SessionAPIView):
    def post(self, request, slug):
        workspace = _admin_workspace(request, slug)
        if workspace is None:
            return forbidden()
        if request.data.get("confirm") != workspace.slug:
            return Response(
                {"error": "Confirm the reset by sending the workspace slug."}, status=status.HTTP_400_BAD_REQUEST
            )
        return Response(operations.reset_workspace(workspace))
