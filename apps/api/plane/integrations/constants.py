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


BOT_TYPE_GITHUB = "GITHUB_INTEGRATION"

GITHUB_DOT_COM = "github.com"
