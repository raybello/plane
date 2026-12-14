/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

export type TGitHubAccount = {
  id: string;
  login: string;
  avatar_url: string;
  host: string;
  external_user_id: number;
  connected_at: string;
};

export type TGitHubRepository = {
  id: string;
  external_repo_id: number;
  full_name: string;
  default_branch: string;
  is_private: boolean;
  is_archived: boolean;
  html_url: string;
};

export type TInstallationResync = {
  started_at?: string;
  finished_at?: string | null;
  status?: "queued" | "done" | "failed";
  repositories?: number;
  pull_requests?: { repositories: number; pull_requests: number; closed: number; errors: number } | null;
  error?: string;
};

export type TGitHubEdition = "github_com" | "ghe_cloud" | "ghes";

export type TGitHubInstallation = {
  id: string;
  provider?: "github" | "github_enterprise";
  host: string;
  edition?: TGitHubEdition;
  edition_label?: string;
  web_base_url?: string;
  api_base_url?: string;
  external_installation_id: number;
  account_login: string;
  account_type: string;
  account_avatar_url: string;
  repository_selection: "all" | "selected";
  suspended: boolean;
  is_shared?: boolean;
  installed_by: string | null;
  created_at: string;
  settings_url: string;
  last_resync?: TInstallationResync | null;
  repositories: TGitHubRepository[];
};

export type TAvailableGitHubInstallation = {
  external_installation_id: number;
  account_login: string;
  account_type: string;
  account_avatar_url: string;
  host: string;
  edition?: TGitHubEdition;
  edition_label?: string;
  suspended: boolean;
  repository_count: number;
  workspaces: string[];
};

export type TWorkspaceGitHub = {
  app: {
    configured: boolean;
    enabled: boolean;
    slug: string;
    host: string;
    provider?: "github" | "github_enterprise";
    edition?: TGitHubEdition;
    edition_label?: string;
    web_base_url?: string;
    api_base_url?: string;
    html_url: string;
  };
  installations: TGitHubInstallation[];
  available_installations?: TAvailableGitHubInstallation[];
  account: TGitHubAccount | null;
  is_admin: boolean;
};

export type TGitHubUserMapping = {
  id: string;
  login: string;
  external_user_id: number;
  user: { id: string; display_name: string; email: string };
};

export type TGitHubSettings = {
  magic_word_mode: "linear" | "plane";
  linkback_enabled: boolean;
  auto_assign_author: boolean;
  branch_name_format: string;
  start_on_branch_copy: boolean;
  assign_on_branch_copy: boolean;
  autolinks_enabled: boolean;
  close_prs_on_cancel: boolean;
  externally_merged_label: string;
  pr_notifications: boolean;
  pr_webhook_events: boolean;
  create_from_new_enabled: boolean;
  ai_issue_from_pr_enabled: boolean;
  auto_link_on_merge_enabled: boolean;
  auto_create_on_merge_enabled: boolean;
  auto_create_on_merge_project_id: string;
  agents_md_sync_repositories: string[];
};

export type TAutoLinkSuggestion = {
  issue_id: string;
  identifier: string;
  name: string;
  project_id: string;
  score: number;
  reason: string;
  status: "pending" | "accepted" | "dismissed";
};

export type TPullRequestSuggestionGroup = {
  entity_id: string;
  number: number | null;
  title: string;
  url: string;
  repository: string | null;
  author_login: string;
  merged_at: string | null;
  suggestions: TAutoLinkSuggestion[];
};

export type TLinkType = "closes" | "contributes" | "relates" | "synced";

export type TCheckState = "success" | "failure" | "pending" | "neutral";

export type TReviewState = "APPROVED" | "CHANGES_REQUESTED" | "COMMENTED" | "PENDING" | "DISMISSED";

export type TAgentAttribution = { id: string; slug: string; name: string; via?: string };

export type TDevelopmentEntity = {
  id: string;
  /** The agent that authored this PR, branch or commit (AGENT_PLAN D2). */
  agent?: TAgentAttribution | null;
  kind: "pull_request" | "branch" | "commit" | "issue" | "deployment";
  number: number | null;
  title: string;
  url: string;
  state: string;
  author_login: string;
  external_id: string;
  repository: string | null;
  updated_at: string;
  data: {
    head_ref?: string;
    base_ref?: string;
    draft?: boolean;
    merged_at?: string | null;
    closed_at?: string | null;
    additions?: number;
    deletions?: number;
    changed_files?: number;
    author?: { login: string; id: number; avatar_url: string };
    reviews?: Record<string, { state: TReviewState; avatar_url?: string }>;
    requested_reviewers?: string[];
    requested_teams?: string[];
    checks?: {
      state: TCheckState;
      total: number;
      failed: number;
      pending: number;
      items: { name: string; state: TCheckState; url: string }[];
    };
    previews?: { name: string; url: string; provider?: string }[];
    message?: string;
    branch?: string;
  };
};

