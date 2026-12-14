# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Built-in GitHub handlers. Feature handlers (installations, pull requests,
issues, ...) live in their own modules and are imported here so the router
sees them once the app is ready."""

import logging

from plane.integrations.constants import Provider
from plane.integrations.events.registry import EventContext, on

# Feature handler modules register themselves on import.
from plane.integrations.github import installations, pull_requests  # noqa: E402,F401

# Smart linking runs after linking and before PR automation so created/auto-linked items get automated & linkbacked.
from plane.integrations.github import smart_linking  # noqa: E402,F401

# Automation runs after linking for the same event (registration order).
from plane.integrations.github import (  # noqa: E402,F401
    cancellation,
    checks,
    comment_sync,
    commits,
    git_workflow,
    historical_import,
    issue_handlers,
    pr_automation,
    previews,
)
from plane.integrations.github import automations  # noqa: E402,F401

# Celery tasks for the AGENTS.md conventions sync (no webhook handlers; imported so workers register them).
from plane.integrations.agents import agents_md  # noqa: E402,F401

# Notifications and outgoing webhook events run last, once entities, links and checks are current.
from plane.integrations.github import notifications  # noqa: E402,F401

logger = logging.getLogger("plane.integrations")


@on(Provider.GITHUB, "ping")
@on(Provider.GITHUB_ENTERPRISE, "ping")
def handle_ping(ctx: EventContext):
    logger.info(
        "GitHub webhook ping received", extra={"zen": ctx.payload.get("zen"), "hook_id": ctx.payload.get("hook_id")}
    )
    return "pong"


@on(Provider.GITHUB, "meta", "deleted")
@on(Provider.GITHUB_ENTERPRISE, "meta", "deleted")
def handle_app_webhook_deleted(ctx: EventContext):
    # The App's webhook was deleted on GitHub: nothing more will arrive until it is recreated.
    logger.warning("GitHub App webhook was deleted on GitHub", extra={"hook_id": ctx.payload.get("hook_id")})
    return "webhook-deleted"
