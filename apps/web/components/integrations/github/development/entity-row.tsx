/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useState } from "react";
import {
  GitBranchOutline,
  GitCommitOutline,
  GitMergeOutline,
  GitPullRequestOutline,
  WorkItemsOutline,
} from "@makeplane/propel/icons";
import { Tooltip } from "@makeplane/propel/components/tooltip";
import { calculateTimeAgo, cn } from "@plane/utils";
// local
import type { TDevelopmentLink } from "../types";

const STATE_STYLE: Record<string, { label: string; className: string }> = {
  open: { label: "Open", className: "text-success-primary" },
  draft: { label: "Draft", className: "text-tertiary" },
  merged: { label: "Merged", className: "text-accent-primary" },
  closed: { label: "Closed", className: "text-danger-primary" },
  active: { label: "Branch", className: "text-secondary" },
};

const LINK_LABEL: Record<string, string> = {
  closes: "Closes",
  contributes: "Contributes",
  relates: "Related",
  synced: "Synced",
};

const CHECK_STYLE: Record<string, string> = {
  success: "bg-success-primary",
  failure: "bg-danger-primary",
  pending: "bg-warning-primary",
  neutral: "bg-layer-3",
};

function EntityIcon({ link }: { link: TDevelopmentLink }) {
  const { kind, state } = link.entity;
  const className = cn("size-4 shrink-0", STATE_STYLE[state]?.className ?? "text-secondary");
  if (kind === "branch") return <GitBranchOutline className={className} />;
  if (kind === "commit") return <GitCommitOutline className={className} />;
  if (kind === "issue") return <WorkItemsOutline className={className} />;
  if (kind === "pull_request" && state === "merged") return <GitMergeOutline className={className} />;
  return <GitPullRequestOutline className={className} />;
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
  const title =
    entity.kind === "pull_request" || entity.kind === "issue"
      ? entity.title
      : entity.kind === "commit"
        ? (data.message ?? entity.title).split("\n")[0]
        : entity.external_id;
  const prefix = entity.number ? `#${entity.number}` : entity.kind === "commit" ? entity.external_id.slice(0, 7) : "";
  const reviews = Object.entries(data.reviews ?? {});
  const [showChecks, setShowChecks] = useState(false);

  return (
    <div className="group flex items-start gap-2 rounded-md px-2 py-1.5 hover:bg-layer-1">
      <div className="pt-0.5">
        <EntityIcon link={link} />
      </div>
      <div className="min-w-0 flex-1">
        <a
          href={entity.url || undefined}
          target="_blank"
          rel="noreferrer"
          className="block truncate text-body-sm-medium text-primary hover:underline"
          title={title}
        >
          {prefix && <span className="text-tertiary">{prefix} </span>}
          {title}
        </a>
        <div className="flex flex-wrap items-center gap-x-1.5 text-caption-sm-regular text-tertiary">
          {entity.repository && <span className="truncate">{entity.repository}</span>}
          {entity.kind === "pull_request" && (
            <span className={STATE_STYLE[entity.state]?.className}>
              · {STATE_STYLE[entity.state]?.label ?? entity.state}
            </span>
          )}
          {data.base_ref && data.head_ref && (
            <span className="truncate">
              · {data.base_ref} ← {data.head_ref}
            </span>
          )}
          {typeof data.additions === "number" && (
            <span>
              · <span className="text-success-primary">+{data.additions}</span>{" "}
              <span className="text-danger-primary">−{data.deletions ?? 0}</span>
            </span>
          )}
          {data.checks && data.checks.total > 0 && (
            <Tooltip
              label={
                data.checks.failed
                  ? `${data.checks.failed} of ${data.checks.total} checks failing`
                  : `${data.checks.total} checks ${data.checks.state}`
              }
            >
              <button
                type="button"
                className="inline-flex items-center gap-1 hover:text-primary"
                aria-expanded={showChecks}
                onClick={() => setShowChecks((value) => !value)}
              >
                · <span className={cn("inline-block size-2 rounded-full", CHECK_STYLE[data.checks.state])} />
                checks
              </button>
            </Tooltip>
          )}
          {entity.updated_at && <span>· {calculateTimeAgo(entity.updated_at)}</span>}
          {entity.kind === "pull_request" && onViewDiff && (
            <button
              type="button"
              className="text-caption-sm-medium text-accent-primary hover:underline"
              onClick={() => onViewDiff(link)}
            >
              · View diff
            </button>
          )}
        </div>
        {link.sync && (
          <div
            className={cn(
              "mt-0.5 text-caption-sm-regular",
              link.sync.last_error ? "text-danger-primary" : "text-tertiary"
            )}
          >
            {link.sync.last_error
              ? `Sync failed: ${link.sync.last_error}`
              : link.sync.last_synced_at
                ? `Synced with GitHub · ${calculateTimeAgo(link.sync.last_synced_at)}`
                : "Syncing with GitHub"}
          </div>
        )}
        {showChecks && data.checks && (
          <ul className="mt-1 space-y-0.5">
            {data.checks.items.map((check) => (
              <li key={`${check.name}-${check.url}`} className="flex items-center gap-1.5 text-caption-sm-regular">
                <span className={cn("inline-block size-1.5 shrink-0 rounded-full", CHECK_STYLE[check.state])} />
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
        {(reviews.length > 0 ||
          (data.requested_teams?.length ?? 0) > 0 ||
          (data.requested_reviewers?.length ?? 0) > 0) && (
          <div className="mt-1 flex flex-wrap items-center gap-1">
            {reviews.map(([login, review]) => (
              <Tooltip key={login} label={`${login}: ${review.state.toLowerCase().replace("_", " ")}`}>
                <span
                  className={cn("rounded-sm px-1 text-caption-sm-regular", {
                    "bg-success-subtle text-success-primary": review.state === "APPROVED",
                    "bg-danger-subtle text-danger-primary": review.state === "CHANGES_REQUESTED",
                    "bg-layer-2 text-secondary": review.state !== "APPROVED" && review.state !== "CHANGES_REQUESTED",
                  })}
                >
                  @{login}
                </span>
              </Tooltip>
            ))}
            {data.requested_reviewers
              ?.filter((login) => !data.reviews?.[login])
              .map((login) => (
                <span key={login} className="rounded-sm bg-layer-2 px-1 text-caption-sm-regular text-tertiary">
                  @{login} · requested
                </span>
              ))}
            {data.requested_teams?.map((team) => (
              <span key={team} className="rounded-sm bg-layer-2 px-1 text-caption-sm-regular text-secondary">
                review requested: {team}
              </span>
            ))}
          </div>
        )}
        {(data.previews?.length ?? 0) > 0 && (
          <div className="mt-1 flex flex-wrap gap-2">
            {data.previews?.map((preview) => (
              <a
                key={preview.url}
                href={preview.url}
                target="_blank"
                rel="noreferrer"
                className="text-caption-sm-medium text-accent-primary hover:underline"
              >
                {preview.name}
              </a>
            ))}
          </div>
        )}
      </div>
      <span className="shrink-0 rounded-sm bg-layer-2 px-1.5 py-0.5 text-caption-sm-regular text-secondary">
        {LINK_LABEL[link.link_type] ?? link.link_type}
      </span>
      {canEdit && (
        <button
          type="button"
          aria-label="Unlink"
          className="shrink-0 text-caption-sm-medium text-tertiary opacity-0 group-hover:opacity-100 hover:text-danger-primary focus:opacity-100"
          onClick={() => onUnlink(link)}
        >
          Unlink
        </button>
      )}
    </div>
  );
}