export type TDevelopmentLink = {
  id: string;
  sync: { last_synced_at: string | null; last_error: string } | null;
  link_type: TLinkType;
  source: string;
  created_at: string;
  entity: TDevelopmentEntity;
};

export type TDevelopmentResponse = {
  enabled: boolean;
  can_edit: boolean;
  links: TDevelopmentLink[];
  sync_targets: { mapping_id: string; repository: string }[];
  branch_name: string | null;
  repositories: { id: string; full_name: string; default_branch: string }[];
};

export type TAutomationRule = {
  id?: string;
  event: string;
  repository_id: string | null;
  base_branch_pattern: string;
  is_regex: boolean;
  target_state_id: string | null;
  is_active?: boolean;
};

export type TProjectAutomation = {
  enabled: boolean;
  prevent_backwards: boolean;
  rules: TAutomationRule[];
  using_defaults: boolean;
  defaults: Record<string, string | null>;
  events: { value: string; label: string }[];
  states: { id: string; name: string; group: string; color: string }[];
  repositories: { id: string; full_name: string }[];
};

export type TAutomationSummary = {
  id: string;
  name: string;
  identifier: string;
  rule_count: number;
  enabled: boolean;
  prevent_backwards: boolean;
};

export type TPullRequestBadge = {
  count: number;
  state: "open" | "draft" | "merged" | "closed";
  checks: TCheckState | null;
};

export type TPullRequestBadges = { enabled: boolean; items: Record<string, TPullRequestBadge> };

export type TSyncDirection = "none" | "inbound" | "outbound" | "bidirectional";

export type TIssueSyncMapping = {
  id: string;
  repository: { id: string; full_name: string };
  project: { id: string; name: string; identifier: string };
  direction: TSyncDirection;
  trigger: "all" | "label";
  state_map: Partial<Record<"open" | "completed" | "not_planned" | "duplicate", string>>;
  field_map: {
    labels: boolean;
    assignees: boolean;
    priority: boolean;
    parent: boolean;
    comments: boolean;
    milestone: "none" | "module" | "cycle";
  };
};

export type TIssueSyncOptions = {
  mappings: TIssueSyncMapping[];
  repositories: { id: string; full_name: string }[];
  projects: { id: string; name: string; identifier: string; states: { id: string; name: string; group: string }[] }[];
};

export type TImportJobStatus = "queued" | "running" | "completed" | "failed" | "cancelled";

export type TImportJobFilters = {
  state?: "open" | "closed" | "all";
  labels?: string[];
  since?: string;
};

export type TImportJob = {
  id: string;
  mapping_id: string;
  filters: TImportJobFilters;
  status: TImportJobStatus;
  page: number;
  imported: number;
  skipped: number;
  failed: number;
  last_error: string;
  waiting_until: string | null;
  started_by: { id: string; display_name: string } | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
};

export type TSyncError = {
  id: string;
  kind: "issue" | "comment";
  error: string;
  updated_at: string;
  last_synced_at: string | null;
  issue: { id: string; project_id: string; key: string; name: string } | null;
  entity: { kind: string; repository: string; number: number | null; url: string };
};

export type TWorkspaceResetResult = {
  links: number;
  sync_records: number;
  entities: number;
};

export type TLinkedWorkItemSummary = {
  id: string;
  project_id: string;
  identifier: string;
  name: string;
  link_type: TLinkType;
  state_name: string;
  state_group: string;
  state_color: string;
};

export type TPullRequestListItem = {
  id: string;
  number: number | null;
  title: string;
  url: string;
  state: "open" | "draft" | "merged" | "closed" | string;
  repository: string | null;
  author_login: string;
  author_avatar_url: string;
  head_ref: string;
  base_ref: string;
  created_at: string | null;
  merged_at: string | null;
  updated_at: string | null;
  additions?: number | null;
  deletions?: number | null;
  requested_reviewers: string[];
  requested_teams: string[];
  reviews: Record<string, { state: TReviewState; avatar_url?: string }>;
  review_summary: {
    approved: number;
    changes_requested: number;
    commented: number;
    pending: number;
  };
  checks: {
    state: TCheckState;
    total: number;
    failed: number;
    pending: number;
  } | null;
  work_items: TLinkedWorkItemSummary[];
};

export type TWorkspaceReviewsResponse = {
  enabled: boolean;
  logins?: string[];
  awaiting_review?: TPullRequestListItem[];
  my_open?: TPullRequestListItem[];
  recently_merged?: TPullRequestListItem[];
};

export type TProjectPullRequestsParams = {
  state?: string[];
  author?: string;
  repository?: string;
  failing?: boolean;
  linked?: "linked" | "unlinked";
  q?: string;
  limit?: number;
  offset?: number;
};

