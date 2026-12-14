/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { API_BASE_URL } from "@plane/constants";
import type {
  TAgentConventions,
  TAgentConventionsRepository,
  TAgentDispatch,
  TAgentDispatchList,
  TAgentSubscription,
  TAgentSubscriptionPayload,
  TAgentTriggerSettings,
  TAgentTriggersOverview,
  TAutomationExecutionsResponse,
  TAutomationRule,
  TAutomationRuleAction,
  TAutomationRuleCondition,
  TAutomationSummary,
  TDevelopmentLink,
  TDevelopmentResponse,
  TGitHubAccount,
  TGitHubInstallation,
  TGitHubSettings,
  TGitHubUserMapping,
  TImportJob,
  TImportJobFilters,
  TIssueSyncMapping,
  TIssueSyncOptions,
  TLinkType,
  TProjectAutomation,
  TProjectAutomationRule,
  TProjectAutomationRulesResponse,
  TProjectPullRequestsParams,
  TProjectPullRequestsResponse,
  TPullRequestBadges,
  TPullRequestDiffResponse,
  TPullRequestSuggestionGroup,
  TSyncError,
  TWorkspaceGitHub,
  TWorkspaceResetResult,
  TWorkspaceReviewsResponse,
  TAgentLoopState,
  TAgentQueue,
  TAgentToken,
  TAgentTokenScope,
  TIntegrationAgent,
  TIntegrationAgentPayload,
} from "@/components/integrations/github/types";
import { APIService } from "@/services/api.service";

function unwrap<T>(promise: Promise<{ data: T }>): Promise<T> {
  return promise
    .then((response) => response?.data)
    .catch((error) => {
      throw error?.response?.data ?? error;
    });
}

export class GitHubIntegrationService extends APIService {
  constructor() {
    super(API_BASE_URL);
  }

  getWorkspace(workspaceSlug: string): Promise<TWorkspaceGitHub> {
    return unwrap(this.get(`/api/integrations/workspaces/${workspaceSlug}/github/`));
  }

  startInstall(workspaceSlug: string): Promise<{ url: string }> {
    return unwrap(this.post(`/api/integrations/workspaces/${workspaceSlug}/github/install/`));
  }

  attachInstallation(workspaceSlug: string, externalInstallationId: number): Promise<TGitHubInstallation> {
    return unwrap(
      this.post(`/api/integrations/workspaces/${workspaceSlug}/github/installations/attach/`, {
        external_installation_id: externalInstallationId,
      })
    );
  }

  syncInstallation(workspaceSlug: string, installationId: string): Promise<TGitHubInstallation> {
    return unwrap(this.post(`/api/integrations/workspaces/${workspaceSlug}/github/installations/${installationId}/`));
  }

  disconnectInstallation(workspaceSlug: string, installationId: string): Promise<void> {
    return unwrap(this.delete(`/api/integrations/workspaces/${workspaceSlug}/github/installations/${installationId}/`));
  }

  resyncInstallation(workspaceSlug: string, installationId: string, pullRequests = true): Promise<TGitHubInstallation> {
    return unwrap(
      this.post(`/api/integrations/workspaces/${workspaceSlug}/github/installations/${installationId}/resync/`, {
        pull_requests: pullRequests,
      })
    );
  }

  listSyncErrors(workspaceSlug: string): Promise<TSyncError[]> {
    return unwrap(this.get(`/api/integrations/workspaces/${workspaceSlug}/github/sync-errors/`));
  }

  retrySyncError(workspaceSlug: string, recordId: string): Promise<{ retried: string }> {
    return unwrap(this.post(`/api/integrations/workspaces/${workspaceSlug}/github/sync-errors/${recordId}/`));
  }

  dismissSyncError(workspaceSlug: string, recordId: string): Promise<void> {
    return unwrap(this.delete(`/api/integrations/workspaces/${workspaceSlug}/github/sync-errors/${recordId}/`));
  }

  retryAllSyncErrors(workspaceSlug: string): Promise<{ retried: number }> {
    return unwrap(this.post(`/api/integrations/workspaces/${workspaceSlug}/github/sync-errors/retry/`));
  }

