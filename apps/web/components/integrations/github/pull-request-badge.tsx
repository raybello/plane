/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import useSWR from "swr";
// services
import { githubIntegrationService } from "@/services/integrations/github-integration.service";
// local
import type { TPullRequestBadge } from "./types";

export const pullRequestBadgesKey = (projectId: string) => `GITHUB_PR_BADGES_${projectId}`;

/**
 * The PR summary for one work item. All items of a project share one request (SWR dedupes by key),
 * refreshed every minute and when the window regains focus.
 */
export function usePullRequestBadge(
  workspaceSlug: string | undefined,
  projectId: string | undefined | null,
  issueId: string
): TPullRequestBadge | undefined {
  const { data } = useSWR(
    workspaceSlug && projectId ? pullRequestBadgesKey(projectId) : null,
    () => githubIntegrationService.getPullRequestBadges(workspaceSlug as string, projectId as string),
    { refreshInterval: 60_000, dedupingInterval: 15_000, revalidateOnFocus: true, shouldRetryOnError: false }
  );
  return data?.enabled ? data.items[issueId] : undefined;
}

const STATE_LABEL: Record<TPullRequestBadge["state"], string> = {
  open: "open",
  draft: "draft",
  merged: "merged",
  closed: "closed",
};

export function pullRequestBadgeLabel(badge: TPullRequestBadge): string {
  const noun = badge.count === 1 ? "pull request" : "pull requests";
  const checks =
    badge.checks === "failure" ? " · checks failing" : badge.checks === "pending" ? " · checks running" : "";
  return `${badge.count} ${noun} · ${STATE_LABEL[badge.state]}${checks}`;
}