export type TProjectPullRequestsResponse = {
  enabled: boolean;
  total?: number;
  limit?: number;
  offset?: number;
  repositories?: { id: string; full_name: string }[];
  authors?: string[];
  results?: TPullRequestListItem[];
};

export type TAutomationRuleCondition = {
  repository_id?: string;
  repository_full_name?: string;
  base_branch?: string;
  base_branch_is_regex?: boolean;
  label_name?: string;
  labels?: string[];
  author_login?: string;
};

export type TAutomationRuleAction = {
  type: "set_state" | "add_label" | "assign" | "comment" | "add_to_cycle" | "add_to_module";
  state_id?: string;
  label_id?: string;
  label_name?: string;
  assignee_id?: string;
  body?: string;
  cycle_id?: string;
  module_id?: string;
};

export type TProjectAutomationRule = {
  id: string;
  project_id: string;
  name: string;
  enabled: boolean;
  priority: number;
  trigger_type: string;
  conditions: TAutomationRuleCondition;
  actions: TAutomationRuleAction[];
  created_by: { id: string; display_name: string } | null;
  created_at: string;
  updated_at: string;
};

export type TProjectAutomationOptions = {
  repositories: { id: string; full_name: string }[];
  states: { id: string; name: string; group: string; color: string }[];
  labels: { id: string; name: string; color: string }[];
  members: { id: string; display_name: string; email: string }[];
  cycles: { id: string; name: string }[];
  modules: { id: string; name: string }[];
};

export type TProjectAutomationRulesResponse = {
  rules: TProjectAutomationRule[];
  triggers: { value: string; label: string }[];
  action_types: { value: string; label: string }[];
  options: TProjectAutomationOptions;
};

export type TAutomationExecutionStatus = "succeeded" | "failed" | "skipped";

export type TAutomationExecution = {
  id: string;
  rule_id: string;
  rule_name: string;
  trigger_event: string;
  status: TAutomationExecutionStatus;
  actions_applied: Record<string, unknown>[];
  error: string;
  executed_at: string;
  issue: { id: string; key: string; name: string } | null;
  entity: { id: string; number: number | null; title: string; url: string; repository: string | null } | null;
};

export type TAutomationExecutionsResponse = {
  executions: TAutomationExecution[];
  total: number;
  limit: number;
  offset: number;
};

export type TPullRequestDiffFile = {
  filename: string;
  previous_filename: string | null;
  status: "added" | "modified" | "removed" | "renamed" | "copied" | "changed" | "unchanged" | string;
  additions: number;
  deletions: number;
  changes: number;
  patch: string | null;
  is_binary: boolean;
  truncated: boolean;
  blob_url: string;
};

export type TPullRequestDiffResponse = {
  pull_request: {
    id: string;
    number: number;
    title: string;
    repo: string;
    state: string;
    head_ref: string;
    base_ref: string;
    html_url: string;
    additions: number;
    deletions: number;
    changed_files: number;
  };
  page: number;
  per_page: number;
  has_more: boolean;
  files: TPullRequestDiffFile[];
};

// Agent conventions (E1/E2)
export type TAgentConventionsSyncStatus = {
  state: "opened" | "updated" | "unchanged" | "up_to_date" | "error";
  hash?: string;
  files?: string[];
  pull_request?: { number: number; url: string } | null;
  error?: string;
  synced_at?: string;
};

export type TAgentConventionsRepository = {
  id: string;
  full_name: string;
  default_branch: string;
  projects: string[];
  enabled: boolean;
  contents_permission: string;
  status: TAgentConventionsSyncStatus | null;
};

export type TAgentConventions = {
  markdown: string;
  hash: string;
  base_url: string | null;
  mcp_url: string;
  magic_word_mode: "linear" | "plane";
  branch_name_format: string;
  create_from_new_enabled: boolean;
  projects: { identifier: string; name: string; repositories: string[] }[];
  markers: { start: string; end: string };
  is_admin: boolean;
  branch: string;
  repositories: TAgentConventionsRepository[];
};

// --- Agent triggers (AGENT_PLAN C1, C3) ---

export type TAgentEventName =
  | "checks.failed"
  | "review.changes_requested"
  | "review.comment"
  | "pr.merge_conflict"
  | "work_item.assigned_to_agent"
  | "work_item.commented";

export type TAgentTargetType = "webhook" | "repository_dispatch" | "workflow_dispatch";

export type TAgentDispatchStatus = "queued" | "sending" | "delivered" | "failed" | "dead" | "skipped";

export type TAgentTriggerSettings = {
  project_id: string;
  enabled: boolean;
  max_dispatches: number;
  cooldown_seconds: number;
  needs_human_label: string;
  updated_at: string | null;
};

