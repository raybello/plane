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

from plane.db.models import Issue, IssueAssignee, IssueComment, IssueLabel, IssueRelation, Project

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


def schedule_pr_close(issue_id, workspace_id, reason: str) -> None:
    from plane.integrations.models import WorkItemExternalLink

    if not WorkItemExternalLink.objects.filter(issue_id=issue_id, entity__kind="pull_request").exists():
        return

    def enqueue():
        from plane.integrations.github.cancellation import close_pull_requests_task

        close_pull_requests_task.delay(str(issue_id), reason)

    transaction.on_commit(enqueue)


@receiver(post_save, sender=Issue, dispatch_uid="integrations_issue_outbound")
def issue_saved(sender, instance, raw=False, **kwargs):
    if raw or instance.deleted_at is not None:
        return
    schedule_outbound(instance.id, instance.project_id)
    if "state_id" in getattr(instance, "_changes_on_save", []) and instance.state_id:
        from plane.db.models import State

        if State.objects.filter(pk=instance.state_id, group="cancelled").exists():
            schedule_pr_close(instance.id, instance.workspace_id, "cancelled")


@receiver(post_save, sender=IssueRelation, dispatch_uid="integrations_issue_duplicate")
def issue_duplicate_saved(sender, instance, created=False, raw=False, **kwargs):
    if raw or not created or instance.relation_type != "duplicate":
        return
    schedule_pr_close(instance.issue_id, instance.workspace_id, "marked as a duplicate")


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


@receiver(post_save, sender=Project, dispatch_uid="integrations_project_autolinks")
def project_saved(sender, instance, created=False, raw=False, update_fields=None, **kwargs):
    """New projects and identifier changes need their GitHub autolinks (when turned on)."""
    if raw:
        return
    from plane.integrations.models import IntegrationInstallation, IntegrationSetting

    if not IntegrationInstallation.objects.filter(workspace_id=instance.workspace_id).exists():
        return
    row = IntegrationSetting.objects.filter(workspace_id=instance.workspace_id, key="autolinks_enabled").first()
    if not (row and (row.value or {}).get("value")):
        return

    def enqueue():
        from plane.integrations.github.git_workflow import sync_autolinks_task

        if _redis().set(f"integrations:autolinks:{instance.workspace_id}", "1", nx=True, ex=30):
            sync_autolinks_task.apply_async(args=[str(instance.workspace_id)], countdown=10)

    transaction.on_commit(enqueue)


# --- AGENTS.md conventions sync (agents/agents_md.py) ---------------------------------------------


def _schedule_agents_md(workspace_id) -> None:
    from plane.integrations.agents.agents_md import schedule_sync

    schedule_sync(workspace_id)


def _agents_md_setting_saved(sender, instance, raw=False, **kwargs):
    from plane.integrations.agents.agents_md import SETTING_KEY
    from plane.integrations.agents.conventions import RELEVANT_SETTINGS

    if raw or (instance.key not in RELEVANT_SETTINGS and instance.key != SETTING_KEY):
        return
    _schedule_agents_md(instance.workspace_id)


def _agents_md_mapping_changed(sender, instance, raw=False, **kwargs):
    if raw:
        return
    _schedule_agents_md(instance.workspace_id)


@receiver(post_save, sender=Project, dispatch_uid="integrations_project_agents_md")
def project_saved_agents_md(sender, instance, raw=False, **kwargs):
    """Project keys and names appear in the conventions block."""
    if raw:
        return
    _schedule_agents_md(instance.workspace_id)


def connect_agents_md_signals() -> None:
    from django.db.models.signals import post_delete

    from plane.integrations.models import IntegrationRepoProjectMapping, IntegrationSetting

    post_save.connect(
        _agents_md_setting_saved, sender=IntegrationSetting, dispatch_uid="integrations_agents_md_setting"
    )
    post_save.connect(
        _agents_md_mapping_changed, sender=IntegrationRepoProjectMapping, dispatch_uid="integrations_agents_md_map"
    )
    post_delete.connect(
        _agents_md_mapping_changed, sender=IntegrationRepoProjectMapping, dispatch_uid="integrations_agents_md_unmap"
    )


connect_agents_md_signals()
