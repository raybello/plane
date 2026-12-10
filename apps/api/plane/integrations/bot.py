# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""The per-workspace bot user that integration changes are attributed to."""

import uuid
from urllib.parse import urlparse

from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.db import IntegrityError, transaction

from plane.db.models import ProjectMember, User, WorkspaceMember
from plane.integrations.constants import BOT_TYPE_GITHUB

MEMBER_ROLE = 15


def _bot_email(workspace_id) -> str:
    host = urlparse(settings.WEB_URL or "").hostname or "plane.local"
    return f"github_bot_{workspace_id}@{host}"


def get_or_create_github_bot(workspace) -> User:
    username = f"github_bot_{workspace.id}"
    bot = User.objects.filter(username=username).first()
    if bot is None:
        try:
            with transaction.atomic():
                bot = User.objects.create(
                    username=username,
                    display_name="GitHub",
                    first_name="GitHub",
                    last_name="",
                    is_bot=True,
                    bot_type=BOT_TYPE_GITHUB,
                    email=_bot_email(workspace.id),
                    password=make_password(uuid.uuid4().hex),
                    is_password_autoset=True,
                )
        except IntegrityError:
            bot = User.objects.get(username=username)

    WorkspaceMember.objects.get_or_create(
        workspace=workspace, member=bot, defaults={"role": MEMBER_ROLE, "company_role": ""}
    )
    return bot


def ensure_bot_project_member(project, bot: User) -> None:
    """The bot must be a project member to create or update work items in it."""
    member, created = ProjectMember.objects.get_or_create(
        project=project,
        member=bot,
        defaults={"role": MEMBER_ROLE, "workspace_id": project.workspace_id},
    )
    if not created and not member.is_active:
        member.is_active = True
        member.save(update_fields=["is_active"])
