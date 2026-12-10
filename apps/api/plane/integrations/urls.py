# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from django.urls import path

from plane.integrations.api import automation, development, historical_import, issue_sync, views
from plane.integrations.webhooks.views import github_webhook

urlpatterns = [
    path("github/webhook/", github_webhook, name="integrations-github-webhook"),
    # Instance setup (God Mode)
    path("github/app/", views.GitHubAppAdminEndpoint.as_view(), name="integrations-github-app"),
    path("github/app/manifest/", views.GitHubAppManifestEndpoint.as_view(), name="integrations-github-manifest"),
    path(
        "github/app/manifest/callback/",
        views.GitHubAppManifestCallbackEndpoint.as_view(),
        name="integrations-github-manifest-callback",
    ),
    # Browser callbacks from GitHub
    path(
        "github/install/callback/",
        views.GitHubInstallCallbackEndpoint.as_view(),
        name="integrations-github-install-callback",
    ),
    path("github/oauth/callback/", views.GitHubOAuthCallbackEndpoint.as_view(), name="integrations-github-oauth"),
    # Workspace
    path("workspaces/<str:slug>/github/", views.WorkspaceGitHubEndpoint.as_view(), name="integrations-ws-github"),
    path(
        "workspaces/<str:slug>/github/install/",
        views.WorkspaceGitHubInstallEndpoint.as_view(),
        name="integrations-ws-github-install",
    ),
    path(
        "workspaces/<str:slug>/github/installations/<uuid:pk>/",
        views.WorkspaceGitHubInstallationEndpoint.as_view(),
        name="integrations-ws-github-installation",
    ),
    path(
        "workspaces/<str:slug>/github/user-mappings/",
        views.WorkspaceGitHubUserMappingEndpoint.as_view(),
        name="integrations-ws-github-user-mappings",
    ),
    path(
        "workspaces/<str:slug>/github/user-mappings/<uuid:pk>/",
        views.WorkspaceGitHubUserMappingDetailEndpoint.as_view(),
        name="integrations-ws-github-user-mapping",
    ),
    path(
        "workspaces/<str:slug>/github/settings/",
        development.WorkspaceGitHubSettingsEndpoint.as_view(),
        name="integrations-ws-github-settings",
    ),
    path(
        "workspaces/<str:slug>/github/automation/",
        automation.WorkspaceAutomationSummaryEndpoint.as_view(),
        name="integrations-ws-github-automation",
    ),
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/github/automation/",
        automation.ProjectAutomationEndpoint.as_view(),
        name="integrations-project-github-automation",
    ),
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/github/badges/",
        development.ProjectPullRequestBadgesEndpoint.as_view(),
        name="integrations-project-github-badges",
    ),
    path(
        "workspaces/<str:slug>/github/issue-sync/",
        issue_sync.IssueSyncMappingsEndpoint.as_view(),
        name="integrations-ws-github-issue-sync",
    ),
    path(
        "workspaces/<str:slug>/github/issue-sync/<uuid:pk>/",
        issue_sync.IssueSyncMappingDetailEndpoint.as_view(),
        name="integrations-ws-github-issue-sync-detail",
    ),
    path(
        "workspaces/<str:slug>/github/issue-sync/<uuid:pk>/imports/",
        historical_import.IssueImportJobsEndpoint.as_view(),
        name="integrations-ws-github-issue-imports",
    ),
    path(
        "workspaces/<str:slug>/github/issue-sync/<uuid:pk>/imports/<uuid:job_id>/<str:action>/",
        historical_import.IssueImportJobActionEndpoint.as_view(),
        name="integrations-ws-github-issue-import-action",
    ),
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/issues/<uuid:issue_id>/github/create-issue/",
        issue_sync.IssueCreateOnGitHubEndpoint.as_view(),
        name="integrations-issue-github-create",
    ),
    path(
        "workspaces/<str:slug>/github/my-preferences/",
        development.MyGitHubPreferencesEndpoint.as_view(),
        name="integrations-ws-github-my-preferences",
    ),
    path(
        "workspaces/<str:slug>/github/autolinks/sync/",
        development.WorkspaceAutolinksSyncEndpoint.as_view(),
        name="integrations-ws-github-autolinks-sync",
    ),
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/issues/<uuid:issue_id>/github/branch-copied/",
        development.IssueBranchCopiedEndpoint.as_view(),
        name="integrations-issue-branch-copied",
    ),
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/issues/<uuid:issue_id>/github/create-branch/",
        development.IssueCreateBranchEndpoint.as_view(),
        name="integrations-issue-create-branch",
    ),
    # Work item development panel
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/issues/<uuid:issue_id>/development/",
        development.IssueDevelopmentEndpoint.as_view(),
        name="integrations-issue-development",
    ),
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/issues/<uuid:issue_id>/development/<uuid:link_id>/",
        development.IssueDevelopmentLinkEndpoint.as_view(),
        name="integrations-issue-development-link",
    ),
    # Current user
    path("users/me/github/", views.UserGitHubAccountEndpoint.as_view(), name="integrations-me-github"),
    path("users/me/github/connect/", views.UserGitHubConnectEndpoint.as_view(), name="integrations-me-github-connect"),
]
