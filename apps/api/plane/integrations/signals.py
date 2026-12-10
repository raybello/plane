# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Plane -> GitHub change detection.

Any save of a work item in a project that syncs outward schedules one
debounced Celery task, which diffs the item against the last agreed
snapshot. Label and assignee rows are caught too, because Plane saves the
work item whenever they change.
"""

from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from plane.db.models import Issue, IssueAssignee, IssueComment, IssueLabel

DEBOUNCE_SECONDS = 3


def _redis():
    from plane.settings.redis import redis_instance

    return redis_instance()


def schedule_outbound(issue_id, project_id) -> None:
    from plane.integrations.constants import SyncDirection
    from plane.integrations.models import IntegrationRepoProjectMapping

    if not IntegrationRepoProjectMapping.objects.filter(
        project_id=project_id,
        issue_sync_direction__in=[SyncDirection.OUTBOUND, SyncDirection.BIDIRECTIONAL],
    ).exists():
        return

    def enqueue():
        from plane.integrations.tasks import sync_issue_to_github

        # Coalesce bursts of saves: the task reads the latest state when it runs.
        if _redis().set(f"integrations:outbound:{issue_id}", "1", nx=True, ex=DEBOUNCE_SECONDS - 1):
            sync_issue_to_github.apply_async(args=[str(issue_id)], countdown=DEBOUNCE_SECONDS)

    transaction.on_commit(enqueue)


@receiver(post_save, sender=Issue, dispatch_uid="integrations_issue_outbound")
def issue_saved(sender, instance, raw=False, **kwargs):
    if raw or instance.deleted_at is not None:
        return
    schedule_outbound(instance.id, instance.project_id)


@receiver(post_save, sender=IssueLabel, dispatch_uid="integrations_issue_label_outbound")
@receiver(post_save, sender=IssueAssignee, dispatch_uid="integrations_issue_assignee_outbound")
def issue_relation_saved(sender, instance, raw=False, **kwargs):
    if raw:
        return
    schedule_outbound(instance.issue_id, instance.project_id)


def schedule_comment_outbound(comment_id, project_id) -> None:
    from plane.integrations.constants import SyncDirection
    from plane.integrations.models import IntegrationRepoProjectMapping

    if not IntegrationRepoProjectMapping.objects.filter(
        project_id=project_id,
        issue_sync_direction__in=[SyncDirection.OUTBOUND, SyncDirection.BIDIRECTIONAL],
    ).exists():
        return

    def enqueue():
        from plane.integrations.tasks import sync_comment_to_github

        if _redis().set(f"integrations:outbound-comment:{comment_id}", "1", nx=True, ex=DEBOUNCE_SECONDS - 1):
            sync_comment_to_github.apply_async(args=[str(comment_id)], countdown=DEBOUNCE_SECONDS)

    transaction.on_commit(enqueue)


@receiver(post_save, sender=IssueComment, dispatch_uid="integrations_issue_comment_outbound")
def issue_comment_saved(sender, instance, raw=False, **kwargs):
    if raw:
        return
    schedule_comment_outbound(instance.id, instance.project_id)
