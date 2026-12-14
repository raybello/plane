# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Workspace-level integration settings with typed defaults."""

from typing import Any, Dict

from plane.integrations.constants import Provider
from plane.integrations.models import IntegrationSetting

DEFAULTS: Dict[str, Any] = {
    # "linear": IDs in branch/title close; magic words in descriptions.
    # "plane": [KEY-1] closes (automation); bare KEY-1 is a reference.
    "magic_word_mode": "linear",
    # Comment on GitHub PRs, commits and issues listing the linked work items.
    "linkback_enabled": True,
    # Assign the PR author to an unassigned work item when a PR links it.
    "auto_assign_author": True,
    # Template for "Copy git branch name": {username} {identifier} {IDENTIFIER} {project} {number} {title}.
    "branch_name_format": "{username}/{identifier}-{title}",
    # When someone copies a branch name: move the item to started / assign them if unassigned.
    "start_on_branch_copy": False,
    "assign_on_branch_copy": False,
    # Keep GitHub autolinks (KEY-123 -> Plane) on connected repos. Needs repository administration permission.
    "autolinks_enabled": False,
    # Close a work item's open PRs when it's cancelled or marked a duplicate (unless another open item needs them).
    "close_prs_on_cancel": True,
    # Closing a PR that carries this label counts as merged (for merge queues outside GitHub).
    "externally_merged_label": "externally-merged",
    # Inbox notifications for review requests, reviews, failing checks and merges.
    "pr_notifications": True,
    # Send work_item.pr_* events to workspace webhooks that subscribe to work item events.
    "pr_webhook_events": True,
    # Allow fetching pull request file diffs (requires contents:read on the GitHub App installation).
    "code_access_enabled": True,
    # Create a new work item when a PR title or description mentions PROJ-NEW.
    "create_from_new_enabled": True,
    # Use the instance LLM to populate title, description, labels, cycle and module for PROJ-NEW items.
    "ai_issue_from_pr_enabled": True,
    # Auto-link high-confidence matching work items (and suggest medium-confidence ones) when a PR merges.
    "auto_link_on_merge_enabled": True,
    # Create a closing work item on merge when a PR has no linked work items and no high-confidence match.
    "auto_create_on_merge_enabled": False,
    # Optional default project UUID for auto-create on merge (empty = repository's mapped project).
    "auto_create_on_merge_project_id": "",
    # Repository ids (IntegrationRepository UUIDs) whose AGENTS.md / CLAUDE.md the App keeps in sync with
    # the generated "Plane conventions for coding agents" block (agents/agents_md.py). Needs contents: write.
    "agents_md_sync_repositories": [],
    # Adding this label to a work item queues it for agents (work_item.assigned_to_agent), like assigning an agent.
    "agent_ready_label": "agent:ready",
    "agent_ready_label_enabled": True,
    # When a registered agent's PR or commit links a work item with no agent assigned, assign the agent too (D2).
    # The person who dispatched the agent is assigned by auto_assign_author either way, never the bot.
    "agent_assign_on_pr": True,
    # AGENT_PLAN F1: when an agent's PR merges, post its Summary/Test plan to the work items and tick the
    # checklist items the PR body reports as done.
    "agent_pr_summary_on_merge": False,
    # AGENT_PLAN F2: `/plane split [KEY-1]` on a PR turns its unchecked task list items into sub-work-items.
    "pr_split_command_enabled": True,
}

CHOICES = {"magic_word_mode": {"linear", "plane"}}


def get_settings(workspace_id, provider: str = Provider.GITHUB) -> Dict[str, Any]:
    values = {key: list(value) if isinstance(value, list) else value for key, value in DEFAULTS.items()}
    for row in IntegrationSetting.objects.filter(workspace_id=workspace_id, provider=provider, key__in=DEFAULTS):
        values[row.key] = row.value.get("value", DEFAULTS[row.key]) if isinstance(row.value, dict) else row.value
    return values


def get_setting(workspace_id, key: str, provider: str = Provider.GITHUB) -> Any:
    return get_settings(workspace_id, provider)[key]


def update_settings(workspace_id, data: Dict[str, Any], provider: str = Provider.GITHUB) -> Dict[str, Any]:
    for key, value in data.items():
        if key not in DEFAULTS:
            continue
        default = DEFAULTS[key]
        if isinstance(default, bool):
            value = bool(value)
        elif isinstance(default, str):
            value = str(value or "").strip()[:200] or default
        elif isinstance(default, list):
            if not isinstance(value, (list, tuple)):
                raise ValueError(f"{key} must be a list")
            value = sorted({str(item).strip() for item in value if str(item or "").strip()})[:500]
        if key in CHOICES and value not in CHOICES[key]:
            raise ValueError(f"{key} must be one of {sorted(CHOICES[key])}")
        IntegrationSetting.objects.update_or_create(
            workspace_id=workspace_id, provider=provider, key=key, defaults={"value": {"value": value}}
        )
    return get_settings(workspace_id, provider)
