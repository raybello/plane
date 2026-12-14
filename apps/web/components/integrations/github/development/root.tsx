/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useState } from "react";
import type { ReactNode } from "react";
import useSWR from "swr";
import { AddOutline, GitBranchOutline, LinkOutline } from "@makeplane/propel/icons";
import { Button } from "@makeplane/propel/components/button";
import { setToast } from "@plane/blocks/toast";
import { cn } from "@plane/utils";
// components
import { IssueDetailSidebarGroup } from "@/components/issues/issue-detail/sidebar-group";
// services
import { githubIntegrationService } from "@/services/integrations/github-integration.service";
// local
import { PullRequestDiffViewer } from "../pr-diff-viewer";
import type { TDevelopmentLink } from "../types";
import { DevelopmentBranchChip, DevelopmentCreateBranchForm } from "./branch";
import { DevelopmentAgentRuns } from "./agent-runs";
import { DevelopmentEntityRow } from "./entity-row";
import { DevelopmentFormPanel, developmentFieldClassName } from "./form-panel";

type Props = {
  workspaceSlug: string;
  projectId: string;
  issueId: string;
  disabled?: boolean;
};

const LINK_TYPES = [
  { value: "closes", label: "Closes", hint: "Merging the pull request completes this work item" },
  { value: "contributes", label: "Contributes", hint: "Part of the work for this item" },
  { value: "relates", label: "Related", hint: "Related, without affecting the item's state" },
];

function ActionButton({
  icon,
  children,
  onClick,
  disabled,
  title,
}: {
  icon: ReactNode;
  children: ReactNode;
  onClick: () => void;
  disabled?: boolean;
  title?: string;
}) {
  return (
    <button
      type="button"
      title={title}
      disabled={disabled}
      onClick={onClick}
      className="inline-flex max-w-full min-w-0 items-center gap-1.5 rounded-md border border-dashed border-subtle px-2 py-1 text-caption-md-medium text-tertiary transition-colors hover:border-strong hover:bg-layer-1 hover:text-primary disabled:opacity-50 pointer-coarse:py-1.5"
    >
      <span className="shrink-0">{icon}</span>
      {children}
    </button>
  );
}

export const developmentKey = (issueId: string) => `ISSUE_DEVELOPMENT_${issueId}`;

export function IssueDevelopmentSection(props: Props) {
  const { workspaceSlug, projectId, issueId, disabled = false } = props;
  const { data, mutate } = useSWR(
    workspaceSlug && projectId && issueId ? developmentKey(issueId) : null,
    () => githubIntegrationService.getDevelopment(workspaceSlug, projectId, issueId),
    { revalidateOnFocus: true, refreshInterval: 20_000 }
  );
  const [panel, setPanel] = useState<"branch" | "link" | null>(null);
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
      setPanel(null);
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

  const canCreateBranch = canEdit && Boolean(data.branch_name) && data.repositories.length > 0;
  const prCount = data.links.filter((item) => item.entity.kind === "pull_request").length;

  return (
    <>
      <div className="w-full border-t border-subtle" />
      <IssueDetailSidebarGroup label={prCount > 0 ? `Development · ${prCount}` : "Development"}>
        <div className="flex min-w-0 flex-col gap-2">
          <DevelopmentBranchChip
            workspaceSlug={workspaceSlug}
            projectId={projectId}
            issueId={issueId}
            data={data}
            canEdit={canEdit}
            onChange={() => void mutate()}
          />

          {data.links.length === 0 && !panel && (
            <p className="text-caption-md-regular text-placeholder">
              Use the branch name above or mention this work item in a pull request to link it automatically.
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

          <DevelopmentAgentRuns workspaceSlug={workspaceSlug} issueId={issueId} canEdit={canEdit} />

          {panel === "branch" && (
            <DevelopmentCreateBranchForm
              workspaceSlug={workspaceSlug}
              projectId={projectId}
              issueId={issueId}
              data={data}
              canEdit={canEdit}
              onChange={() => void mutate()}
              onClose={() => setPanel(null)}
            />
          )}

          {panel === "link" && (
            <DevelopmentFormPanel title="Link a pull request" onClose={() => setPanel(null)}>
              <input
                className={developmentFieldClassName}
                type="url"
                inputMode="url"
                aria-label="Pull request URL"
                placeholder="https://github.com/org/repo/pull/123"
                value={url}
                onChange={(event) => setUrl(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === "Enter" && url.trim()) void link();
                }}
              />
              <div
                className="grid grid-cols-3 gap-1 rounded-md bg-layer-2 p-0.5"
                role="radiogroup"
                aria-label="Link type"
              >
                {LINK_TYPES.map((option) => (
                  <button
                    key={option.value}
                    type="button"
                    role="radio"
                    aria-checked={linkType === option.value}
                    title={option.hint}
                    onClick={() => setLinkType(option.value)}
                    className={cn(
                      "rounded-sm px-1 py-1 text-caption-sm-medium transition-colors pointer-coarse:py-1.5",
                      linkType === option.value
                        ? "bg-surface-1 text-primary shadow-raised-100"
                        : "text-tertiary hover:text-secondary"
                    )}
                  >
                    {option.label}
                  </button>
                ))}
              </div>
              <div className="flex items-center justify-end gap-2">
                <Button variant="ghost" size="sm" stretch="auto" label="Cancel" onClick={() => setPanel(null)} />
                <Button
                  variant="primary"
                  size="sm"
                  stretch="auto"
                  loading={busy}
                  disabled={!url.trim()}
                  label="Link"
                  onClick={() => void link()}
                />
              </div>
            </DevelopmentFormPanel>
          )}

          {canEdit && !panel && (
            <div className="flex flex-wrap items-center gap-1.5">
              {canCreateBranch && (
                <ActionButton icon={<GitBranchOutline className="size-3.5" />} onClick={() => setPanel("branch")}>
                  Create branch
                </ActionButton>
              )}
              <ActionButton icon={<LinkOutline className="size-3.5" />} onClick={() => setPanel("link")}>
                Link PR
              </ActionButton>
              {data.sync_targets.map((target) => (
                <ActionButton
                  key={target.mapping_id}
                  icon={<AddOutline className="size-3.5" />}
                  disabled={busy}
                  title={`Create a GitHub issue in ${target.repository}`}
                  onClick={() => void createGitHubIssue(target.mapping_id)}
                >
                  <span className="truncate">Issue in {target.repository.split("/").pop()}</span>
                </ActionButton>
              ))}
            </div>
          )}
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
