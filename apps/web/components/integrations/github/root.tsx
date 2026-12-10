/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useEffect } from "react";
import Link from "next/link";
import { useSearchParams } from "react-router";
import useSWR from "swr";
import { setToast } from "@plane/blocks/toast";
// services
import { githubIntegrationService } from "@/services/integrations/github-integration.service";
// local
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
    setSearchParams({}, { replace: true });
  }, [searchParams, setSearchParams]);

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

  return (
    <div className="space-y-10">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-subtle bg-layer-1 px-4 py-3">
        <div className="flex flex-wrap items-center gap-2">
          <span className="rounded-full border border-subtle bg-layer-2 px-2.5 py-0.5 text-body-xs-medium text-secondary">
            {editionLabel}
          </span>
          <span className="text-body-sm-medium text-primary">{data.app.host}</span>
        </div>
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
      {data.installations.length > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-subtle bg-layer-1 px-4 py-3">
          <div>
            <div className="text-body-sm-medium text-primary">Pull request reviews</div>
            <div className="text-body-xs-regular text-tertiary">
              See pull requests waiting for your review, your open PRs and recently merged work.
            </div>
          </div>
          <Link
            href={`/${workspaceSlug}/reviews`}
            className="rounded-md border border-subtle bg-surface-1 px-3 py-1.5 text-body-xs-medium text-primary hover:bg-layer-2"
          >
            Open Reviews
          </Link>
        </div>
      )}
      <GitHubInstallations
        workspaceSlug={workspaceSlug}
        installations={data.installations}
        isAdmin={data.is_admin}
        onChange={refresh}
      />
      <GitHubPersonalAccount
        account={data.account}
        nextPath={`/${workspaceSlug}/settings/integrations/`}
        onChange={refresh}
      />
      {data.installations.length > 0 && (
        <GitHubLinkingPreferences workspaceSlug={workspaceSlug} isAdmin={data.is_admin} />
      )}
      {data.installations.length > 0 && <GitHubAutoLinkSuggestions workspaceSlug={workspaceSlug} />}
      {data.installations.length > 0 && <GitHubPullRequestAutomation workspaceSlug={workspaceSlug} />}
      {data.installations.length > 0 && <GitHubAutomationRules workspaceSlug={workspaceSlug} />}
      {data.is_admin && data.installations.length > 0 && <GitHubIssueSync workspaceSlug={workspaceSlug} />}
      {data.is_admin && data.installations.length > 0 && <GitHubUserMappings workspaceSlug={workspaceSlug} />}
      {data.is_admin && data.installations.length > 0 && <GitHubSyncErrors workspaceSlug={workspaceSlug} />}
      {data.is_admin && data.installations.length > 0 && (
        <GitHubWorkspaceReset workspaceSlug={workspaceSlug} onReset={refresh} />
      )}
    </div>
  );
}
