/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useState } from "react";
import type { ReactNode } from "react";
import {
  ChevronDownOutline,
  ClosedPrOutline,
  CodeOutline,
  DraftPrOutline,
  GitBranchOutline,
  GitCommitOutline,
  GitMergeOutline,
  GitPullRequestOutline,
  UnlinkOutline,
  WorkItemsOutline,
} from "@makeplane/propel/icons";
import { Tooltip } from "@makeplane/propel/components/tooltip";
import { calculateTimeAgo, calculateTimeAgoShort, cn } from "@plane/utils";
// local
import type { TDevelopmentLink } from "../types";

const STATE_STYLE: Record<string, { label: string; text: string; pill: string }> = {
  open: { label: "Open", text: "text-success-primary", pill: "bg-success-subtle text-success-primary" },
  draft: { label: "Draft", text: "text-tertiary", pill: "bg-layer-2 text-secondary" },
  merged: { label: "Merged", text: "text-accent-primary", pill: "bg-accent-subtle text-accent-primary" },
  closed: { label: "Closed", text: "text-danger-primary", pill: "bg-danger-subtle text-danger-primary" },
  active: { label: "Active", text: "text-secondary", pill: "bg-layer-2 text-secondary" },
};

const LINK_LABEL: Record<string, string> = {
  closes: "Closes",
  contributes: "Contributes",
  relates: "Related",
  synced: "Synced",
};

const CHECK_DOT: Record<string, string> = {
  success: "bg-success-primary",
  failure: "bg-danger-primary",
  pending: "bg-warning-primary",
  neutral: "bg-layer-3",
};

const KIND_LABEL: Record<string, string> = {
  pull_request: "Pull request",
  branch: "Branch",
  commit: "Commit",
  issue: "GitHub issue",
  deployment: "Deployment",
};

function EntityIcon({ link }: { link: TDevelopmentLink }) {
  const { kind, state } = link.entity;
  const className = cn("size-4 shrink-0", STATE_STYLE[state]?.text ?? "text-secondary");
  if (kind === "branch") return <GitBranchOutline className={className} />;
  if (kind === "commit") return <GitCommitOutline className={className} />;
  if (kind === "issue") return <WorkItemsOutline className={className} />;
  if (state === "merged") return <GitMergeOutline className={className} />;
  if (state === "draft") return <DraftPrOutline className={className} />;
  if (state === "closed") return <ClosedPrOutline className={className} />;
  return <GitPullRequestOutline className={className} />;
}

function Pill({ className, children, title }: { className: string; children: ReactNode; title?: string }) {
  return (
    <span
      title={title}
      className={cn("inline-flex shrink-0 items-center rounded-sm px-1.5 py-px text-caption-sm-medium", className)}
    >
      {children}
    </span>
  );
}

type Props = {
  link: TDevelopmentLink;
  canEdit: boolean;
  onUnlink: (link: TDevelopmentLink) => void;
  onViewDiff?: (link: TDevelopmentLink) => void;
};