  resetWorkspace(workspaceSlug: string, confirm: string): Promise<TWorkspaceResetResult> {
    return unwrap(this.post(`/api/integrations/workspaces/${workspaceSlug}/github/reset/`, { confirm }));
  }

  listUserMappings(workspaceSlug: string): Promise<TGitHubUserMapping[]> {
    return unwrap(this.get(`/api/integrations/workspaces/${workspaceSlug}/github/user-mappings/`));
  }

  addUserMapping(workspaceSlug: string, data: { login: string; user_id: string }): Promise<TGitHubUserMapping> {
    return unwrap(this.post(`/api/integrations/workspaces/${workspaceSlug}/github/user-mappings/`, data));
  }

  removeUserMapping(workspaceSlug: string, mappingId: string): Promise<void> {
    return unwrap(this.delete(`/api/integrations/workspaces/${workspaceSlug}/github/user-mappings/${mappingId}/`));
  }

  getSettings(workspaceSlug: string): Promise<TGitHubSettings> {
    return unwrap(this.get(`/api/integrations/workspaces/${workspaceSlug}/github/settings/`));
  }

  updateSettings(workspaceSlug: string, data: Partial<TGitHubSettings>): Promise<TGitHubSettings> {
    return unwrap(this.patch(`/api/integrations/workspaces/${workspaceSlug}/github/settings/`, data));
  }

  listSuggestions(workspaceSlug: string): Promise<TPullRequestSuggestionGroup[]> {
    return unwrap(this.get(`/api/integrations/workspaces/${workspaceSlug}/github/suggestions/`));
  }

  acceptSuggestion(
    workspaceSlug: string,
    entityId: string,
    data: { issue_id: string; link_type?: TLinkType }
  ): Promise<{ entity_id: string; issue_id: string; status: string; link: TDevelopmentLink }> {
    return unwrap(
      this.post(`/api/integrations/workspaces/${workspaceSlug}/github/suggestions/${entityId}/accept/`, data)
    );
  }

  dismissSuggestion(
    workspaceSlug: string,
    entityId: string,
    issueId: string
  ): Promise<{ entity_id: string; issue_id: string; status: string }> {
    return unwrap(
      this.post(`/api/integrations/workspaces/${workspaceSlug}/github/suggestions/${entityId}/dismiss/`, {
        issue_id: issueId,
      })
    );
  }

  getAutomationSummary(workspaceSlug: string): Promise<TAutomationSummary[]> {
    return unwrap(this.get(`/api/integrations/workspaces/${workspaceSlug}/github/automation/`));
  }

  getProjectAutomation(workspaceSlug: string, projectId: string): Promise<TProjectAutomation> {
    return unwrap(this.get(`/api/integrations/workspaces/${workspaceSlug}/projects/${projectId}/github/automation/`));
  }

  saveProjectAutomation(
    workspaceSlug: string,
    projectId: string,
    data: { enabled: boolean; prevent_backwards: boolean; rules: TAutomationRule[] }
  ): Promise<TProjectAutomation> {
    return unwrap(
      this.put(`/api/integrations/workspaces/${workspaceSlug}/projects/${projectId}/github/automation/`, data)
    );
  }

  getProjectAutomationRules(workspaceSlug: string, projectId: string): Promise<TProjectAutomationRulesResponse> {
    return unwrap(this.get(`/api/integrations/workspaces/${workspaceSlug}/projects/${projectId}/automations/`));
  }

  createProjectAutomationRule(
    workspaceSlug: string,
    projectId: string,
    data: {
      name: string;
      enabled: boolean;
      priority: number;
      trigger_type: string;
      conditions: TAutomationRuleCondition;
      actions: TAutomationRuleAction[];
    }
  ): Promise<TProjectAutomationRule> {
    return unwrap(this.post(`/api/integrations/workspaces/${workspaceSlug}/projects/${projectId}/automations/`, data));
  }

  updateProjectAutomationRule(
    workspaceSlug: string,
    projectId: string,
    ruleId: string,
    data: Partial<{
      name: string;
      enabled: boolean;
      priority: number;
      trigger_type: string;
      conditions: TAutomationRuleCondition;
      actions: TAutomationRuleAction[];
    }>
  ): Promise<TProjectAutomationRule> {
    return unwrap(
      this.patch(`/api/integrations/workspaces/${workspaceSlug}/projects/${projectId}/automations/${ruleId}/`, data)
    );
  }

