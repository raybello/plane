/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useState } from "react";
import useSWR from "swr";
import { Button } from "@makeplane/propel/components/button";
import { setToast } from "@plane/blocks/toast";
// components
import { IssueDetailSidebarGroup } from "@/components/issues/issue-detail/sidebar-group";
// services
import { githubIntegrationService } from "@/services/integrations/github-integration.service";
// local
import { PullRequestDiffViewer } from "../pr-diff-viewer";
import type { TDevelopmentLink } from "../types";
import { DevelopmentBranchTools } from "./branch";
import { DevelopmentEntityRow } from "./entity-row";

type Props = {
  workspaceSlug: string;
  projectId: string;
  issueId: string;
  disabled?: boolean;
};

const inputClassName =
  "w-full rounded-md border border-subtle bg-layer-2 px-2 py-1 text-body-xs-regular text-primary placeholder:text-placeholder focus:border-accent-strong focus:outline-none";

export const developmentKey = (issueId: string) => `ISSUE_DEVELOPMENT_${issueId}`;

export function IssueDevelopmentSection(props: Props) {
  const { workspaceSlug, projectId, issueId, disabled = false } = props;
  const { data, mutate } = useSWR(
    workspaceSlug && projectId && issueId ? developmentKey(issueId) : null,
    () => githubIntegrationService.getDevelopment(workspaceSlug, projectId, issueId),
    { revalidateOnFocus: true, refreshInterval: 20_000 }
  );
  const [adding, setAdding] = useState(false);
  const [url, setUrl] = useState("");
  const [linkType, setLinkType] = useState("contributes");
  const [busy, setBusy] = useState(false);
  const [diffLink, setDiffLink] = useState<TDevelopmentLink | null>(null);

  if (!data?.enabled) return null;
  const canEdit = data.can_edit && !disabled;

  const link = async () => {
    setBusy(true);
    try {
      await githubIntegrationService.linkPullRequest(workspaceSlug, projectId, issueId, {
        url: url.trim(),
        link_type: linkType,
      });
      setUrl("");
      setAdding(false);
      void mutate();
    } catch (error) {
      setToast({ type: "error", title: "Couldn't link", message: (error as { error?: string })?.error });
    } finally {
      setBusy(false);
    }
  };

  const createGitHubIssue = async (mappingId: string) => {
    setBusy(true);
    try {
      const created = await githubIntegrationService.createGitHubIssue(workspaceSlug, projectId, issueId, mappingId);
      setToast({ type: "success", title: `GitHub issue #${created.number} created` });
      void mutate();
    } catch (error) {
      setToast({
        type: "error",
        title: "Couldn't create the GitHub issue",
        message: (error as { error?: string })?.error,
      });
    } finally {
      setBusy(false);
    }
  };

  const unlink = async (target: TDevelopmentLink) => {
    try {
      await githubIntegrationService.unlink(workspaceSlug, projectId, issueId, target.id);
      void mutate();
    } catch (error) {
      setToast({ type: "error", title: "Couldn't unlink", message: (error as { error?: string })?.error });
    }
  };

  return (
    <>
      <div className="w-full border-t border-subtle" />
      <IssueDetailSidebarGroup label="Development">
        <div className="flex flex-col gap-1">
          <DevelopmentBranchTools
            workspaceSlug={workspaceSlug}
            projectId={projectId}
            issueId={issueId}
            data={data}
            canEdit={canEdit}
            onChange={() => void mutate()}
          />
          {data.links.length === 0 && !adding && (
            <p className="px-2 text-caption-md-regular text-placeholder">
              Mention this work item in a branch name or pull request to link it.
            </p>
          )}
          {data.links.map((item) => (
            <DevelopmentEntityRow
              key={item.id}
              link={item}
              canEdit={canEdit}
              onUnlink={(target) => void unlink(target)}
              onViewDiff={(target) => setDiffLink(target)}
            />
          ))}
          {canEdit &&
            (adding ? (
              <div className="flex flex-col gap-2 rounded-md border border-subtle p-2">
                <input
                  className={inputClassName}
                  placeholder="https://github.com/org/repo/pull/123"
                  value={url}
                  onChange={(event) => setUrl(event.target.value)}
                />
                <div className="flex items-center gap-2">
                  <select
                    className={inputClassName}
                    value={linkType}
                    onChange={(event) => setLinkType(event.target.value)}
                    aria-label="Link type"
                  >
                    <option value="closes">Closes this work item</option>
                    <option value="contributes">Contributes to it</option>
                    <option value="relates">Related</option>
                  </select>
                  <Button
                    variant="primary"
                    size="sm"
                    stretch="auto"
                    loading={busy}
                    disabled={!url.trim()}
                    label="Link"
                    onClick={() => void link()}
                  />
                  <Button variant="ghost" size="sm" stretch="auto" label="Cancel" onClick={() => setAdding(false)} />
                </div>
              </div>
            ) : (
              <div className="flex flex-wrap items-center gap-x-3">
                <button
                  type="button"
                  className="px-2 py-1 text-caption-md-medium text-tertiary hover:text-primary"
                  onClick={() => setAdding(true)}
                >
                  + Link pull request
                </button>
                {data.sync_targets.map((target) => (
                  <button
                    key={target.mapping_id}
                    type="button"
                    disabled={busy}
                    className="px-2 py-1 text-caption-md-medium text-tertiary hover:text-primary disabled:opacity-50"
                    onClick={() => void createGitHubIssue(target.mapping_id)}
                  >
                    + Create issue in {target.repository}
                  </button>
                ))}
              </div>
            ))}
        </div>
      </IssueDetailSidebarGroup>
      {diffLink && (
        <PullRequestDiffViewer
          workspaceSlug={workspaceSlug}
          projectId={projectId}
          issueId={issueId}
          link={diffLink}
          onClose={() => setDiffLink(null)}
        />
      )}
    </>
  );
}
