/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useState } from "react";
import Link from "next/link";
import {
  ClosedPrOutline,
  CodeOutline,
  DraftPrOutline,
  GitMergeOutline,
  GitPullRequestOutline,
} from "@makeplane/propel/icons";
import { Tooltip } from "@makeplane/propel/components/tooltip";
import { calculateTimeAgo, calculateTimeAgoShort, cn } from "@plane/utils";
// local
import { PullRequestDiffViewer } from "./pr-diff-viewer";
import type { TPullRequestListItem } from "./types";

const STATE_STYLE: Record<string, { label: string; className: string; Icon: typeof GitPullRequestOutline }> = {
  open: {
    label: "Open",
    className: "text-success-primary",
    Icon: GitPullRequestOutline,
  },
  draft: { label: "Draft", className: "text-tertiary", Icon: DraftPrOutline },
  merged: {
    label: "Merged",
    className: "text-accent-primary",
    Icon: GitMergeOutline,
  },
  closed: {
    label: "Closed",
    className: "text-danger-primary",
    Icon: ClosedPrOutline,
  },
};

const CHECK_DOT: Record<string, string> = {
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

function Dot() {
  return (
    <span aria-hidden className="shrink-0 text-placeholder">
      ·
    </span>
  );
}

export function PullRequestListItem({ pr, workspaceSlug }: { pr: TPullRequestListItem; workspaceSlug: string }) {
  const [showDiff, setShowDiff] = useState(false);
  const stateInfo = STATE_STYLE[pr.state] ?? {
    label: pr.state,
    className: "text-secondary",
    Icon: GitPullRequestOutline,
  };
  const { Icon } = stateInfo;
  const { approved, changes_requested: changesRequested } = pr.review_summary;
  const repoName = pr.repository?.split("/").pop() ?? null;
  const hasChecks = Boolean(pr.checks && (pr.checks.total ?? 0) > 0);
  const checksLabel = pr.checks
    ? pr.checks.failed
      ? `${pr.checks.failed} of ${pr.checks.total} checks failing`
      : `${CHECK_LABEL[pr.checks.state] ?? pr.checks.state} (${pr.checks.total})`
    : "";

  return (
    <div className="group flex items-start gap-3 px-3 py-3 hover:bg-layer-1/60 sm:px-4">
      <Tooltip label={stateInfo.label}>
        <span className="pt-0.5" aria-label={stateInfo.label}>
          <Icon className={cn("size-4 shrink-0", stateInfo.className)} />
        </span>
      </Tooltip>

      <div className="min-w-0 flex-1">
        <a
          href={pr.url || undefined}
          target="_blank"
          rel="noreferrer"
          className="line-clamp-2 text-body-sm-medium break-words text-primary hover:underline sm:line-clamp-1"
          title={pr.title}
        >
          {pr.title || "Untitled pull request"}
        </a>

        <div className="mt-1 flex min-w-0 items-center gap-x-1.5 overflow-hidden text-caption-sm-regular whitespace-nowrap text-tertiary">
          {(repoName || pr.number !== null) && (
            <span className="font-mono shrink-0 text-secondary" title={pr.repository ?? undefined}>
              {repoName}
              {pr.number !== null && `#${pr.number}`}
            </span>
          )}
          {pr.author_login && (
            <>
              <Dot />
              <span className="min-w-0 truncate">@{pr.author_login}</span>
            </>
          )}
          {pr.updated_at && (
            <>
              <Dot />
              <span className="shrink-0" title={calculateTimeAgo(pr.updated_at)}>
                {calculateTimeAgoShort(pr.updated_at)}
              </span>
            </>
          )}
          {pr.base_ref && pr.head_ref && (
            <span className="font-mono hidden min-w-0 truncate md:inline" title={`${pr.head_ref} → ${pr.base_ref}`}>
              <Dot /> {pr.head_ref} → {pr.base_ref}
            </span>
          )}
          {typeof pr.additions === "number" && (
            <>
              <Dot />
              <span className="font-mono shrink-0">
                <span className="text-success-primary">+{pr.additions}</span>{" "}
                <span className="text-danger-primary">−{pr.deletions ?? 0}</span>
              </span>
            </>
          )}
        </div>

        {pr.work_items.length > 0 && (
          <div className="mt-1.5 flex flex-wrap items-center gap-1">
            {pr.work_items.map((item) => (
              <Link
                key={item.id}
                href={`/${workspaceSlug}/browse/${item.identifier}/`}
                className="inline-flex max-w-full items-center gap-1 rounded-sm bg-layer-2 px-1.5 py-0.5 text-caption-sm-medium text-secondary hover:text-primary"
                title={item.name}
              >
                {item.state_color && (
                  <span
                    className="inline-block size-1.5 shrink-0 rounded-full"
                    style={{ backgroundColor: item.state_color }}
                  />
                )}
                <span className="shrink-0">{item.identifier}</span>
                <span className="font-normal hidden max-w-48 truncate text-tertiary md:inline">{item.name}</span>
              </Link>
            ))}
          </div>
        )}
      </div>

      <div className="flex shrink-0 items-center gap-2.5 pt-0.5">
        {changesRequested > 0 && (
          <Tooltip label={`${changesRequested} requested changes`}>
            <span className="text-caption-sm-medium text-danger-primary">✕{changesRequested}</span>
          </Tooltip>
        )}
        {approved > 0 && (
          <Tooltip label={`${approved} approved`}>
            <span className="text-caption-sm-medium text-success-primary">✓{approved}</span>
          </Tooltip>
        )}
        {hasChecks && pr.checks && (
          <Tooltip label={checksLabel}>
            <span className="inline-flex items-center" aria-label={checksLabel}>
              <span className={cn("inline-block size-2 rounded-full", CHECK_DOT[pr.checks.state] ?? "bg-layer-3")} />
            </span>
          </Tooltip>
        )}
        {pr.number !== null && (
          <Tooltip label="View diff">
            <button
              type="button"
              aria-label="View diff"
              onClick={() => setShowDiff(true)}
              className="-m-1 rounded-sm p-1 text-tertiary hover:bg-layer-2 hover:text-primary pointer-coarse:p-1.5"
            >
              <CodeOutline className="size-3.5" />
            </button>
          </Tooltip>
        )}
      </div>
      {showDiff && <PullRequestDiffViewer workspaceSlug={workspaceSlug} pr={pr} onClose={() => setShowDiff(false)} />}
    </div>
  );
}
