# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Data model for external integrations (GitHub first).

These tables live in their own app so the fork never alters upstream tables.
Rows are hard-deleted: integration state is derived from the provider, so
there is nothing to restore, and hard deletes keep the unique constraints
simple.
"""

import uuid

from django.conf import settings
from django.db import models

from plane.integrations.constants import (
    AccountType,
    AgentAssignmentReason,
    AgentDispatchStatus,
    AgentTargetType,
    AutomationExecutionStatus,
    AutomationTrigger,
    DeliveryStatus,
    EntityKind,
    GITHUB_DOT_COM,
    ImportStatus,
    LinkSource,
    LinkType,
    PREvent,
    Provider,
    RepositorySelection,
    SyncDirection,
    SyncOrigin,
    SyncTrigger,
)


class IntegrationBaseModel(models.Model):
    id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True, primary_key=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class IntegrationProvider(IntegrationBaseModel):
    """A configured integration provider host (github.com, *.ghe.com, or a GHES instance)."""

    provider = models.CharField(max_length=32, choices=Provider.choices, default=Provider.GITHUB)
    host = models.CharField(max_length=255, unique=True, default=GITHUB_DOT_COM)
    web_base_url = models.CharField(max_length=512, default="https://github.com")
    api_base_url = models.CharField(max_length=512, default="https://api.github.com")
    config = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = "integration_providers"
        indexes = [models.Index(fields=["provider", "host"], name="integration_provider_host_idx")]

    def __str__(self):
        return f"{self.provider}:{self.host}"


class IntegrationInstallation(IntegrationBaseModel):
    """A provider app installed on an external account (GitHub org or user), linked to a workspace.

    The same external installation can be linked to multiple workspaces so teams sharing one
    GitHub account/org can connect repositories to several Plane workspaces."""

    workspace = models.ForeignKey("db.Workspace", on_delete=models.CASCADE, related_name="integration_installations")
    provider = models.CharField(max_length=32, choices=Provider.choices, default=Provider.GITHUB)
    provider_record = models.ForeignKey(
        IntegrationProvider,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="installations",
    )
    host = models.CharField(max_length=255, default=GITHUB_DOT_COM)
    external_installation_id = models.BigIntegerField()
    account_id = models.BigIntegerField()
    account_login = models.CharField(max_length=255)
    account_type = models.CharField(max_length=32, choices=AccountType.choices, default=AccountType.ORGANIZATION)
    account_avatar_url = models.TextField(blank=True, default="")
    repository_selection = models.CharField(
        max_length=16, choices=RepositorySelection.choices, default=RepositorySelection.SELECTED
    )
    permissions = models.JSONField(default=dict, blank=True)
    events = models.JSONField(default=list, blank=True)
    suspended_at = models.DateTimeField(null=True, blank=True)
    installed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    bot_user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    config = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = "integration_installations"
        constraints = [
            models.UniqueConstraint(
                fields=["workspace", "provider", "host", "external_installation_id"],
                name="integration_installation_unique",
            ),
            models.UniqueConstraint(
                fields=["workspace", "provider", "host", "account_id"],
                name="integration_account_unique",
            ),
        ]

    def __str__(self):
        return (
            f"{self.provider}:{self.host}"
            if not self.account_login
            else f"{self.provider}:{self.host}/{self.account_login}"
        )

    @property
    def resolved_api_base_url(self) -> str:
        from plane.integrations.github.hosts import api_base_url_for

        if self.provider_record_id and self.provider_record and self.provider_record.api_base_url:
            return self.provider_record.api_base_url.rstrip("/")
        provider = IntegrationProvider.objects.filter(host=self.host).first()
        if provider and provider.api_base_url:
            return provider.api_base_url.rstrip("/")
        return api_base_url_for(self.host)

    @property
    def resolved_web_base_url(self) -> str:
        from plane.integrations.github.hosts import web_base_url_for

        if self.provider_record_id and self.provider_record and self.provider_record.web_base_url:
            return self.provider_record.web_base_url.rstrip("/")
        provider = IntegrationProvider.objects.filter(host=self.host).first()
        if provider and provider.web_base_url:
            return provider.web_base_url.rstrip("/")
        return web_base_url_for(self.host)


class IntegrationRepository(IntegrationBaseModel):
    installation = models.ForeignKey(IntegrationInstallation, on_delete=models.CASCADE, related_name="repositories")
    workspace = models.ForeignKey("db.Workspace", on_delete=models.CASCADE, related_name="integration_repositories")
    external_repo_id = models.BigIntegerField()
    full_name = models.CharField(max_length=255)
    default_branch = models.CharField(max_length=255, blank=True, default="")
    is_private = models.BooleanField(default=True)
    is_archived = models.BooleanField(default=False)
    html_url = models.TextField(blank=True, default="")
    # Set when the repo is removed from the installation; kept so links still resolve.
    removed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "integration_repositories"
        constraints = [
            models.UniqueConstraint(fields=["installation", "external_repo_id"], name="integration_repository_unique")
        ]
        indexes = [models.Index(fields=["workspace", "full_name"], name="integration_repo_ws_name_idx")]

    def __str__(self):
        return self.full_name

    @property
    def owner(self):
        return self.full_name.split("/", 1)[0]

    @property
    def name(self):
        return self.full_name.split("/", 1)[-1]


class IntegrationUserAccount(IntegrationBaseModel):
    """A Plane user's personal account on the provider, with encrypted OAuth tokens."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="integration_accounts")
    provider = models.CharField(max_length=32, choices=Provider.choices, default=Provider.GITHUB)
    host = models.CharField(max_length=255, default=GITHUB_DOT_COM)
    external_user_id = models.BigIntegerField()
    login = models.CharField(max_length=255)
    avatar_url = models.TextField(blank=True, default="")
    access_token = models.TextField(blank=True, default="")  # encrypted
    refresh_token = models.TextField(blank=True, default="")  # encrypted
    access_token_expires_at = models.DateTimeField(null=True, blank=True)
    refresh_token_expires_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "integration_user_accounts"
        constraints = [
            models.UniqueConstraint(fields=["user", "provider", "host"], name="integration_user_account_unique"),
            models.UniqueConstraint(
                fields=["provider", "host", "external_user_id"], name="integration_user_external_unique"
            ),
        ]

    def __str__(self):
        return f"{self.provider}:{self.login}"