export function DevelopmentEntityRow({ link, canEdit, onUnlink, onViewDiff }: Props) {
  const { entity } = link;
  const data = entity.data;
  const isPullRequest = entity.kind === "pull_request";
  const title =
    isPullRequest || entity.kind === "issue"
      ? entity.title
      : entity.kind === "commit"
        ? (data.message ?? entity.title).split("\n")[0]
        : entity.external_id;
  const repoName = entity.repository?.split("/").pop() ?? "";
  const reference = entity.number
    ? `${repoName}#${entity.number}`
    : entity.kind === "commit"
      ? `${repoName}@${entity.external_id.slice(0, 7)}`
      : repoName;
  const stateStyle = STATE_STYLE[entity.state];
  const checks = data.checks && data.checks.total > 0 ? data.checks : null;
  const passedChecks = checks ? checks.total - checks.failed - checks.pending : 0;
  const reviews = Object.entries(data.reviews ?? {});
  const pendingReviewers = (data.requested_reviewers ?? []).filter((login) => !data.reviews?.[login]);
  const hasReviewers = reviews.length > 0 || pendingReviewers.length > 0 || (data.requested_teams?.length ?? 0) > 0;
  const hasFooter = Boolean(checks) || typeof data.additions === "number" || (isPullRequest && onViewDiff);
  const [showChecks, setShowChecks] = useState(false);

  return (
    <div className="group/entity rounded-lg border border-subtle bg-surface-1 transition-colors hover:border-strong">
      <div className="flex items-start gap-2 p-2.5 pb-2">
        <Tooltip label={`${KIND_LABEL[entity.kind] ?? entity.kind}${stateStyle ? ` · ${stateStyle.label}` : ""}`}>
          <span className="pt-0.5">
            <EntityIcon link={link} />
          </span>
        </Tooltip>
        <div className="min-w-0 flex-1">
          <a
            href={entity.url || undefined}
            target="_blank"
            rel="noreferrer"
            className="line-clamp-2 text-body-xs-medium break-words text-primary hover:underline"
            title={title}
          >
            {title}
          </a>
          <div className="mt-1 flex min-w-0 items-center gap-1.5 text-caption-sm-regular whitespace-nowrap text-tertiary">
            {isPullRequest && stateStyle && <Pill className={stateStyle.pill}>{stateStyle.label}</Pill>}
            <Pill
              className="border border-subtle text-secondary"
              title={
                link.sync?.last_synced_at && !link.sync.last_error
                  ? `Synced with GitHub ${calculateTimeAgo(link.sync.last_synced_at)}`
                  : undefined
              }
            >
              {LINK_LABEL[link.link_type] ?? link.link_type}
            </Pill>
            {reference && (
              <span
                className="font-mono min-w-0 truncate"
                title={
                  data.head_ref && data.base_ref
                    ? `${entity.repository} · ${data.head_ref} → ${data.base_ref}`
                    : (entity.repository ?? undefined)
                }
              >
                {reference}
              </span>
            )}
            {entity.updated_at && (
              <span className="shrink-0" title={calculateTimeAgo(entity.updated_at)}>
                · {calculateTimeAgoShort(entity.updated_at)}
              </span>
            )}
          </div>
          {entity.agent && (
            <div className="mt-1">
              <Pill className="bg-accent-subtle text-accent-primary" title={`Opened by the ${entity.agent.name} agent`}>
                by {entity.agent.name}
              </Pill>
            </div>
          )}
        </div>
        {canEdit && (
          <Tooltip label="Unlink">
            <button
              type="button"
              aria-label={`Unlink ${title}`}
              className="-m-1 shrink-0 rounded-sm p-1 text-tertiary transition-opacity hover:bg-layer-2 hover:text-danger-primary focus-visible:opacity-100 pointer-coarse:p-1.5 pointer-fine:opacity-0 pointer-fine:group-hover/entity:opacity-100"
              onClick={() => onUnlink(link)}
            >
              <UnlinkOutline className="size-3.5" />
            </button>
          </Tooltip>
        )}
      </div>

      {hasReviewers && (
        <div className="flex flex-wrap items-center gap-1 px-2.5 pb-2 pl-8.5">
          {reviews.map(([login, review]) => (
            <Tooltip key={login} label={`${login}: ${review.state.toLowerCase().replace("_", " ")}`}>
              <span
                className={cn("rounded-sm px-1.5 py-px text-caption-sm-regular", {
                  "bg-success-subtle text-success-primary": review.state === "APPROVED",
                  "bg-danger-subtle text-danger-primary": review.state === "CHANGES_REQUESTED",
                  "bg-layer-2 text-secondary": review.state !== "APPROVED" && review.state !== "CHANGES_REQUESTED",
                })}
              >
                {review.state === "APPROVED" ? "✓ " : review.state === "CHANGES_REQUESTED" ? "✕ " : ""}@{login}
              </span>
            </Tooltip>
          ))}
          {pendingReviewers.map((login) => (
            <Tooltip key={login} label={`${login}: review requested`}>
              <span className="rounded-sm border border-dashed border-subtle px-1.5 py-px text-caption-sm-regular text-tertiary">
                @{login}
              </span>
            </Tooltip>
          ))}
          {data.requested_teams?.map((team) => (
            <Tooltip key={team} label={`Team review requested: ${team}`}>
              <span className="rounded-sm border border-dashed border-subtle px-1.5 py-px text-caption-sm-regular text-tertiary">
                {team}
              </span>
            </Tooltip>
          ))}
        </div>
      )}

      {link.sync && (link.sync.last_error || !link.sync.last_synced_at) && (
        <div
          className={cn(
            "px-2.5 pb-2 pl-8.5 text-caption-sm-regular",
            link.sync.last_error ? "text-danger-primary" : "text-tertiary"
          )}
        >
          {link.sync.last_error ? `Sync failed: ${link.sync.last_error}` : "Syncing with GitHub…"}
        </div>
      )}

      {(data.previews?.length ?? 0) > 0 && (
        <div className="flex flex-wrap gap-x-3 gap-y-1 px-2.5 pb-2 pl-8.5">
          {data.previews?.map((preview) => (
            <a
              key={preview.url}
              href={preview.url}
              target="_blank"
              rel="noreferrer"
              className="text-caption-sm-medium text-accent-primary hover:underline"
            >
              {preview.name} ↗
            </a>
          ))}
        </div>
      )}

      {hasFooter && (
        <div className="flex items-center gap-3 border-t border-subtle px-2.5 py-1.5 text-caption-sm-regular text-tertiary">
          {checks && (
            <button
              type="button"
              aria-expanded={showChecks}
              onClick={() => setShowChecks((value) => !value)}
              className="inline-flex min-w-0 items-center gap-1.5 hover:text-primary pointer-coarse:py-1.5"
            >
              <span className={cn("inline-block size-2 shrink-0 rounded-full", CHECK_DOT[checks.state])} />
              <span className="truncate">
                {checks.failed
                  ? `${checks.failed} failing`
                  : checks.pending
                    ? `${checks.pending} running`
                    : `${passedChecks}/${checks.total} checks`}
              </span>
              <ChevronDownOutline className={cn("size-3 shrink-0 transition-transform", showChecks && "rotate-180")} />
            </button>
          )}
          {typeof data.additions === "number" && (
            <span className="font-mono shrink-0">
              <span className="text-success-primary">+{data.additions}</span>{" "}
              <span className="text-danger-primary">−{data.deletions ?? 0}</span>
            </span>
          )}
          {isPullRequest && onViewDiff && (
            <button
              type="button"
              onClick={() => onViewDiff(link)}
              className="ml-auto inline-flex shrink-0 items-center gap-1 rounded-sm px-1.5 py-0.5 text-caption-sm-medium text-secondary hover:bg-layer-2 hover:text-primary pointer-coarse:py-1.5"
            >
              <CodeOutline className="size-3.5" />
              Diff
            </button>
          )}
        </div>
      )}

      {showChecks && checks && (
        <ul className="space-y-1 border-t border-subtle px-2.5 py-2">
          {checks.items.map((check) => (
            <li key={`${check.name}-${check.url}`} className="flex items-center gap-2 text-caption-sm-regular">
              <span className={cn("inline-block size-1.5 shrink-0 rounded-full", CHECK_DOT[check.state])} />
              {check.url ? (
                <a
                  href={check.url}
                  target="_blank"
                  rel="noreferrer"
                  className="truncate text-secondary hover:underline"
                >
                  {check.name}
                </a>
              ) : (
                <span className="truncate text-secondary">{check.name}</span>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
