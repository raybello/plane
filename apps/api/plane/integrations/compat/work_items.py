# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Which work items the MCP compatibility routes act on."""

from plane.db.models import Issue


def work_items():
    """CE's `Issue.issue_objects` plus items still in triage (intake), so agents can read, relate, log time on and look
    up pages for an intake item before it's accepted. Drafts, archived and deleted items, and items of archived
    projects, stay excluded."""
    return Issue.objects.filter(
        deleted_at__isnull=True, archived_at__isnull=True, project__archived_at__isnull=True, is_draft=False
    )