class ExternalUserMapping(IntegrationBaseModel):
    """Maps an external login to a Plane user inside a workspace (admin-managed or from a connected account)."""

    workspace = models.ForeignKey("db.Workspace", on_delete=models.CASCADE, related_name="integration_user_mappings")
    provider = models.CharField(max_length=32, choices=Provider.choices, default=Provider.GITHUB)
    host = models.CharField(max_length=255, default=GITHUB_DOT_COM)
    external_user_id = models.BigIntegerField()
    login = models.CharField(max_length=255)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")

    class Meta:
        db_table = "integration_user_mappings"
        constraints = [
            models.UniqueConstraint(
                fields=["workspace", "provider", "host", "external_user_id"], name="integration_user_mapping_unique"
            )
        ]


class IntegrationRepoProjectMapping(IntegrationBaseModel):
    repository = models.ForeignKey(IntegrationRepository, on_delete=models.CASCADE, related_name="project_mappings")
    project = models.ForeignKey("db.Project", on_delete=models.CASCADE, related_name="integration_repo_mappings")
    workspace = models.ForeignKey("db.Workspace", on_delete=models.CASCADE, related_name="+")
    issue_sync_direction = models.CharField(max_length=16, choices=SyncDirection.choices, default=SyncDirection.NONE)
    issue_sync_trigger = models.CharField(max_length=16, choices=SyncTrigger.choices, default=SyncTrigger.ALL)
    # {"open": <state uuid>, "completed": <uuid>, "not_planned": <uuid>, "duplicate": <uuid>}
    state_map = models.JSONField(default=dict, blank=True)
    # Which fields sync and how (labels, assignees, priority, milestone -> module|cycle, ...)
    field_map = models.JSONField(default=dict, blank=True)
    pr_automation_enabled = models.BooleanField(default=True)
    config = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = "integration_repo_project_mappings"
        constraints = [
            models.UniqueConstraint(fields=["repository", "project"], name="integration_repo_project_unique")
        ]

    def save(self, *args, **kwargs):
        self.workspace_id = self.project.workspace_id
        super().save(*args, **kwargs)


