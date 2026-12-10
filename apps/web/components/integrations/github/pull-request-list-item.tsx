/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useState } from "react";
import Link from "next/link";
import { GitMergeOutline, GitPullRequestOutline } from "@makeplane/propel/icons";
import { Tooltip } from "@makeplane/propel/components/tooltip";
import { calculateTimeAgo, cn } from "@plane/utils";
// local
import { PullRequestDiffViewer } from "./pr-diff-viewer";
import type { TPullRequestListItem } from "./types";

const STATE_STYLE: Record<string, { label: string; className: string }> = {
  open: { label: "Open", className: "text-success-primary" },
  draft: { label: "Draft", className: "text-tertiary" },
  merged: { label: "Merged", className: "text-accent-primary" },
  closed: { label: "Closed", className: "text-danger-primary" },
};

const CHECK_STYLE: Record<string, string> = {
  success: "bg-success-primary",
  failure: "bg-danger-primary",
  pending: "bg-warning-primary",
  neutral: "bg-layer-3",
};

const CHECK_LABEL: Record<string, string> = {
  success: "Checks passing",
  failure: "Checks failing",
  pending: "Checks running",
  neutral: "Checks neutral",
};

function PullRequestIcon({ state }: { state: string }) {
  const className = cn("size-4 shrink-0", STATE_STYLE[state]?.className ?? "text-secondary");
  if (state === "merged") return <GitMergeOutline className={className} />;
  return <GitPullRequestOutline className={className} />;
}

export function PullRequestListItem({ pr, workspaceSlug }: { pr: TPullRequestListItem; workspaceSlug: string }) {
  const [showDiff, setShowDiff] = useState(false);
  const stateInfo = STATE_STYLE[pr.state] ?? { label: pr.state, className: "text-secondary" };
  const { approved, changes_requested: changesRequested, pending } = pr.review_summary;

  return (
    <div className="flex flex-col gap-1.5 px-4 py-3 hover:bg-layer-1/60 sm:flex-row sm:items-start sm:justify-between sm:gap-4">
      <div className="flex min-w-0 flex-1 items-start gap-2.5">
        <div className="pt-0.5">
          <PullRequestIcon state={pr.state} />
        </div>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
            <a
              href={pr.url || undefined}
              target="_blank"
              rel="noreferrer"
              className="truncate text-body-sm-medium text-primary hover:underline"
              title={pr.title}
            >
              {pr.number !== null && <span className="text-tertiary">#{pr.number} </span>}
              {pr.title || "Untitled pull request"}
            </a>
            <span className={cn("text-caption-sm-medium", stateInfo.className)}>{stateInfo.label}</span>
          </div>

          <div className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-caption-sm-regular text-tertiary">
            {pr.repository && <span className="font-mono text-secondary">{pr.repository}</span>}
            {pr.author_login && <span>by @{pr.author_login}</span>}
            {pr.base_ref && pr.head_ref && (
              <span className="font-mono truncate">
                {pr.base_ref} ← {pr.head_ref}
              </span>
            )}
            {typeof pr.additions === "number" && (
              <span>
                <span className="text-success-primary">+{pr.additions}</span>{" "}
                <span className="text-danger-primary">−{pr.deletions ?? 0}</span>
              </span>
            )}
            {pr.updated_at && <span>· {calculateTimeAgo(pr.updated_at)}</span>}
          </div>

          {pr.work_items.length > 0 && (
            <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
              {pr.work_items.map((item) => (
                <Link
                  key={item.id}
                  href={`/${workspaceSlug}/browse/${item.identifier}/`}
                  className="inline-flex items-center gap-1.5 rounded-sm border border-subtle bg-layer-2 px-1.5 py-0.5 text-caption-sm-regular text-secondary hover:border-strong hover:text-primary"
                  title={item.name}
                >
                  {item.state_color && (
                    <span
                      className="inline-block size-1.5 shrink-0 rounded-full"
                      style={{ backgroundColor: item.state_color }}
                    />
                  )}
                  <span className="font-medium text-primary">{item.identifier}</span>
                  <span className="max-w-52 truncate">{item.name}</span>
                </Link>
              ))}
            </div>
          )}
        </div>
      </div>

      <div className="flex shrink-0 flex-wrap items-center gap-2 pl-6 sm:pl-0">
        {changesRequested > 0 && (
          <span className="rounded-sm bg-danger-subtle px-1.5 py-0.5 text-caption-sm-medium text-danger-primary">
            {changesRequested} changes requested
          </span>
        )}
        {approved > 0 && (
          <span className="rounded-sm bg-success-subtle px-1.5 py-0.5 text-caption-sm-medium text-success-primary">
            {approved} approved
          </span>
        )}
        {pending > 0 && (
          <span className="rounded-sm bg-layer-2 px-1.5 py-0.5 text-caption-sm-regular text-secondary">
            {pending} pending
          </span>
        )}
        {pr.checks && (pr.checks.total ?? 0) > 0 && (
          <Tooltip
            label={
              pr.checks.failed
                ? `${pr.checks.failed} of ${pr.checks.total} checks failing`
                : `${CHECK_LABEL[pr.checks.state] ?? pr.checks.state} (${pr.checks.total})`
            }
          >
            <span className="inline-flex items-center gap-1 rounded-sm border border-subtle bg-layer-1 px-1.5 py-0.5 text-caption-sm-regular text-secondary">
              <span className={cn("inline-block size-2 rounded-full", CHECK_STYLE[pr.checks.state] ?? "bg-layer-3")} />
              {pr.checks.failed ? `${pr.checks.failed} failing` : pr.checks.state}
            </span>
          </Tooltip>
        )}
        {pr.number !== null && (
          <button
            type="button"
            onClick={() => setShowDiff(true)}
            className="rounded-sm border border-subtle bg-surface-1 px-2 py-0.5 text-caption-sm-medium text-secondary hover:border-strong hover:text-primary"
          >
            Diff
          </button>
        )}
      </div>
      {showDiff && <PullRequestDiffViewer workspaceSlug={workspaceSlug} pr={pr} onClose={() => setShowDiff(false)} />}
    </div>
  );
}
