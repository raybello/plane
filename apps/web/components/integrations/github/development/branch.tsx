/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useCallback, useEffect, useState } from "react";
import { CopyOutline, GitBranchOutline } from "@makeplane/propel/icons";
import { Button } from "@makeplane/propel/components/button";
import { Tooltip } from "@makeplane/propel/components/tooltip";
import { setToast } from "@plane/blocks/toast";
import { copyTextToClipboard } from "@plane/utils";
// services
import { githubIntegrationService } from "@/services/integrations/github-integration.service";
// local
import type { TDevelopmentResponse } from "../types";

const fieldClassName =
  "w-full rounded-md border border-subtle bg-layer-2 px-2 py-1 text-body-xs-regular text-primary focus:border-accent-strong focus:outline-none";

type Props = {
  workspaceSlug: string;
  projectId: string;
  issueId: string;
  data: TDevelopmentResponse;
  canEdit: boolean;
  onChange: () => void;
};

/** Copy the branch name (button or Cmd/Ctrl+Shift+.) and create the branch or a draft PR on GitHub. */
export function DevelopmentBranchTools(props: Props) {
  const { workspaceSlug, projectId, issueId, data, canEdit, onChange } = props;
  const [creating, setCreating] = useState(false);
  const [repositoryId, setRepositoryId] = useState(data.repositories[0]?.id ?? "");
  const [base, setBase] = useState("");
  const [draftPr, setDraftPr] = useState(true);
  const [busy, setBusy] = useState(false);
  const branchName = data.branch_name;

  const copy = useCallback(async () => {
    if (!branchName) return;
    try {
      await copyTextToClipboard(branchName);
      setToast({ type: "success", title: "Branch name copied", message: branchName });
    } catch {
      setToast({ type: "error", title: "Couldn't copy the branch name" });
      return;
    }
    if (canEdit) {
      const result = await githubIntegrationService
        .branchCopied(workspaceSlug, projectId, issueId)
        .catch(() => ({ started: false, assigned: false }));
      if (result.started || result.assigned) onChange();
    }
  }, [branchName, canEdit, workspaceSlug, projectId, issueId, onChange]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.shiftKey && (event.key === "." || event.code === "Period")) {
        event.preventDefault();
        void copy();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [copy]);

  if (!branchName) return null;
  const repository = data.repositories.find((repo) => repo.id === repositoryId);

  const create = async () => {
    setBusy(true);
    try {
      const result = await githubIntegrationService.createBranch(workspaceSlug, projectId, issueId, {
        repository_id: repositoryId,
        base_branch: base.trim() || undefined,
        draft_pr: draftPr,
      });
      setToast({
        type: "success",
        title: result.pull_request_url ? "Branch and draft pull request created" : "Branch created",
        message: result.branch,
      });
      setCreating(false);
      onChange();
    } catch (error) {
      setToast({ type: "error", title: "Couldn't create the branch", message: (error as { error?: string })?.error });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex flex-col gap-1">
      <div className="flex items-center gap-1.5 px-2">
        <GitBranchOutline className="size-3.5 shrink-0 text-tertiary" />
        <code className="min-w-0 flex-1 truncate text-caption-sm-regular text-secondary" title={branchName}>
          {branchName}
        </code>
        <Tooltip label="Copy branch name (⌘/Ctrl + Shift + .)">
          <button
            type="button"
            aria-label="Copy branch name"
            className="shrink-0 text-tertiary hover:text-primary"
            onClick={() => void copy()}
          >
            <CopyOutline className="size-3.5" />
          </button>
        </Tooltip>
      </div>
      {canEdit && data.repositories.length > 0 && !creating && (
        <button
          type="button"
          className="self-start px-2 py-1 text-caption-md-medium text-tertiary hover:text-primary"
          onClick={() => setCreating(true)}
        >
          + Create branch
        </button>
      )}
      {creating && (
        <div className="flex flex-col gap-2 rounded-md border border-subtle p-2">
          <select
            className={fieldClassName}
            value={repositoryId}
            aria-label="Repository"
            onChange={(event) => setRepositoryId(event.target.value)}
          >
            {data.repositories.map((repo) => (
              <option key={repo.id} value={repo.id}>
                {repo.full_name}
              </option>
            ))}
          </select>
          <input
            className={fieldClassName}
            aria-label="Base branch"
            placeholder={`from ${repository?.default_branch || "main"}`}
            value={base}
            onChange={(event) => setBase(event.target.value)}
          />
          <label className="flex items-center gap-1.5 text-caption-sm-regular text-secondary">
            <input type="checkbox" checked={draftPr} onChange={(event) => setDraftPr(event.target.checked)} />
            Also open a draft pull request that closes this work item
          </label>
          <div className="flex items-center gap-2">
            <Button
              variant="primary"
              size="sm"
              stretch="auto"
              loading={busy}
              disabled={!repositoryId}
              label="Create"
              onClick={() => void create()}
            />
            <Button variant="ghost" size="sm" stretch="auto" label="Cancel" onClick={() => setCreating(false)} />
          </div>
        </div>
      )}
    </div>
  );
}
