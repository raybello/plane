/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useParams } from "next/navigation";
import useSWR from "swr";
import { CopyOutline, GitPullRequestOutline } from "@makeplane/propel/icons";
import { setToast } from "@plane/blocks/toast";
import { copyTextToClipboard } from "@plane/utils";
// components
import type { TPowerKCommandConfig } from "@/components/power-k/core/types";
// hooks
import { useIssueDetail } from "@/hooks/store/use-issue-detail";
// services
import { githubIntegrationService } from "@/services/integrations/github-integration.service";
// local
import { developmentKey } from "./development/root";
import { useGitHubWorkspaceEnabled } from "./use-github-enabled";

/**
 * GitHub actions in the command palette: work-item actions (copy branch, open PR) and navigation
 * to Reviews and project Pull requests. Titles are plain English: an i18n key that doesn't exist
 * is shown as-is.
 */
export const useGitHubPowerKCommands = (): TPowerKCommandConfig[] => {
  const { workspaceSlug, projectId, workItem } = useParams();
  const githubEnabled = useGitHubWorkspaceEnabled(workspaceSlug?.toString());
  const {
    issue: { getIssueById, getIssueIdByIdentifier },
  } = useIssueDetail();
  const issueId = workItem ? getIssueIdByIdentifier(workItem.toString()) : null;
  const issue = issueId ? getIssueById(issueId) : null;
  const { data } = useSWR(
    workspaceSlug && issue ? developmentKey(issue.id) : null,
    () => githubIntegrationService.getDevelopment(workspaceSlug!.toString(), issue!.project_id!, issue!.id),
    { revalidateOnFocus: false }
  );
  const openPullRequests = (data?.links ?? []).filter(
    (link) => link.entity.kind === "pull_request" && link.entity.state !== "closed"
  );

  const available = () => Boolean(data?.enabled && issue);

  return [
    {
      id: "github_copy_branch_name",
      group: "contextual",
      contextType: "work-item",
      type: "action",
      i18n_title: "Copy git branch name",
      icon: CopyOutline,
      keywords: ["github", "branch", "git"],
      action: () => {
        if (!data?.branch_name || !issue) return;
        copyTextToClipboard(data.branch_name)
          // oxlint-disable-next-line promise/always-return
          .then(() => {
            setToast({ type: "success", title: "Branch name copied", message: data.branch_name ?? "" });
            void githubIntegrationService.branchCopied(workspaceSlug!.toString(), issue.project_id!, issue.id);
          })
          .catch(() => setToast({ type: "error", title: "Couldn't copy the branch name" }));
      },
      isEnabled: () => Boolean(data?.branch_name),
      isVisible: available,
      closeOnSelect: true,
    },
    {
      id: "github_open_pull_request",
      group: "contextual",
      contextType: "work-item",
      type: "action",
      i18n_title: "Open linked pull request",
      icon: GitPullRequestOutline,
      keywords: ["github", "pr", "pull request"],
      action: () => {
        const target = openPullRequests[0];
        if (target?.entity.url) window.open(target.entity.url, "_blank", "noopener,noreferrer");
      },
      isEnabled: () => openPullRequests.length > 0,
      isVisible: () => available() && openPullRequests.length > 0,
      closeOnSelect: true,
    },
    {
      id: "github_go_to_reviews",
      group: "navigation",
      type: "action",
      i18n_title: "Go to GitHub reviews",
      icon: GitPullRequestOutline,
      keywords: ["github", "reviews", "pr", "pull requests"],
      action: (ctx) => {
        if (workspaceSlug) ctx.router.push(`/${workspaceSlug}/reviews`);
      },
      isEnabled: () => Boolean(workspaceSlug && githubEnabled),
      isVisible: () => Boolean(workspaceSlug && githubEnabled),
      closeOnSelect: true,
    },
    {
      id: "github_go_to_project_pull_requests",
      group: "navigation",
      type: "action",
      i18n_title: "Go to project pull requests",
      icon: GitPullRequestOutline,
      keywords: ["github", "pr", "pull requests", "project"],
      action: (ctx) => {
        if (workspaceSlug && projectId) ctx.router.push(`/${workspaceSlug}/projects/${projectId}/pull-requests`);
      },
      isEnabled: () => Boolean(workspaceSlug && projectId && githubEnabled),
      isVisible: () => Boolean(workspaceSlug && projectId && githubEnabled),
      closeOnSelect: true,
    },
  ];
};