  deleteProjectAutomationRule(workspaceSlug: string, projectId: string, ruleId: string): Promise<void> {
    return unwrap(
      this.delete(`/api/integrations/workspaces/${workspaceSlug}/projects/${projectId}/automations/${ruleId}/`)
    );
  }

  getProjectAutomationExecutions(
    workspaceSlug: string,
    projectId: string,
    params?: { rule_id?: string; status?: string; limit?: number; offset?: number }
  ): Promise<TAutomationExecutionsResponse> {
    const query = new URLSearchParams();
    if (params?.rule_id) query.set("rule_id", params.rule_id);
    if (params?.status) query.set("status", params.status);
    if (params?.limit) query.set("limit", String(params.limit));
    if (params?.offset) query.set("offset", String(params.offset));
    const suffix = query.toString() ? `?${query.toString()}` : "";
    return unwrap(
      this.get(`/api/integrations/workspaces/${workspaceSlug}/projects/${projectId}/automations/executions/${suffix}`)
    );
  }

  getPullRequestBadges(workspaceSlug: string, projectId: string): Promise<TPullRequestBadges> {
    return unwrap(this.get(`/api/integrations/workspaces/${workspaceSlug}/projects/${projectId}/github/badges/`));
  }

  getReviews(workspaceSlug: string): Promise<TWorkspaceReviewsResponse> {
    return unwrap(this.get(`/api/integrations/workspaces/${workspaceSlug}/github/reviews/`));
  }

  getProjectPullRequests(
    workspaceSlug: string,
    projectId: string,
    params?: TProjectPullRequestsParams
  ): Promise<TProjectPullRequestsResponse> {
    const query = new URLSearchParams();
    if (params?.state?.length) query.set("state", params.state.join(","));
    if (params?.author) query.set("author", params.author);
    if (params?.repository) query.set("repository", params.repository);
    if (params?.failing) query.set("failing", "1");
    if (params?.linked) query.set("linked", params.linked);
    if (params?.q?.trim()) query.set("q", params.q.trim());
    if (typeof params?.limit === "number") query.set("limit", String(params.limit));
    if (typeof params?.offset === "number" && params.offset > 0) query.set("offset", String(params.offset));
    const qs = query.toString();
    const path = `/api/integrations/workspaces/${workspaceSlug}/projects/${projectId}/github/pull-requests/`;
    return unwrap(this.get(qs ? `${path}?${qs}` : path));
  }

  getIssueSync(workspaceSlug: string): Promise<TIssueSyncOptions> {
    return unwrap(this.get(`/api/integrations/workspaces/${workspaceSlug}/github/issue-sync/`));
  }

  createIssueSync(workspaceSlug: string, data: Record<string, unknown>): Promise<TIssueSyncMapping> {
    return unwrap(this.post(`/api/integrations/workspaces/${workspaceSlug}/github/issue-sync/`, data));
  }

  updateIssueSync(workspaceSlug: string, mappingId: string, data: Record<string, unknown>): Promise<TIssueSyncMapping> {
    return unwrap(this.patch(`/api/integrations/workspaces/${workspaceSlug}/github/issue-sync/${mappingId}/`, data));
  }

  removeIssueSync(workspaceSlug: string, mappingId: string): Promise<void> {
    return unwrap(this.delete(`/api/integrations/workspaces/${workspaceSlug}/github/issue-sync/${mappingId}/`));
  }

  listIssueImports(workspaceSlug: string, mappingId: string): Promise<{ jobs: TImportJob[] }> {
    return unwrap(this.get(`/api/integrations/workspaces/${workspaceSlug}/github/issue-sync/${mappingId}/imports/`));
  }

  startIssueImport(workspaceSlug: string, mappingId: string, filters: TImportJobFilters): Promise<TImportJob> {
    return unwrap(
      this.post(`/api/integrations/workspaces/${workspaceSlug}/github/issue-sync/${mappingId}/imports/`, filters)
    );
  }

