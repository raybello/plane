# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from django.urls import path

from plane.integrations.api import (
    agent_conventions,
    agent_triggers,
    agents,
    automation,
    automations,
    development,
    diff,
    historical_import,
    issue_sync,
    operations,
    reviews,
    smart_linking,
    views,
)
from plane.integrations.api import agent_docs
from plane.integrations.mcp.http import mcp_endpoint
from plane.integrations.webhooks.views import github_webhook

urlpatterns = [
    path("github/webhook/", github_webhook, name="integrations-github-webhook"),
    # MCP streamable HTTP (AGENT_PLAN A3); with and without the slash, since MCP clients vary
    path("mcp/", mcp_endpoint, name="integrations-mcp"),
    # Agent API docs (AGENT_PLAN E3): OpenAPI document and llms.txt, public.
    path("openapi.json", agent_docs.openapi_json, name="integrations-openapi"),
    path("llms.txt", agent_docs.llms, name="integrations-llms"),
    path("mcp", mcp_endpoint, name="integrations-mcp-noslash"),
    # Instance setup (God Mode)
    path("github/app/", views.GitHubAppAdminEndpoint.as_view(), name="integrations-github-app"),
    path("github/app/manifest/", views.GitHubAppManifestEndpoint.as_view(), name="integrations-github-manifest"),
    path(
        "github/app/manifest/callback/",
        views.GitHubAppManifestCallbackEndpoint.as_view(),
        name="integrations-github-manifest-callback",
    ),
    # Instance health (God Mode)
    path("github/health/", operations.IntegrationHealthEndpoint.as_view(), name="integrations-github-health"),
    path(
        "github/health/deliveries/",
        operations.DeliveryListEndpoint.as_view(),
        name="integrations-github-health-deliveries",
    ),
    path(
        "github/health/deliveries/replay/",
        operations.DeliveryBulkReplayEndpoint.as_view(),
        name="integrations-github-health-bulk-replay",
    ),
    path(
        "github/health/deliveries/prune/",
        operations.DeliveryPruneEndpoint.as_view(),
        name="integrations-github-health-prune",
    ),
    path(
        "github/health/deliveries/<uuid:pk>/",
        operations.DeliveryDetailEndpoint.as_view(),
        name="integrations-github-health-delivery",
    ),
    path(
        "github/health/deliveries/<uuid:pk>/replay/",
        operations.DeliveryReplayEndpoint.as_view(),
        name="integrations-github-health-replay",
    ),
    path(
        "github/health/hook-deliveries/",
        operations.GitHubHookDeliveriesEndpoint.as_view(),
        name="integrations-github-health-hook-deliveries",
    ),
    path(
        "github/health/hook-deliveries/<int:hook_delivery_id>/redeliver/",
        operations.GitHubHookRedeliverEndpoint.as_view(),
        name="integrations-github-health-redeliver",
    ),
    path("github/health/test/", operations.GitHubHookTestEndpoint.as_view(), name="integrations-github-health-test"),
    path(
        "github/health/rate-limits/",
        operations.RateLimitEndpoint.as_view(),
        name="integrations-github-health-rate-limits",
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
        "workspaces/<str:slug>/github/installations/attach/",
        views.WorkspaceGitHubAttachInstallationEndpoint.as_view(),
        name="integrations-ws-github-attach-installation",
    ),
    path(
        "workspaces/<str:slug>/github/installations/<uuid:pk>/",
        views.WorkspaceGitHubInstallationEndpoint.as_view(),
        name="integrations-ws-github-installation",
    ),
    path(
        "workspaces/<str:slug>/github/installations/<uuid:pk>/resync/",
        operations.InstallationResyncEndpoint.as_view(),
        name="integrations-ws-github-installation-resync",
    ),
    path(
        "workspaces/<str:slug>/github/sync-errors/",
        operations.SyncErrorsEndpoint.as_view(),
        name="integrations-ws-github-sync-errors",
    ),
    path(
        "workspaces/<str:slug>/github/sync-errors/retry/",
        operations.SyncErrorRetryAllEndpoint.as_view(),
        name="integrations-ws-github-sync-errors-retry",
    ),
    path(
        "workspaces/<str:slug>/github/sync-errors/<uuid:pk>/",
        operations.SyncErrorDetailEndpoint.as_view(),
        name="integrations-ws-github-sync-error",
    ),
    path(
        "workspaces/<str:slug>/github/reset/",
        operations.WorkspaceResetEndpoint.as_view(),
        name="integrations-ws-github-reset",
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
        "workspaces/<str:slug>/github/suggestions/",
        smart_linking.SmartLinkingSuggestionsEndpoint.as_view(),
        name="integrations-ws-github-suggestions",
    ),
    path(
        "workspaces/<str:slug>/github/suggestions/<uuid:entity_id>/accept/",
        smart_linking.SmartLinkingSuggestionAcceptEndpoint.as_view(),
        name="integrations-ws-github-suggestion-accept",
    ),
    path(
        "workspaces/<str:slug>/github/suggestions/<uuid:entity_id>/dismiss/",
        smart_linking.SmartLinkingSuggestionDismissEndpoint.as_view(),
        name="integrations-ws-github-suggestion-dismiss",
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
        "workspaces/<str:slug>/projects/<uuid:project_id>/automations/",
        automations.ProjectAutomationRulesEndpoint.as_view(),
        name="integrations-project-automations",
    ),
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/automations/executions/",
        automations.ProjectAutomationExecutionsEndpoint.as_view(),
        name="integrations-project-automation-executions",
    ),
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/automations/<uuid:rule_id>/",
        automations.ProjectAutomationRuleDetailEndpoint.as_view(),
        name="integrations-project-automation-detail",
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
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/issues/<uuid:issue_id>/development/prs/<uuid:entity_id>/diff/",
        diff.IssuePullRequestDiffEndpoint.as_view(),
        name="integrations-issue-development-pr-diff",
    ),
    # Pull request views
    path(
        "workspaces/<str:slug>/github/pull-requests/<uuid:entity_id>/diff/",
        diff.WorkspacePullRequestDiffEndpoint.as_view(),
        name="integrations-ws-pr-diff",
    ),
    path(
        "workspaces/<str:slug>/github/reviews/",
        reviews.WorkspaceReviewsEndpoint.as_view(),
        name="integrations-ws-reviews",
    ),
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/github/pull-requests/",
        reviews.ProjectPullRequestsEndpoint.as_view(),
        name="integrations-project-pull-requests",
    ),
    # Agent conventions (E1/E2)
    path(
        "workspaces/<str:slug>/github/agent-conventions/",
        agent_conventions.WorkspaceAgentConventionsEndpoint.as_view(),
        name="integrations-ws-agent-conventions",
    ),
    path(
        "workspaces/<str:slug>/github/agent-conventions/repositories/<uuid:pk>/",
        agent_conventions.WorkspaceAgentConventionsRepositoryEndpoint.as_view(),
        name="integrations-ws-agent-conventions-repository",
    ),
    path(
        "workspaces/<str:slug>/github/agent-conventions/sync/",
        agent_conventions.WorkspaceAgentConventionsSyncEndpoint.as_view(),
        name="integrations-ws-agent-conventions-sync",
    ),
    # Agent members, scoped tokens and queue (D1, D3, D4)
    path("workspaces/<str:slug>/agents/", agents.WorkspaceAgentsEndpoint.as_view(), name="integrations-ws-agents"),
    path(
        "workspaces/<str:slug>/agents/queue/",
        agents.WorkspaceAgentQueueEndpoint.as_view(),
        name="integrations-ws-agent-queue",
    ),
    path(
        "workspaces/<str:slug>/agents/<uuid:pk>/",
        agents.WorkspaceAgentDetailEndpoint.as_view(),
        name="integrations-ws-agent",
    ),
    path(
        "workspaces/<str:slug>/agents/<uuid:pk>/tokens/",
        agents.WorkspaceAgentTokensEndpoint.as_view(),
        name="integrations-ws-agent-tokens",
    ),
    path(
        "workspaces/<str:slug>/agents/<uuid:pk>/tokens/<uuid:token_id>/",
        agents.WorkspaceAgentTokenDetailEndpoint.as_view(),
        name="integrations-ws-agent-token",
    ),
    # Agent triggers: subscriptions, loop guards and dispatches (C1, C3)
    *agent_triggers.urlpatterns,
    # Current user
    path("users/me/github/", views.UserGitHubAccountEndpoint.as_view(), name="integrations-me-github"),
    path("users/me/github/connect/", views.UserGitHubConnectEndpoint.as_view(), name="integrations-me-github-connect"),
]
