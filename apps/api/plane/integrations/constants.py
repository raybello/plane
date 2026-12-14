# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from django.db import models


class Provider(models.TextChoices):
    GITHUB = "github", "GitHub"
    GITHUB_ENTERPRISE = "github_enterprise", "GitHub Enterprise"


class AccountType(models.TextChoices):
    USER = "User", "User"
    ORGANIZATION = "Organization", "Organization"
    ENTERPRISE = "Enterprise", "Enterprise"


class RepositorySelection(models.TextChoices):
    ALL = "all", "All repositories"
    SELECTED = "selected", "Selected repositories"


class EntityKind(models.TextChoices):
    PULL_REQUEST = "pull_request", "Pull request"
    BRANCH = "branch", "Branch"
    COMMIT = "commit", "Commit"
    ISSUE = "issue", "Issue"
    DEPLOYMENT = "deployment", "Deployment"


class LinkType(models.TextChoices):
    CLOSES = "closes", "Closes"
    CONTRIBUTES = "contributes", "Contributes"
    RELATES = "relates", "Relates"
    SYNCED = "synced", "Synced"


class LinkSource(models.TextChoices):
    BRANCH = "branch", "Branch name"
    TITLE = "title", "Title"
    BODY = "body", "Description"
    COMMIT = "commit", "Commit message"
    MANUAL = "manual", "Manual"
    AUTO = "auto", "Automatic"
    SYNC = "sync", "Issue sync"


class SyncDirection(models.TextChoices):
    NONE = "none", "Off"
    INBOUND = "inbound", "GitHub to Plane"
    OUTBOUND = "outbound", "Plane to GitHub"
    BIDIRECTIONAL = "bidirectional", "Both ways"


class SyncTrigger(models.TextChoices):
    ALL = "all", "All new issues"
    LABEL = "label", "Label gated"


class SyncOrigin(models.TextChoices):
    PLANE = "plane", "Plane"
    EXTERNAL = "external", "External"


class DeliveryStatus(models.TextChoices):
    RECEIVED = "received", "Received"
    PROCESSING = "processing", "Processing"
    PROCESSED = "processed", "Processed"
    IGNORED = "ignored", "Ignored"
    FAILED = "failed", "Failed (will retry)"
    DEAD = "dead", "Failed permanently"


class ImportStatus(models.TextChoices):
    QUEUED = "queued", "Queued"
    RUNNING = "running", "Running"
    COMPLETED = "completed", "Completed"
    FAILED = "failed", "Failed"
    CANCELLED = "cancelled", "Cancelled"


class PREvent(models.TextChoices):
    """PR lifecycle events that automation rules can map to a state."""

    DRAFT_OPENED = "draft_opened", "Draft PR opened"
    OPENED = "opened", "PR opened"
    READY_FOR_REVIEW = "ready_for_review", "Draft marked ready for review"
    REVIEW_REQUESTED = "review_requested", "Review requested"
    CHANGES_REQUESTED = "changes_requested", "Changes requested"
    APPROVED = "approved", "Approved"
    READY_TO_MERGE = "ready_to_merge", "Ready to merge"
    MERGED = "merged", "Merged"
    CLOSED = "closed", "Closed without merging"
    REOPENED = "reopened", "Reopened"


class AutomationTrigger(models.TextChoices):
    """Events that can trigger a project automation rule (F7.1)."""

    PR_OPENED = "pr_opened", "PR opened"
    PR_DRAFT_OPENED = "pr_draft_opened", "Draft PR opened"
    PR_READY_FOR_REVIEW = "pr_ready_for_review", "PR marked ready for review"
    PR_MERGED = "pr_merged", "PR merged"
    PR_CLOSED = "pr_closed", "PR closed without merging"
    PR_REOPENED = "pr_reopened", "PR reopened"
    PR_LABEL_ADDED = "pr_label_added", "PR label added"
    PR_LABEL_REMOVED = "pr_label_removed", "PR label removed"
    CHECK_PASSED = "check_passed", "Checks passed"
    CHECK_FAILED = "check_failed", "Checks failed"
    REVIEW_APPROVED = "review_approved", "Review approved"
    REVIEW_CHANGES_REQUESTED = "review_changes_requested", "Changes requested"
    REVIEW_REQUESTED = "review_requested", "Review requested"


class AutomationActionType(models.TextChoices):
    """Actions an automation rule can apply to linked work items (F7.1)."""

    SET_STATE = "set_state", "Set state"
    ADD_LABEL = "add_label", "Add label"
    ASSIGN = "assign", "Assign"
    COMMENT = "comment", "Add comment"
    ADD_TO_CYCLE = "add_to_cycle", "Add to cycle"
    ADD_TO_MODULE = "add_to_module", "Add to module"


class AutomationExecutionStatus(models.TextChoices):
    SUCCEEDED = "succeeded", "Succeeded"
    FAILED = "failed", "Failed"
    SKIPPED = "skipped", "Skipped"


class AgentTokenScope(models.TextChoices):
    """Endpoint groups an agent token can be limited to (D3)."""

    DEVELOPMENT = "development", "Development and agent endpoints"
    WORK_ITEMS_READ = "work_items_read", "Read work items"
    COMMENTS = "comments", "Read and write comments"


class AgentAssignmentReason(models.TextChoices):
    ASSIGNEE = "assignee", "Assigned to the agent"
    LABEL = "label", "Agent-ready label"


class AgentTargetType(models.TextChoices):
    """Where an agent subscription delivers its events (C1)."""

    WEBHOOK = "webhook", "Signed HTTPS webhook"
    REPOSITORY_DISPATCH = "repository_dispatch", "GitHub repository_dispatch"
    WORKFLOW_DISPATCH = "workflow_dispatch", "GitHub workflow_dispatch"


class AgentDispatchStatus(models.TextChoices):
    QUEUED = "queued", "Queued"
    SENDING = "sending", "Sending"
    DELIVERED = "delivered", "Delivered"
    FAILED = "failed", "Failed (will retry)"
    DEAD = "dead", "Failed permanently"
    SKIPPED = "skipped", "Skipped by a loop guard"


BOT_TYPE_GITHUB = "GITHUB_INTEGRATION"
BOT_TYPE_AGENT = "INTEGRATION_AGENT"

GITHUB_DOT_COM = "github.com"