  cancelIssueImport(workspaceSlug: string, mappingId: string, jobId: string): Promise<TImportJob> {
    return unwrap(
      this.post(`/api/integrations/workspaces/${workspaceSlug}/github/issue-sync/${mappingId}/imports/${jobId}/cancel/`)
    );
  }

  resumeIssueImport(workspaceSlug: string, mappingId: string, jobId: string): Promise<TImportJob> {
    return unwrap(
      this.post(`/api/integrations/workspaces/${workspaceSlug}/github/issue-sync/${mappingId}/imports/${jobId}/resume/`)
    );
  }

  createGitHubIssue(
    workspaceSlug: string,
    projectId: string,
    issueId: string,
    mappingId: string
  ): Promise<{ url: string; number: number }> {
    return unwrap(
      this.post(
        `/api/integrations/workspaces/${workspaceSlug}/projects/${projectId}/issues/${issueId}/github/create-issue/`,
        { mapping_id: mappingId }
      )
    );
  }

  branchCopied(
    workspaceSlug: string,
    projectId: string,
    issueId: string
  ): Promise<{ started: boolean; assigned: boolean }> {
    return unwrap(
      this.post(
        `/api/integrations/workspaces/${workspaceSlug}/projects/${projectId}/issues/${issueId}/github/branch-copied/`
      )
    );
  }

  createBranch(
    workspaceSlug: string,
    projectId: string,
    issueId: string,
    data: { repository_id: string; base_branch?: string; draft_pr: boolean }
  ): Promise<{ branch: string; branch_url: string; pull_request_url?: string }> {
    return unwrap(
      this.post(
        `/api/integrations/workspaces/${workspaceSlug}/projects/${projectId}/issues/${issueId}/github/create-branch/`,
        data
      )
    );
  }

  getMyPreferences(workspaceSlug: string): Promise<{ branch_name_format: string }> {
    return unwrap(this.get(`/api/integrations/workspaces/${workspaceSlug}/github/my-preferences/`));
  }

  updateMyPreferences(
    workspaceSlug: string,
    data: { branch_name_format: string }
  ): Promise<{ branch_name_format: string }> {
    return unwrap(this.patch(`/api/integrations/workspaces/${workspaceSlug}/github/my-preferences/`, data));
  }

  syncAutolinks(workspaceSlug: string): Promise<void> {
    return unwrap(this.post(`/api/integrations/workspaces/${workspaceSlug}/github/autolinks/sync/`));
  }

  getDevelopment(workspaceSlug: string, projectId: string, issueId: string): Promise<TDevelopmentResponse> {
    return unwrap(
      this.get(`/api/integrations/workspaces/${workspaceSlug}/projects/${projectId}/issues/${issueId}/development/`)
    );
  }

  linkPullRequest(
    workspaceSlug: string,
    projectId: string,
    issueId: string,
    data: { url: string; link_type: string }
  ): Promise<TDevelopmentLink> {
    return unwrap(
      this.post(
        `/api/integrations/workspaces/${workspaceSlug}/projects/${projectId}/issues/${issueId}/development/`,
        data
      )
    );
  }

  unlink(workspaceSlug: string, projectId: string, issueId: string, linkId: string): Promise<void> {
    return unwrap(
      this.delete(
        `/api/integrations/workspaces/${workspaceSlug}/projects/${projectId}/issues/${issueId}/development/${linkId}/`
      )
    );
  }

  getPullRequestDiff(
    workspaceSlug: string,
    projectId: string,
    issueId: string,
    entityId: string,
    params?: { page?: number; per_page?: number }
  ): Promise<TPullRequestDiffResponse> {
    const query = new URLSearchParams();
    if (params?.page) query.set("page", String(params.page));
    if (params?.per_page) query.set("per_page", String(params.per_page));
    const suffix = query.toString() ? `?${query.toString()}` : "";
    return unwrap(
      this.get(
        `/api/integrations/workspaces/${workspaceSlug}/projects/${projectId}/issues/${issueId}/development/prs/${entityId}/diff/${suffix}`
      )
    );
  }

