/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useCallback, useEffect, useState } from "react";
import { Button } from "@makeplane/propel/components/button";
import { cn } from "@plane/utils";
// services
import { githubIntegrationService } from "@/services/integrations/github-integration.service";
// local
import type { TDevelopmentLink, TPullRequestDiffFile, TPullRequestDiffResponse, TPullRequestListItem } from "./types";

type Props =
  | {
      workspaceSlug: string;
      projectId: string;
      issueId: string;
      link: TDevelopmentLink;
      pr?: never;
      onClose: () => void;
    }
  | {
      workspaceSlug: string;
      projectId?: never;
      issueId?: never;
      link?: never;
      pr: TPullRequestListItem;
      onClose: () => void;
    };

type DiffError = {
  code?: string;
  error?: string;
};

const FILE_STATUS_STYLE: Record<string, { label: string; className: string }> = {
  added: { label: "added", className: "bg-success-subtle text-success-primary" },
  modified: { label: "modified", className: "bg-accent-subtle text-accent-primary" },
  removed: { label: "removed", className: "bg-danger-subtle text-danger-primary" },
  renamed: { label: "renamed", className: "bg-layer-2 text-secondary" },
  copied: { label: "copied", className: "bg-layer-2 text-secondary" },
};

function DiffFileCard({ file, prUrl }: { file: TPullRequestDiffFile; prUrl: string }) {
  const [collapsed, setCollapsed] = useState(false);
  const badge = FILE_STATUS_STYLE[file.status] ?? {
    label: file.status,
    className: "bg-layer-2 text-secondary",
  };
  const lines = file.patch
    ? file.patch.split("\n").map((text, idx) => ({ id: `${file.filename}:L${idx + 1}:${text.slice(0, 16)}`, text }))
    : [];

  return (
    <div className="overflow-hidden rounded-md border border-subtle bg-surface-1">
      <button
        type="button"
        aria-expanded={!collapsed}
        onClick={() => setCollapsed((prev) => !prev)}
        className="flex w-full items-center justify-between gap-2 border-b border-subtle bg-layer-1 px-3 py-2 text-left hover:bg-layer-2"
      >
        <div className="flex min-w-0 items-center gap-2">
          <span className="shrink-0 text-caption-sm-medium text-tertiary">{collapsed ? "▸" : "▾"}</span>
          <span className={cn("shrink-0 rounded-sm px-1.5 py-0.5 text-caption-sm-medium", badge.className)}>
            {badge.label}
          </span>
          <code className="truncate text-caption-md-medium text-primary" title={file.filename}>
            {file.previous_filename ? `${file.previous_filename} → ${file.filename}` : file.filename}
          </code>
        </div>
        <div className="flex shrink-0 items-center gap-2 text-caption-sm-medium">
          <span className="text-success-primary">+{file.additions}</span>
          <span className="text-danger-primary">−{file.deletions}</span>
        </div>
      </button>
      {!collapsed && (
        <div className="overflow-x-auto bg-surface-1">
          {file.is_binary ? (
            <div className="px-3 py-3 text-caption-md-regular text-tertiary">Binary file not shown.</div>
          ) : lines.length === 0 ? (
            <div className="flex items-center justify-between gap-2 px-3 py-3 text-caption-md-regular text-tertiary">
              <span>
                {file.truncated ? "Diff is too large to display inline." : "No textual diff available for this file."}
              </span>
              {(file.blob_url || prUrl) && (
                <a
                  href={file.blob_url || prUrl}
                  target="_blank"
                  rel="noreferrer"
                  className="shrink-0 text-accent-primary hover:underline"
                >
                  View on GitHub
                </a>
              )}
            </div>
          ) : (
            <div className="font-mono text-xs leading-5">
              {lines.map((line) => {
                const isHunk = line.text.startsWith("@@");
                const isAdd = !isHunk && line.text.startsWith("+");
                const isDel = !isHunk && line.text.startsWith("-");
                return (
                  <div
                    key={line.id}
                    className={cn("px-3 py-0.5 whitespace-pre", {
                      "bg-accent-subtle text-accent-primary": isHunk,
                      "bg-success-subtle text-success-primary": isAdd,
                      "bg-danger-subtle text-danger-primary": isDel,
                      "text-secondary": !isHunk && !isAdd && !isDel,
                    })}
                  >
                    {line.text || " "}
                  </div>
                );
              })}
              {file.truncated && (
                <div className="font-sans flex items-center justify-between border-t border-subtle bg-layer-1 px-3 py-2 text-caption-sm-regular text-tertiary">
                  <span>Large patch truncated.</span>
                  {(file.blob_url || prUrl) && (
                    <a
                      href={file.blob_url || prUrl}
                      target="_blank"
                      rel="noreferrer"
                      className="text-accent-primary hover:underline"
                    >
                      View full diff on GitHub
                    </a>
                  )}
                </div>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

export function PullRequestDiffViewer(props: Props) {
  const { workspaceSlug, onClose } = props;
  const entityId = props.link ? props.link.entity.id : props.pr.id;
  const fallbackNumber = props.link ? props.link.entity.number : props.pr.number;
  const fallbackTitle = props.link ? props.link.entity.title : props.pr.title;
  const fallbackUrl = props.link ? props.link.entity.url : props.pr.url;
  const fallbackRepo = props.link ? props.link.entity.repository : props.pr.repository;
  const fallbackHeadRef = props.link ? props.link.entity.data.head_ref : props.pr.head_ref;
  const fallbackBaseRef = props.link ? props.link.entity.data.base_ref : props.pr.base_ref;
  const fallbackAdditions = props.link ? props.link.entity.data.additions : props.pr.additions;
  const fallbackDeletions = props.link ? props.link.entity.data.deletions : props.pr.deletions;
  const fallbackChangedFiles = props.link ? props.link.entity.data.changed_files : undefined;
  const projectId = props.link ? props.projectId : undefined;
  const issueId = props.link ? props.issueId : undefined;

  const [data, setData] = useState<TPullRequestDiffResponse | null>(null);
  const [files, setFiles] = useState<TPullRequestDiffFile[]>([]);
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<DiffError | null>(null);

  const loadPage = useCallback(
    async (targetPage: number, append: boolean) => {
      if (append) {
        setLoadingMore(true);
      } else {
        setLoading(true);
        setError(null);
      }
      try {
        const response =
          projectId && issueId
            ? await githubIntegrationService.getPullRequestDiff(workspaceSlug, projectId, issueId, entityId, {
                page: targetPage,
                per_page: 30,
              })
            : await githubIntegrationService.getWorkspacePullRequestDiff(workspaceSlug, entityId, {
                page: targetPage,
                per_page: 30,
              });
        setData(response);
        setPage(response.page);
        setFiles((prev) => (append ? [...prev, ...response.files] : response.files));
      } catch (err) {
        setError((err as DiffError) ?? { error: "Could not load pull request diff." });
      } finally {
        setLoading(false);
        setLoadingMore(false);
      }
    },
    [workspaceSlug, projectId, issueId, entityId]
  );

  useEffect(() => {
    void loadPage(1, false);
  }, [loadPage]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onClose]);

  const pr = data?.pull_request;
  const prUrl = pr?.html_url || fallbackUrl;
  const headRef = pr?.head_ref || fallbackHeadRef;
  const baseRef = pr?.base_ref || fallbackBaseRef;
  const additions = pr?.additions ?? fallbackAdditions ?? undefined;
  const deletions = pr?.deletions ?? fallbackDeletions ?? undefined;
  const changedFiles = pr?.changed_files ?? fallbackChangedFiles ?? files.length;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      <button type="button" aria-label="Close diff viewer" className="fixed inset-0 bg-backdrop" onClick={onClose} />
      <div
        role="dialog"
        aria-modal="true"
        aria-label={`Pull request #${fallbackNumber ?? ""} diff`}
        className="shadow-xl relative z-10 flex max-h-[85vh] w-full max-w-5xl flex-col overflow-hidden rounded-lg border border-subtle bg-surface-1"
      >
        <div className="flex items-start justify-between gap-4 border-b border-subtle px-5 py-3.5">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              {fallbackNumber && <span className="text-body-sm-medium text-tertiary">#{fallbackNumber}</span>}
              <h2 className="truncate text-body-md-semibold text-primary">{pr?.title || fallbackTitle}</h2>
            </div>
            <div className="mt-1 flex flex-wrap items-center gap-x-2 text-caption-sm-regular text-tertiary">
              {(pr?.repo || fallbackRepo) && <span>{pr?.repo || fallbackRepo}</span>}
              {headRef && baseRef && (
                <span>
                  · <code>{headRef}</code> → <code>{baseRef}</code>
                </span>
              )}
              {typeof additions === "number" && (
                <span>
                  · <span className="text-success-primary">+{additions}</span>{" "}
                  <span className="text-danger-primary">−{deletions ?? 0}</span>
                </span>
              )}
              {typeof changedFiles === "number" && (
                <span>
                  · {changedFiles} {changedFiles === 1 ? "file" : "files"}
                </span>
              )}
            </div>
          </div>
          <div className="flex shrink-0 items-center gap-2">
            {prUrl && (
              <a
                href={prUrl}
                target="_blank"
                rel="noreferrer"
                className="rounded-md border border-subtle px-2.5 py-1 text-caption-md-medium text-secondary hover:bg-layer-1 hover:text-primary"
              >
                Open on GitHub
              </a>
            )}
            <Button variant="ghost" size="sm" stretch="auto" label="Close" onClick={onClose} />
          </div>
        </div>

        <div className="flex-1 overflow-y-auto p-5">
          {loading ? (
            <div className="py-12 text-center text-body-sm-regular text-tertiary">Loading diff...</div>
          ) : error ? (
            error.code === "code_access_required" ? (
              <div className="rounded-md border border-subtle bg-layer-1 p-4">
                <h3 className="text-body-sm-semibold text-primary">Code access permission required</h3>
                <p className="mt-1 text-body-xs-regular text-secondary">
                  {error.error ||
                    "Repository contents read permission (contents:read) is not enabled for this GitHub App installation."}
                </p>
                {prUrl && (
                  <a
                    href={`${prUrl}/files`}
                    target="_blank"
                    rel="noreferrer"
                    className="mt-3 inline-block text-caption-md-medium text-accent-primary hover:underline"
                  >
                    View diff on GitHub
                  </a>
                )}
              </div>
            ) : (
              <div className="flex items-center justify-between gap-3 rounded-md border border-danger-subtle bg-danger-subtle px-4 py-3 text-body-xs-regular text-danger-primary">
                <span>{error.error || "Could not load pull request diff."}</span>
                <Button
                  variant="ghost"
                  size="sm"
                  stretch="auto"
                  label="Retry"
                  onClick={() => void loadPage(1, false)}
                />
              </div>
            )
          ) : files.length === 0 ? (
            <div className="py-12 text-center text-body-sm-regular text-tertiary">
              No changed files found in this pull request.
            </div>
          ) : (
            <div className="flex flex-col gap-3">
              {files.map((file) => (
                <DiffFileCard key={file.filename} file={file} prUrl={prUrl} />
              ))}
              {data?.has_more && (
                <div className="flex justify-center pt-2">
                  <Button
                    variant="secondary"
                    size="sm"
                    stretch="auto"
                    loading={loadingMore}
                    label="Load more files"
                    onClick={() => void loadPage(page + 1, true)}
                  />
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
