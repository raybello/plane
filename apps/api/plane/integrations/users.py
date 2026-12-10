# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Resolve provider identities to Plane users inside a workspace."""

from typing import Optional

from plane.db.models import User, WorkspaceMember
from plane.integrations.models import ExternalUserMapping, IntegrationUserAccount


def find_plane_user(
    workspace_id, *, provider: str, host: str, external_user_id: Optional[int] = None, login: Optional[str] = None
) -> Optional[User]:
    """A Plane user for a GitHub identity: an admin mapping wins, then a connected personal account.

    Only active members of the workspace are returned.
    """
    member_ids = WorkspaceMember.objects.filter(workspace_id=workspace_id, is_active=True).values("member_id")

    mappings = ExternalUserMapping.objects.filter(
        workspace_id=workspace_id, provider=provider, host=host, user_id__in=member_ids
    )
    accounts = IntegrationUserAccount.objects.filter(provider=provider, host=host, user_id__in=member_ids)

    if external_user_id is not None:
        mapping = mappings.filter(external_user_id=external_user_id).select_related("user").first()
        if mapping:
            return mapping.user
        account = accounts.filter(external_user_id=external_user_id).select_related("user").first()
        if account:
            return account.user
    if login:
        mapping = mappings.filter(login__iexact=login).select_related("user").first()
        if mapping:
            return mapping.user
        account = accounts.filter(login__iexact=login).select_related("user").first()
        if account:
            return account.user
    return None