  getWorkspacePullRequestDiff(
    workspaceSlug: string,
    entityId: string,
    params?: { page?: number; per_page?: number }
  ): Promise<TPullRequestDiffResponse> {
    const query = new URLSearchParams();
    if (params?.page) query.set("page", String(params.page));
    if (params?.per_page) query.set("per_page", String(params.per_page));
    const suffix = query.toString() ? `?${query.toString()}` : "";
    return unwrap(
      this.get(`/api/integrations/workspaces/${workspaceSlug}/github/pull-requests/${entityId}/diff/${suffix}`)
    );
  }

  getMyAccount(): Promise<{ account: TGitHubAccount | null }> {
    return unwrap(this.get(`/api/integrations/users/me/github/`));
  }

  connectMyAccount(nextPath: string): Promise<{ url: string }> {
    return unwrap(this.post(`/api/integrations/users/me/github/connect/`, { next_path: nextPath }));
  }

  disconnectMyAccount(): Promise<void> {
    return unwrap(this.delete(`/api/integrations/users/me/github/`));
  }

  getAgentConventions(workspaceSlug: string, repository?: string): Promise<TAgentConventions> {
    const suffix = repository ? `?repository=${encodeURIComponent(repository)}` : "";
    return unwrap(this.get(`/api/integrations/workspaces/${workspaceSlug}/github/agent-conventions/${suffix}`));
  }

  setAgentConventionsSync(
    workspaceSlug: string,
    repositoryId: string,
    enabled: boolean
  ): Promise<TAgentConventionsRepository> {
    return unwrap(
      this.patch(
        `/api/integrations/workspaces/${workspaceSlug}/github/agent-conventions/repositories/${repositoryId}/`,
        {
          enabled,
        }
      )
    );
  }

  syncAgentConventions(workspaceSlug: string, repositoryId?: string): Promise<{ repository_ids: string[] }> {
    return unwrap(
      this.post(
        `/api/integrations/workspaces/${workspaceSlug}/github/agent-conventions/sync/`,
        repositoryId ? { repository_id: repositoryId } : {}
      )
    );
  }

  // --- Agent triggers (C1, C3) ---

  getAgentTriggers(workspaceSlug: string): Promise<TAgentTriggersOverview> {
    return unwrap(this.get(`/api/integrations/workspaces/${workspaceSlug}/agent-triggers/`));
  }

  updateAgentTriggerSettings(
    workspaceSlug: string,
    projectId: string,
    data: Partial<Omit<TAgentTriggerSettings, "project_id" | "updated_at">>
  ): Promise<TAgentTriggerSettings> {
    return unwrap(
      this.patch(`/api/integrations/workspaces/${workspaceSlug}/projects/${projectId}/agent-triggers/settings/`, data)
    );
  }

  listAgentSubscriptions(workspaceSlug: string, projectId: string): Promise<TAgentSubscription[]> {
    return unwrap(
      this.get(`/api/integrations/workspaces/${workspaceSlug}/projects/${projectId}/agent-triggers/subscriptions/`)
    );
  }

  createAgentSubscription(
    workspaceSlug: string,
    projectId: string,
    data: TAgentSubscriptionPayload
  ): Promise<TAgentSubscription> {
    return unwrap(
      this.post(
        `/api/integrations/workspaces/${workspaceSlug}/projects/${projectId}/agent-triggers/subscriptions/`,
        data
      )
    );
  }

  updateAgentSubscription(
    workspaceSlug: string,
    projectId: string,
    subscriptionId: string,
    data: TAgentSubscriptionPayload
  ): Promise<TAgentSubscription> {
    return unwrap(
      this.patch(
        `/api/integrations/workspaces/${workspaceSlug}/projects/${projectId}/agent-triggers/subscriptions/${subscriptionId}/`,
        data
      )
    );
  }

  deleteAgentSubscription(workspaceSlug: string, projectId: string, subscriptionId: string): Promise<void> {
    return unwrap(
      this.delete(
        `/api/integrations/workspaces/${workspaceSlug}/projects/${projectId}/agent-triggers/subscriptions/${subscriptionId}/`
      )
    );
  }

