/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useEffect, useMemo } from "react";
import Link from "next/link";
import { useSearchParams } from "react-router";
import useSWR from "swr";
import { setToast } from "@plane/blocks/toast";
import { cn } from "@plane/utils";
// services
import { githubIntegrationService } from "@/services/integrations/github-integration.service";
// local
import { GitHubAgentConventions } from "./agent-conventions";
import { GitHubAgentDispatchLog, GitHubAgentTriggers } from "./agent-triggers";
import { GitHubAgents } from "./agents";
import { GitHubPullRequestAutomation } from "./automation";
import { GitHubAutomationRules } from "./automations";
import { GitHubInstallations } from "./installations";
import { GitHubIssueSync } from "./issue-sync";
import { GitHubSyncErrors, GitHubWorkspaceReset } from "./operations";
import { GitHubPersonalAccount } from "./personal-account";
import { GitHubLinkingPreferences } from "./preferences";
import { GitHubAutoLinkSuggestions } from "./suggestions";
import { GitHubUserMappings } from "./user-mappings";

const RESULT_MESSAGES: Record<string, string> = {
  installed: "GitHub connected. Pull requests that mention work items will now link to them.",
  updated: "GitHub installation updated.",
  requested: "Install requested. A GitHub organization owner has to approve it.",
  "account-connected": "Your GitHub account is connected.",
};

type TIntegrationTab =
  | "overview"
  | "preferences"
  | "automations"
  | "agent-conventions"
  | "agents"
  | "agent-triggers"
  | "issue-sync"
  | "people"
  | "operations";

