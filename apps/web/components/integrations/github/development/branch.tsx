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
import { DevelopmentFormPanel, developmentFieldClassName } from "./form-panel";

type BaseProps = {
  workspaceSlug: string;
  projectId: string;
  issueId: string;
  data: TDevelopmentResponse;
  canEdit: boolean;
  onChange: () => void;
};

/** The suggested branch name, with copy (button or Cmd/Ctrl+Shift+.). Copying may start/assign the item. */
export function DevelopmentBranchChip(props: BaseProps) {
  const { workspaceSlug, projectId, issueId, data, canEdit, onChange } = props;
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

  return (
    <Tooltip label="Copy branch name (⌘/Ctrl + Shift + .)">
      <button
        type="button"
        onClick={() => void copy()}
        className="group/branch flex w-full min-w-0 items-center gap-2 rounded-md border border-subtle bg-layer-1 px-2.5 py-1.5 text-left transition-colors hover:border-strong pointer-coarse:py-2"
      >
        <GitBranchOutline className="size-3.5 shrink-0 text-tertiary" />
        <code className="min-w-0 flex-1 truncate text-caption-sm-regular text-secondary">{branchName}</code>
        <CopyOutline className="size-3.5 shrink-0 text-tertiary group-hover/branch:text-primary" />
        <span className="sr-only">Copy branch name</span>
      </button>
    </Tooltip>
  );
}

/** Create the branch (and optionally a draft PR) on GitHub. */
export function DevelopmentCreateBranchForm(props: BaseProps & { onClose: () => void }) {
  const { workspaceSlug, projectId, issueId, data, onChange, onClose } = props;
  const [repositoryId, setRepositoryId] = useState(data.repositories[0]?.id ?? "");
  const [base, setBase] = useState("");
  const [draftPr, setDraftPr] = useState(true);
  const [busy, setBusy] = useState(false);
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
      onClose();
      onChange();
    } catch (error) {
      setToast({ type: "error", title: "Couldn't create the branch", message: (error as { error?: string })?.error });
    } finally {
      setBusy(false);
    }
  };

  return (
    <DevelopmentFormPanel title="Create branch on GitHub" onClose={onClose}>
      {data.repositories.length > 1 && (
        <select
          className={developmentFieldClassName}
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
      )}
      <input
        className={developmentFieldClassName}
        aria-label="Base branch"
        placeholder={`Base branch (${repository?.default_branch || "main"})`}
        value={base}
        onChange={(event) => setBase(event.target.value)}
      />
      <label className="flex cursor-pointer items-start gap-2 text-caption-md-regular text-secondary">
        <input
          type="checkbox"
          className="mt-0.5 size-3.5 shrink-0"
          checked={draftPr}
          onChange={(event) => setDraftPr(event.target.checked)}
        />
        Open a draft pull request that closes this work item
      </label>
      <div className="flex items-center justify-end gap-2">
        <Button variant="ghost" size="sm" stretch="auto" label="Cancel" onClick={onClose} />
        <Button
          variant="primary"
          size="sm"
          stretch="auto"
          loading={busy}
          disabled={!repositoryId}
          label="Create"
          onClick={() => void create()}
        />
      </div>
    </DevelopmentFormPanel>
  );
}