  listAgentDispatches(
    workspaceSlug: string,
    params: { project_id?: string; status?: string; subscription_id?: string; page?: number; per_page?: number }
  ): Promise<TAgentDispatchList> {
    const query = new URLSearchParams();
    Object.entries(params).forEach(([key, value]) => {
      if (value !== undefined && value !== "") query.set(key, String(value));
    });
    const suffix = query.toString() ? `?${query.toString()}` : "";
    return unwrap(this.get(`/api/integrations/workspaces/${workspaceSlug}/agent-triggers/dispatches/${suffix}`));
  }

  replayAgentDispatch(workspaceSlug: string, dispatchId: string): Promise<TAgentDispatch> {
    return unwrap(
      this.post(`/api/integrations/workspaces/${workspaceSlug}/agent-triggers/dispatches/${dispatchId}/replay/`)
    );
  }

  replayFailedAgentDispatches(workspaceSlug: string, projectId?: string): Promise<{ replayed: number }> {
    return unwrap(
      this.post(
        `/api/integrations/workspaces/${workspaceSlug}/agent-triggers/dispatches/replay-failed/`,
        projectId ? { project_id: projectId } : {}
      )
    );
  }

  // --- Agent members, tokens and queue (AGENT_PLAN D1, D3, D4) ---

  listAgents(workspaceSlug: string): Promise<TIntegrationAgent[]> {
    return unwrap(this.get(`/api/integrations/workspaces/${workspaceSlug}/agents/`));
  }

  createAgent(workspaceSlug: string, data: TIntegrationAgentPayload): Promise<TIntegrationAgent> {
    return unwrap(this.post(`/api/integrations/workspaces/${workspaceSlug}/agents/`, data));
  }

  updateAgent(workspaceSlug: string, agentId: string, data: TIntegrationAgentPayload): Promise<TIntegrationAgent> {
    return unwrap(this.patch(`/api/integrations/workspaces/${workspaceSlug}/agents/${agentId}/`, data));
  }

  deactivateAgent(workspaceSlug: string, agentId: string): Promise<void> {
    return unwrap(this.delete(`/api/integrations/workspaces/${workspaceSlug}/agents/${agentId}/`));
  }

  listAgentTokens(workspaceSlug: string, agentId: string): Promise<TAgentToken[]> {
    return unwrap(this.get(`/api/integrations/workspaces/${workspaceSlug}/agents/${agentId}/tokens/`));
  }

  createAgentToken(
    workspaceSlug: string,
    agentId: string,
    data: { project_ids: string[]; scopes?: TAgentTokenScope[]; expires_in_days?: number; label?: string }
  ): Promise<TAgentToken> {
    return unwrap(this.post(`/api/integrations/workspaces/${workspaceSlug}/agents/${agentId}/tokens/`, data));
  }

  revokeAgentToken(workspaceSlug: string, agentId: string, tokenId: string): Promise<void> {
    return unwrap(this.delete(`/api/integrations/workspaces/${workspaceSlug}/agents/${agentId}/tokens/${tokenId}/`));
  }

  getAgentQueue(
    workspaceSlug: string,
    params: { project_id?: string; agent_id?: string; include_closed?: boolean }
  ): Promise<TAgentQueue> {
    const query = new URLSearchParams();
    if (params.project_id) query.set("project_id", params.project_id);
    if (params.agent_id) query.set("agent_id", params.agent_id);
    if (params.include_closed) query.set("include_closed", "true");
    return unwrap(this.get(`/api/integrations/workspaces/${workspaceSlug}/agents/queue/?${query.toString()}`));
  }

  // --- Agent runs for one work item (AGENT_PLAN C3, F3) ---

  getAgentRuns(workspaceSlug: string, workItem: string): Promise<TAgentLoopState> {
    return unwrap(this.get(`/api/integrations/workspaces/${workspaceSlug}/work-items/${workItem}/agent-dispatch/`));
  }

  rerunAgent(workspaceSlug: string, workItem: string): Promise<TAgentLoopState & { dispatches: unknown[] }> {
    return unwrap(
      this.post(`/api/integrations/workspaces/${workspaceSlug}/work-items/${workItem}/agent-dispatch/`, {})
    );
  }
}

export const githubIntegrationService = new GitHubIntegrationService();