class PRAutomationRule(IntegrationBaseModel):
    """Maps a PR event (optionally for one repo and target branch) to a work item state."""

    project = models.ForeignKey("db.Project", on_delete=models.CASCADE, related_name="integration_pr_rules")
    workspace = models.ForeignKey("db.Workspace", on_delete=models.CASCADE, related_name="+")
    repository = models.ForeignKey(
        IntegrationRepository, on_delete=models.CASCADE, null=True, blank=True, related_name="pr_rules"
    )
    event = models.CharField(max_length=32, choices=PREvent.choices)
    # Empty pattern = any target branch.
    base_branch_pattern = models.CharField(max_length=255, blank=True, default="")
    is_regex = models.BooleanField(default=False)
    # Null target state with a branch pattern = explicit "no action" override.
    target_state = models.ForeignKey("db.State", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    sequence = models.FloatField(default=65535)
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "integration_pr_automation_rules"
        ordering = ("sequence", "created_at")
        indexes = [models.Index(fields=["project", "event"], name="integration_pr_rule_evt_idx")]

    def save(self, *args, **kwargs):
        self.workspace_id = self.project.workspace_id
        super().save(*args, **kwargs)


class ExternalEntity(IntegrationBaseModel):
    """A provider object we track: PR, branch, commit, issue or deployment."""

    workspace = models.ForeignKey("db.Workspace", on_delete=models.CASCADE, related_name="integration_entities")
    provider = models.CharField(max_length=32, choices=Provider.choices, default=Provider.GITHUB)
    repository = models.ForeignKey(
        IntegrationRepository, on_delete=models.CASCADE, null=True, blank=True, related_name="entities"
    )
    kind = models.CharField(max_length=32, choices=EntityKind.choices)
    # PR/issue: GitHub node id; branch: ref name; commit: sha; deployment: id.
    external_id = models.CharField(max_length=255)
    number = models.IntegerField(null=True, blank=True)
    title = models.TextField(blank=True, default="")
    url = models.TextField(blank=True, default="")
    state = models.CharField(max_length=32, blank=True, default="")
    author_login = models.CharField(max_length=255, blank=True, default="")
    data = models.JSONField(default=dict, blank=True)
    external_updated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "integration_external_entities"
        constraints = [
            models.UniqueConstraint(
                fields=["provider", "repository", "kind", "external_id"], name="integration_entity_unique"
            )
        ]
        indexes = [models.Index(fields=["repository", "kind", "number"], name="integration_entity_num_idx")]

    def __str__(self):
        return f"{self.kind}:{self.external_id}"


class WorkItemExternalLink(IntegrationBaseModel):
    workspace = models.ForeignKey("db.Workspace", on_delete=models.CASCADE, related_name="+")
    project = models.ForeignKey("db.Project", on_delete=models.CASCADE, related_name="+")
    issue = models.ForeignKey("db.Issue", on_delete=models.CASCADE, related_name="integration_links")
    entity = models.ForeignKey(ExternalEntity, on_delete=models.CASCADE, related_name="work_item_links")
    link_type = models.CharField(max_length=16, choices=LinkType.choices, default=LinkType.CONTRIBUTES)
    source = models.CharField(max_length=16, choices=LinkSource.choices, default=LinkSource.MANUAL)
    # "skip PROJ-1" was used: keep the row so the link is not re-created on later pushes.
    is_skipped = models.BooleanField(default=False)
    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = "integration_work_item_links"
        constraints = [models.UniqueConstraint(fields=["issue", "entity"], name="integration_work_item_link_unique")]

    def save(self, *args, **kwargs):
        self.project_id = self.issue.project_id
        self.workspace_id = self.issue.workspace_id
        super().save(*args, **kwargs)


class SyncRecord(IntegrationBaseModel):
    """Last synced fingerprint of a work item or comment, used for echo suppression and conflict checks."""

    workspace = models.ForeignKey("db.Workspace", on_delete=models.CASCADE, related_name="+")
    entity = models.ForeignKey(ExternalEntity, on_delete=models.CASCADE, related_name="sync_records")
    issue = models.ForeignKey("db.Issue", on_delete=models.CASCADE, null=True, blank=True, related_name="+")
    comment = models.ForeignKey("db.IssueComment", on_delete=models.CASCADE, null=True, blank=True, related_name="+")
    # Provider-side comment id when the record tracks a comment.
    external_comment_id = models.CharField(max_length=255, blank=True, default="")
    last_synced_hash = models.CharField(max_length=64, blank=True, default="")
    last_synced_at = models.DateTimeField(null=True, blank=True)
    last_origin = models.CharField(max_length=16, choices=SyncOrigin.choices, blank=True, default="")
    # {"title": "2026-12-09T10:00:00Z", ...} for field-level last-writer-wins.
    field_timestamps = models.JSONField(default=dict, blank=True)
    # The last values both sides agreed on (in GitHub terms), so each side's own edits can be told apart.
    snapshot = models.JSONField(default=dict, blank=True)
    last_error = models.TextField(blank=True, default="")

    class Meta:
        db_table = "integration_sync_records"
        constraints = [
            models.UniqueConstraint(
                fields=["entity", "issue"],
                condition=models.Q(comment__isnull=True),
                name="integration_sync_issue_unique",
            ),
            models.UniqueConstraint(
                fields=["entity", "comment"],
                condition=models.Q(comment__isnull=False),
                name="integration_sync_comment_unique",
            ),
        ]


class WebhookDelivery(IntegrationBaseModel):
    """Every inbound provider webhook, stored before processing (dedupe, retry, replay)."""

    provider = models.CharField(max_length=32, choices=Provider.choices, default=Provider.GITHUB)
    host = models.CharField(max_length=255, default=GITHUB_DOT_COM)
    delivery_id = models.CharField(max_length=64)
    event = models.CharField(max_length=64)
    action = models.CharField(max_length=64, blank=True, default="")
    external_installation_id = models.BigIntegerField(null=True, blank=True)
    payload = models.JSONField(default=dict)
    status = models.CharField(max_length=16, choices=DeliveryStatus.choices, default=DeliveryStatus.RECEIVED)
    attempts = models.PositiveIntegerField(default=0)
    last_error = models.TextField(blank=True, default="")
    processed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "integration_webhook_deliveries"
        ordering = ("-created_at",)
        constraints = [
            models.UniqueConstraint(fields=["provider", "host", "delivery_id"], name="integration_delivery_unique")
        ]
        indexes = [
            models.Index(fields=["status", "created_at"], name="integration_delivery_st_idx"),
            models.Index(fields=["external_installation_id", "created_at"], name="integration_delivery_inst_idx"),
        ]

    def __str__(self):
        return f"{self.event}.{self.action} {self.delivery_id}"


class IntegrationSetting(IntegrationBaseModel):
    """Workspace-level integration settings (branch name format, magic-word mode, linkbacks...)."""

    workspace = models.ForeignKey("db.Workspace", on_delete=models.CASCADE, related_name="integration_settings")
    provider = models.CharField(max_length=32, choices=Provider.choices, default=Provider.GITHUB)
    key = models.CharField(max_length=64)
    value = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = "integration_settings"
        constraints = [
            models.UniqueConstraint(fields=["workspace", "provider", "key"], name="integration_setting_unique")
        ]


class IntegrationImportJob(IntegrationBaseModel):
    """A backfill of existing provider issues into a mapped project, processed one page at a time.

    The cursor is (page, index): the next page of the issues API to fetch and the next item on it.
    current_entity is set while an item's comments are still being imported, so a resumed run
    finishes them instead of counting the item as already linked."""

    workspace = models.ForeignKey("db.Workspace", on_delete=models.CASCADE, related_name="+")
    mapping = models.ForeignKey(IntegrationRepoProjectMapping, on_delete=models.CASCADE, related_name="import_jobs")
    # {"state": "open|closed|all", "labels": [...], "since": "<ISO 8601>"}
    filters = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=16, choices=ImportStatus.choices, default=ImportStatus.QUEUED)
    page = models.PositiveIntegerField(default=1)
    index = models.PositiveIntegerField(default=0)
    current_entity = models.ForeignKey(
        ExternalEntity, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    imported_count = models.PositiveIntegerField(default=0)
    skipped_count = models.PositiveIntegerField(default=0)
    failed_count = models.PositiveIntegerField(default=0)
    attempts = models.PositiveIntegerField(default=0)
    last_error = models.TextField(blank=True, default="")
    # Set while a worker processes a page, so a duplicate task can't run the same job twice.
    locked_until = models.DateTimeField(null=True, blank=True)
    # When the next page runs (set while waiting out a rate limit).
    next_run_at = models.DateTimeField(null=True, blank=True)
    started_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "integration_import_jobs"
        ordering = ("-created_at",)
        indexes = [models.Index(fields=["mapping", "created_at"], name="integration_import_map_idx")]

    def __str__(self):
        return f"import {self.mapping_id} ({self.status})"


class IntegrationAutomationRule(IntegrationBaseModel):
    """Project-scoped trigger -> conditions -> actions automation rule (F7.1, F7.2)."""

    workspace = models.ForeignKey("db.Workspace", on_delete=models.CASCADE, related_name="+")
    project = models.ForeignKey("db.Project", on_delete=models.CASCADE, related_name="integration_automation_rules")
    name = models.CharField(max_length=255)
    enabled = models.BooleanField(default=True)
    priority = models.IntegerField(default=0)
    trigger_type = models.CharField(max_length=40, choices=AutomationTrigger.choices)
    # Optional filters: repository_id, repository_full_name, base_branch, base_branch_is_regex,
    # label_name, labels, author_login.
    conditions = models.JSONField(default=dict, blank=True)
    # Ordered list of action dicts: set_state, add_label, assign, comment, add_to_cycle, add_to_module.
    actions = models.JSONField(default=list, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        db_table = "integration_automation_rules"
        ordering = ("priority", "created_at")
        indexes = [
            models.Index(fields=["project", "trigger_type", "enabled"], name="integration_auto_rule_idx"),
        ]

    def save(self, *args, **kwargs):
        self.workspace_id = self.project.workspace_id
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.name} ({self.trigger_type})"


class IntegrationAutomationExecution(IntegrationBaseModel):
    """Execution log entry recorded each time an automation rule runs on a work item (F7.2)."""

    rule = models.ForeignKey(IntegrationAutomationRule, on_delete=models.CASCADE, related_name="executions")
    workspace = models.ForeignKey("db.Workspace", on_delete=models.CASCADE, related_name="+")
    project = models.ForeignKey(
        "db.Project", on_delete=models.CASCADE, related_name="integration_automation_executions"
    )
    issue = models.ForeignKey("db.Issue", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    entity = models.ForeignKey(ExternalEntity, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    trigger_event = models.CharField(max_length=64)
    status = models.CharField(max_length=16, choices=AutomationExecutionStatus.choices)
    actions_applied = models.JSONField(default=list, blank=True)
    error = models.TextField(blank=True, default="")
    executed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "integration_automation_executions"
        ordering = ("-executed_at", "-created_at")
        indexes = [
            models.Index(fields=["project", "executed_at"], name="integration_auto_exec_proj_idx"),
            models.Index(fields=["rule", "executed_at"], name="integration_auto_exec_rule_idx"),
        ]

    def __str__(self):
        return f"{self.rule_id} [{self.status}]"


class IntegrationAgent(IntegrationBaseModel):
    """An AI coding agent registered as a workspace member (D1).

    Each agent acts through its own bot user, so work items can be assigned to it and the activity
    its token causes reads as the agent. github_logins holds the lower-cased GitHub logins or app
    bot logins (for example "claude[bot]") that identify the agent on pull requests and commits."""

    workspace = models.ForeignKey("db.Workspace", on_delete=models.CASCADE, related_name="integration_agents")
    name = models.CharField(max_length=255)
    slug = models.SlugField(max_length=64)
    bot_user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    github_logins = models.JSONField(default=list, blank=True)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "integration_agents"
        ordering = ("name",)
        constraints = [models.UniqueConstraint(fields=["workspace", "slug"], name="integration_agent_slug_unique")]

    def __str__(self):
        return f"{self.name} ({self.slug})"


class IntegrationAgentTokenScope(IntegrationBaseModel):
    """Limits an upstream API token to some projects and endpoint groups (D3).

    A token without a scope row is an ordinary API key and behaves exactly as upstream."""

    token = models.OneToOneField("db.APIToken", on_delete=models.CASCADE, related_name="integration_agent_scope")
    agent = models.ForeignKey(IntegrationAgent, on_delete=models.CASCADE, related_name="token_scopes")
    workspace = models.ForeignKey("db.Workspace", on_delete=models.CASCADE, related_name="+")
    # Project UUIDs (as strings) the token may touch.
    project_ids = models.JSONField(default=list, blank=True)
    # AgentTokenScope values.
    scopes = models.JSONField(default=list, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        db_table = "integration_agent_token_scopes"
        ordering = ("-created_at",)


class IntegrationAgentAssignment(IntegrationBaseModel):
    """A work item queued for an agent (D4): assigned to its bot user, or labelled agent-ready.

    At most one open row exists per (work item, agent); agent is null for a label with no agent
    assignee. released_at is set when the assignment or label goes away, so assigning again later
    counts as a new assignment and fires work_item.assigned_to_agent once more."""

    workspace = models.ForeignKey("db.Workspace", on_delete=models.CASCADE, related_name="+")
    project = models.ForeignKey("db.Project", on_delete=models.CASCADE, related_name="+")
    issue = models.ForeignKey("db.Issue", on_delete=models.CASCADE, related_name="integration_agent_assignments")
    agent = models.ForeignKey(
        IntegrationAgent, on_delete=models.CASCADE, null=True, blank=True, related_name="assignments"
    )
    reason = models.CharField(max_length=16, choices=AgentAssignmentReason.choices)
    released_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "integration_agent_assignments"
        ordering = ("-created_at",)
        constraints = [
            models.UniqueConstraint(
                fields=["issue", "agent"],
                condition=models.Q(released_at__isnull=True, agent__isnull=False),
                name="integration_agent_assignment_open",
            ),
            models.UniqueConstraint(
                fields=["issue"],
                condition=models.Q(released_at__isnull=True, agent__isnull=True),
                name="integration_agent_assignment_open_any",
            ),
        ]
        indexes = [models.Index(fields=["workspace", "released_at"], name="integration_agent_asg_ws_idx")]


class IntegrationAgentTriggerSettings(IntegrationBaseModel):
    """Per-project switch and loop guards for agent subscriptions (C1, C3). Off until an admin enables it."""

    workspace = models.ForeignKey("db.Workspace", on_delete=models.CASCADE, related_name="+")
    project = models.OneToOneField("db.Project", on_delete=models.CASCADE, related_name="integration_agent_triggers")
    enabled = models.BooleanField(default=False)
    # Automatic dispatches per PR (or per work item, for events without a PR) before a human must step in.
    max_dispatches = models.PositiveIntegerField(default=3)
    # Minimum seconds between two automatic dispatches for the same PR or work item.
    cooldown_seconds = models.PositiveIntegerField(default=300)
    # Added to the work item (and created in the project if missing) when the cap is reached.
    needs_human_label = models.CharField(max_length=255, default="needs-human")
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        db_table = "integration_agent_trigger_settings"


class IntegrationAgentSubscription(IntegrationBaseModel):
    """(events, filters, target): where a project's agent events are delivered (C1)."""

    workspace = models.ForeignKey("db.Workspace", on_delete=models.CASCADE, related_name="+")
    project = models.ForeignKey("db.Project", on_delete=models.CASCADE, related_name="integration_agent_subscriptions")
    name = models.CharField(max_length=255)
    # agents.events names
    events = models.JSONField(default=list, blank=True)
    # {"repositories": [...], "base_branches": [...], "agent_only": bool, "agent_ids": [...], "labels": [...]}
    filters = models.JSONField(default=dict, blank=True)
    target_type = models.CharField(max_length=32, choices=AgentTargetType.choices)
    # webhook: {"url"}; repository_dispatch: {"repository", "event_type"};
    # workflow_dispatch: {"repository", "workflow", "ref"}
    target = models.JSONField(default=dict, blank=True)
    # HMAC-SHA256 signing secret of a webhook target, encrypted with crypto.encrypt_secret.
    secret = models.TextField(blank=True, default="")
    enabled = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        db_table = "integration_agent_subscriptions"
        ordering = ("created_at",)
        indexes = [models.Index(fields=["project", "enabled"], name="integ_agent_sub_proj_idx")]

    def __str__(self):
        return f"{self.name} ({self.target_type})"


class IntegrationAgentLoopCounter(IntegrationBaseModel):
    """Automatic dispatches so far for one PR of a work item, or for the work item itself (C3).

    scope_key is "pr:<entity id>" for events about a pull request and "item" otherwise."""

    workspace = models.ForeignKey("db.Workspace", on_delete=models.CASCADE, related_name="+")
    project = models.ForeignKey("db.Project", on_delete=models.CASCADE, related_name="+")
    issue = models.ForeignKey("db.Issue", on_delete=models.CASCADE, related_name="integration_agent_loop_counters")
    entity = models.ForeignKey(ExternalEntity, on_delete=models.CASCADE, null=True, blank=True, related_name="+")
    scope_key = models.CharField(max_length=64)
    attempts = models.PositiveIntegerField(default=0)
    last_event = models.CharField(max_length=64, blank=True, default="")
    last_dispatched_at = models.DateTimeField(null=True, blank=True)
    # Set when the cap was reached (label added, comment posted); cleared by a reset.
    capped_at = models.DateTimeField(null=True, blank=True)
    reset_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "integration_agent_loop_counters"
        constraints = [
            models.UniqueConstraint(fields=["issue", "scope_key"], name="integration_agent_loop_counter_unique")
        ]


class IntegrationAgentDispatch(IntegrationBaseModel):
    """One delivery of an agent event to one subscription target: the dispatch log (C1, C3).

    event_data keeps what the event carried, so a replay or a manual re-run can rebuild the payload;
    payload is what was (or will be) sent."""

    workspace = models.ForeignKey("db.Workspace", on_delete=models.CASCADE, related_name="+")
    project = models.ForeignKey("db.Project", on_delete=models.CASCADE, related_name="+")
    subscription = models.ForeignKey(IntegrationAgentSubscription, on_delete=models.CASCADE, related_name="dispatches")
    issue = models.ForeignKey("db.Issue", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    entity = models.ForeignKey(ExternalEntity, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    agent = models.ForeignKey(IntegrationAgent, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    event = models.CharField(max_length=64)
    event_data = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=16, choices=AgentDispatchStatus.choices, default=AgentDispatchStatus.QUEUED)
    # Why a dispatch was skipped (cooldown, cap), in plain words.
    reason = models.CharField(max_length=255, blank=True, default="")
    manual = models.BooleanField(default=False)
    triggered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    # Which automatic attempt this was for its loop counter (0 for manual runs and skipped events).
    attempt_number = models.PositiveIntegerField(default=0)
    attempts = models.PositiveIntegerField(default=0)
    response_status = models.IntegerField(null=True, blank=True)
    last_error = models.TextField(blank=True, default="")
    payload = models.JSONField(default=dict, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "integration_agent_dispatches"
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=["project", "created_at"], name="integ_agent_disp_proj_idx"),
            models.Index(fields=["workspace", "status"], name="integ_agent_disp_stat_idx"),
            models.Index(fields=["issue", "created_at"], name="integ_agent_disp_issue_idx"),
        ]

    def __str__(self):
        return f"{self.event} -> {self.subscription_id} [{self.status}]"


class IntegrationWorkLog(IntegrationBaseModel):
    """Time logged on a work item, for the Plane SDK / MCP `work_log` tool (CE has no worklog model)."""

    workspace = models.ForeignKey("db.Workspace", on_delete=models.CASCADE, related_name="+")
    project = models.ForeignKey("db.Project", on_delete=models.CASCADE, related_name="+")
    issue = models.ForeignKey("db.Issue", on_delete=models.CASCADE, related_name="integration_work_logs")
    description = models.TextField(blank=True, default="")
    # Minutes, like Plane Cloud.
    duration = models.PositiveIntegerField()
    logged_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        db_table = "integration_work_logs"
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=["issue", "created_at"], name="integ_worklog_issue_idx"),
            models.Index(fields=["project"], name="integ_worklog_project_idx"),
        ]

    def __str__(self):
        return f"{self.duration}m on {self.issue_id}"


class IntegrationMilestone(IntegrationBaseModel):
    """A project milestone, for the Plane SDK / MCP `milestone` tool (CE has no milestone model)."""

    workspace = models.ForeignKey("db.Workspace", on_delete=models.CASCADE, related_name="+")
    project = models.ForeignKey("db.Project", on_delete=models.CASCADE, related_name="integration_milestones")
    title = models.CharField(max_length=255)
    target_date = models.DateField(null=True, blank=True)
    external_source = models.CharField(max_length=255, null=True, blank=True)
    external_id = models.CharField(max_length=255, null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        db_table = "integration_milestones"
        ordering = ("target_date", "created_at")
        indexes = [models.Index(fields=["project", "target_date"], name="integ_milestone_project_idx")]

    def __str__(self):
        return self.title


class IntegrationMilestoneWorkItem(IntegrationBaseModel):
    """A work item's milestone. One row per work item, so a work item is in at most one milestone.

    Filter work items by milestone with `Issue.objects.filter(integration_milestone__milestone_id=...)`.
    """

    milestone = models.ForeignKey(IntegrationMilestone, on_delete=models.CASCADE, related_name="work_items")
    issue = models.OneToOneField("db.Issue", on_delete=models.CASCADE, related_name="integration_milestone")
    project = models.ForeignKey("db.Project", on_delete=models.CASCADE, related_name="+")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        db_table = "integration_milestone_work_items"
        ordering = ("created_at",)
        indexes = [models.Index(fields=["milestone", "created_at"], name="integ_milestone_item_idx")]

    def __str__(self):
        return f"{self.issue_id} in {self.milestone_id}"