export type TAgentSubscriptionFilters = {
  repositories: string[];
  base_branches: string[];
  agent_only: boolean;
  agent_ids: string[];
  labels: string[];
};

export type TAgentSubscriptionTarget = {
  url?: string;
  repository?: string;
  event_type?: string;
  workflow?: string;
  ref?: string;
};

export type TAgentSubscription = {
  id: string;
  project_id: string;
  name: string;
  events: TAgentEventName[];
  filters: TAgentSubscriptionFilters;
  target_type: TAgentTargetType;
  target: TAgentSubscriptionTarget;
  has_secret: boolean;
  enabled: boolean;
  created_at: string;
  updated_at: string;
  /** Only present right after creating the subscription or rotating its secret. */
  secret?: string;
};

export type TAgentSubscriptionPayload = {
  name?: string;
  events?: TAgentEventName[];
  filters?: Partial<TAgentSubscriptionFilters>;
  target_type?: TAgentTargetType;
  target?: TAgentSubscriptionTarget;
  secret?: string;
  rotate_secret?: boolean;
  enabled?: boolean;
};

export type TAgentTriggersOverview = {
  projects: {
    id: string;
    name: string;
    identifier: string;
    settings: TAgentTriggerSettings;
    subscription_count: number;
    dead_dispatch_count: number;
  }[];
  agents: { id: string; name: string; slug: string }[];
  repositories: string[];
  events: TAgentEventName[];
  target_types: TAgentTargetType[];
};

export type TAgentDispatch = {
  id: string;
  project_id: string;
  subscription: { id: string; name: string; target_type: TAgentTargetType };
  event: TAgentEventName;
  status: TAgentDispatchStatus;
  reason: string;
  manual: boolean;
  attempt_number: number;
  attempts: number;
  response_status: number | null;
  last_error: string;
  work_item: { id: string; identifier: string; name: string } | null;
  pull_request: { repository: string | null; number: number | null; url: string } | null;
  agent: { id: string; name: string } | null;
  created_at: string;
  updated_at: string;
  delivered_at: string | null;
  can_replay: boolean;
};

export type TAgentDispatchList = {
  results: TAgentDispatch[];
  count: number;
  page: number;
  per_page: number;
  total_pages: number;
};

// --- Agent members, tokens and queue (AGENT_PLAN D1, D3, D4) ---

export type TIntegrationAgent = {
  id: string;
  name: string;
  slug: string;
  github_logins: string[];
  is_active: boolean;
  owner_id: string | null;
  bot_user: { id: string; display_name: string; avatar_url: string };
  project_ids: string[];
  active_token_count: number;
  created_at: string;
  updated_at: string;
};

export type TIntegrationAgentPayload = {
  name?: string;
  slug?: string;
  github_logins?: string[];
  project_ids?: string[];
  is_active?: boolean;
};

export type TAgentTokenScope = "development" | "work_items_read" | "comments";

export type TAgentToken = {
  id: string;
  agent_id: string;
  label: string;
  token_hint: string;
  project_ids: string[];
  scopes: TAgentTokenScope[];
  created_at: string;
  expired_at: string | null;
  last_used: string | null;
  is_active: boolean;
  status: "active" | "expired" | "revoked";
  /** Only present in the response that created the token. */
  token?: string;
};

export type TAgentQueuePullRequest = {
  link_id: string;
  link_type: TLinkType;
  repository: string | null;
  number: number | null;
  title: string;
  url: string;
  state: string;
  draft: boolean;
  merged_at: string | null;
  author_login: string;
  agent: TAgentAttribution | null;
  checks: { state: TCheckState; total: number; failed: number; pending: number } | null;
  reviews: Record<string, { state: TReviewState }>;
  updated_at: string;
};

export type TAgentQueueItem = {
  assignment_id: string;
  agent: { id: string; name: string; slug: string; bot_user_id: string } | null;
  reason: string;
  assigned_at: string;
  work_item: {
    id: string;
    identifier: string;
    name: string;
    project_id: string;
    priority: string;
    state: { id: string; name: string; group: string } | null;
  };
  pull_requests: TAgentQueuePullRequest[];
};

export type TAgentQueue = {
  agents: { id: string; name: string; slug: string; bot_user_id: string }[];
  items: TAgentQueueItem[];
};

// --- Per-work-item agent runs (AGENT_PLAN C3, F3) ---

export type TAgentLoopState = {
  settings: TAgentTriggerSettings;
  needs_human: boolean;
  counters: {
    scope: string;
    pull_request: { repository: string | null; number: number | null } | null;
    attempts: number;
    max: number;
    last_event: string;
    last_dispatched_at: string | null;
    capped_at: string | null;
  }[];
  recent_dispatches: TAgentDispatch[];
};