export function GitHubIntegrationRoot({ workspaceSlug }: { workspaceSlug: string }) {
  const [searchParams, setSearchParams] = useSearchParams();
  const { data, error, mutate } = useSWR(`GITHUB_INTEGRATION_${workspaceSlug}`, () =>
    githubIntegrationService.getWorkspace(workspaceSlug)
  );

  // Results of the round trip through GitHub come back as query params.
  useEffect(() => {
    const result = searchParams.get("github");
    const failure = searchParams.get("github_error");
    if (!result && !failure) return;
    if (result) setToast({ type: "success", title: "GitHub", message: RESULT_MESSAGES[result] ?? result });
    if (failure) setToast({ type: "error", title: "GitHub", message: failure });
    const next = new URLSearchParams(searchParams);
    next.delete("github");
    next.delete("github_error");
    setSearchParams(next, { replace: true });
  }, [searchParams, setSearchParams]);

  const tabs = useMemo(() => {
    const hasInstallations = (data?.installations.length ?? 0) > 0;
    const isAdmin = Boolean(data?.is_admin);
    const items: { id: TIntegrationTab; label: string }[] = [{ id: "overview", label: "Overview" }];
    if (hasInstallations) {
      items.push({ id: "preferences", label: "Preferences" });
      items.push({ id: "automations", label: "Automations" });
      items.push({ id: "agent-conventions", label: "Agent conventions" });
      if (isAdmin) {
        items.push({ id: "agents", label: "Agents" });
        items.push({ id: "agent-triggers", label: "Agent triggers" });
        items.push({ id: "issue-sync", label: "Issue sync" });
        items.push({ id: "people", label: "People" });
        items.push({ id: "operations", label: "Operations" });
      }
    }
    return items;
  }, [data?.installations.length, data?.is_admin]);

  if (error)
    return <div className="text-body-sm-regular text-danger-primary">Couldn't load the GitHub integration.</div>;
  if (!data) return <div className="h-40 animate-pulse rounded-lg bg-layer-1" />;

  if (!data.app.configured || !data.app.enabled) {
    return (
      <div className="rounded-lg border border-subtle bg-layer-1 p-6">
        <div className="text-h6-medium text-primary">GitHub isn't set up on this instance</div>
        <p className="mt-1 text-body-sm-regular text-tertiary">
          An instance admin needs to create the GitHub App in God Mode (Integrations → GitHub) and turn it on.
        </p>
      </div>
    );
  }

  const refresh = () => void mutate();
  const editionLabel = data.app.edition_label || "GitHub.com";
  const requestedTab = searchParams.get("tab") as TIntegrationTab | null;
  const activeTab: TIntegrationTab =
    requestedTab && tabs.some((tab) => tab.id === requestedTab) ? requestedTab : "overview";

  const selectTab = (tabId: TIntegrationTab) => {
    const next = new URLSearchParams(searchParams);
    if (tabId === "overview") next.delete("tab");
    else next.set("tab", tabId);
    setSearchParams(next, { replace: true });
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-subtle bg-layer-1 px-4 py-3">
        <div className="flex flex-wrap items-center gap-2">
          <span className="rounded-full border border-subtle bg-layer-2 px-2.5 py-0.5 text-body-xs-medium text-secondary">
            {editionLabel}
          </span>
          <span className="text-body-sm-medium text-primary">{data.app.host}</span>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          {data.installations.length > 0 && (
            <Link
              href={`/${workspaceSlug}/reviews`}
              className="rounded-md border border-subtle bg-surface-1 px-3 py-1 text-body-xs-medium text-primary hover:bg-layer-2"
            >
              Open Reviews
            </Link>
          )}
          {data.app.html_url && (
            <a
              href={data.app.html_url}
              target="_blank"
              rel="noreferrer"
              className="text-body-xs-medium text-accent-primary hover:underline"
            >
              {data.app.slug || "Open GitHub App"}
            </a>
          )}
        </div>
      </div>

      {tabs.length > 1 && (
        <nav
          aria-label="GitHub integration sections"
          className="flex flex-wrap items-center gap-1 border-b border-subtle"
        >
          {tabs.map((tab) => {
            const active = tab.id === activeTab;
            return (
              <button
                key={tab.id}
                type="button"
                onClick={() => selectTab(tab.id)}
                className={cn(
                  "-mb-px border-b-2 px-3 py-2 text-body-sm-medium transition-colors",
                  active ? "border-accent-strong text-primary" : "border-transparent text-tertiary hover:text-primary"
                )}
              >
                {tab.label}
              </button>
            );
          })}
        </nav>
      )}

      <div className="space-y-10 pt-2">
        {activeTab === "overview" && (
          <>
            <GitHubInstallations
              workspaceSlug={workspaceSlug}
              installations={data.installations}
              availableInstallations={data.available_installations ?? []}
              isAdmin={data.is_admin}
              onChange={refresh}
            />
            <GitHubPersonalAccount
              account={data.account}
              nextPath={`/${workspaceSlug}/settings/integrations/`}
              onChange={refresh}
            />
            {data.installations.length > 0 && <GitHubAutoLinkSuggestions workspaceSlug={workspaceSlug} />}
          </>
        )}

        {activeTab === "preferences" && data.installations.length > 0 && (
          <GitHubLinkingPreferences workspaceSlug={workspaceSlug} isAdmin={data.is_admin} />
        )}

        {activeTab === "automations" && data.installations.length > 0 && (
          <>
            <GitHubPullRequestAutomation workspaceSlug={workspaceSlug} />
            <GitHubAutomationRules workspaceSlug={workspaceSlug} />
          </>
        )}

        {activeTab === "agent-conventions" && data.installations.length > 0 && (
          <GitHubAgentConventions workspaceSlug={workspaceSlug} />
        )}

        {activeTab === "agents" && data.is_admin && data.installations.length > 0 && (
          <GitHubAgents workspaceSlug={workspaceSlug} />
        )}

        {activeTab === "agent-triggers" && data.is_admin && data.installations.length > 0 && (
          <GitHubAgentTriggers workspaceSlug={workspaceSlug} />
        )}

        {activeTab === "issue-sync" && data.is_admin && data.installations.length > 0 && (
          <GitHubIssueSync workspaceSlug={workspaceSlug} />
        )}

        {activeTab === "people" && data.is_admin && data.installations.length > 0 && (
          <GitHubUserMappings workspaceSlug={workspaceSlug} />
        )}

        {activeTab === "operations" && data.is_admin && data.installations.length > 0 && (
          <>
            <GitHubSyncErrors workspaceSlug={workspaceSlug} />
            <GitHubAgentDispatchLog
              workspaceSlug={workspaceSlug}
              failedOnly
              title="Failed agent dispatches"
              description="Agent trigger deliveries that failed or ran out of retries. Replay them once the target is fixed."
            />
            <GitHubWorkspaceReset workspaceSlug={workspaceSlug} onReset={refresh} />
          </>
        )}
      </div>
    </div>
  );
}
