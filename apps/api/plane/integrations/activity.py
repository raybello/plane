# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Work item activity entries for integration events.

Rows are written straight to IssueActivity (field="github"), so the upstream
activity task does not need a new mapper entry. State changes made by
automation go through Plane's normal issue_activity task instead, so they
render and notify like any other state change.
"""

import time
from typing import Optional

from plane.db.models import IssueActivity

ACTIVITY_FIELD = "github"


def record_integration_activity(
    issue,
    *,
    verb: str,
    comment: str,
    actor=None,
    new_value: Optional[str] = None,
    old_value: Optional[str] = None,
    new_identifier=None,
    field: str = ACTIVITY_FIELD,
) -> IssueActivity:
    return IssueActivity.objects.create(
        issue=issue,
        project_id=issue.project_id,
        workspace_id=issue.workspace_id,
        verb=verb,
        field=field,
        comment=comment,
        new_value=new_value,
        old_value=old_value,
        new_identifier=new_identifier,
        actor=actor,
        epoch=int(time.time()),
    )
