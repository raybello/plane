# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from django.urls import path

from plane.integrations.webhooks.views import github_webhook

urlpatterns = [
    path("github/webhook/", github_webhook, name="integrations-github-webhook"),
]
