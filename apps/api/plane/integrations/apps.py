# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from django.apps import AppConfig


class IntegrationsConfig(AppConfig):
    name = "plane.integrations"
    label = "integrations"
    verbose_name = "Integrations"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self):
        # Register the built-in event handlers with the router.
        from plane.integrations import signals  # noqa: F401
        from plane.integrations.agents import queue  # noqa: F401
        from plane.integrations.github import handlers  # noqa: F401

        # Agent feedback events and their delivery (C1); after the GitHub handlers, so checks are fresh.
        from plane.integrations.agents import dispatch, feedback  # noqa: F401

        # Agent PR summary on merge and /plane split (F1, F2); after link reconciliation.
        from plane.integrations.agents import completion  # noqa: F401
