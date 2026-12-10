/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useState } from "react";
import useSWR from "swr";
import { Button } from "@makeplane/propel/components/button";
import { setToast } from "@plane/blocks/toast";
// services
import { githubIntegrationService } from "@/services/integrations/github-integration.service";
// local
import type { TSyncError } from "./types";

const inputClassName =
  "w-full rounded-md border border-subtle bg-layer-2 px-3 py-1.5 text-body-sm-regular text-primary placeholder:text-placeholder focus:border-accent-strong focus:outline-none";

function formatTime(value: string | null): string {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}

export function GitHubSyncErrors({ workspaceSlug }: { workspaceSlug: string }) {
  const { data, error, mutate, isValidating } = useSWR<TSyncError[]>(`GITHUB_SYNC_ERRORS_${workspaceSlug}`, () =>
    githubIntegrationService.listSyncErrors(workspaceSlug)
  );
  const [busyId, setBusyId] = useState<string | null>(null);
  const [retryingAll, setRetryingAll] = useState(false);

  const retryOne = async (record: TSyncError) => {
    setBusyId(record.id);
    try {
      await githubIntegrationService.retrySyncError(workspaceSlug, record.id);
      setToast({ type: "success", title: "Sync queued for retry" });
      await mutate();
    } catch (err) {
      setToast({ type: "error", title: "Couldn't retry sync", message: (err as { error?: string })?.error });
    } finally {
      setBusyId(null);
    }
  };

  const dismissOne = async (record: TSyncError) => {
    setBusyId(record.id);
    try {
      await githubIntegrationService.dismissSyncError(workspaceSlug, record.id);
      setToast({ type: "success", title: "Sync error dismissed" });
      await mutate();
    } catch (err) {
      setToast({ type: "error", title: "Couldn't dismiss error", message: (err as { error?: string })?.error });
    } finally {
      setBusyId(null);
    }
  };

  const retryAll = async () => {
    setRetryingAll(true);
    try {
      const result = await githubIntegrationService.retryAllSyncErrors(workspaceSlug);
      setToast({
        type: "success",
        title: `Queued ${result.retried} ${result.retried === 1 ? "sync" : "syncs"} for retry`,
      });
      await mutate();
    } catch (err) {
      setToast({ type: "error", title: "Couldn't retry sync errors", message: (err as { error?: string })?.error });
    } finally {
      setRetryingAll(false);
    }
  };

  const items = data ?? [];

  return (
    <section className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h4 className="text-h6-medium text-primary">Sync errors</h4>
          <p className="text-body-sm-regular text-tertiary">
            Work items and comments whose last sync to GitHub failed. Retry after fixing the cause, or dismiss.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button
            variant="secondary"
            size="sm"
            stretch="auto"
            loading={isValidating}
            label="Refresh"
            onClick={() => void mutate()}
          />
          {items.length > 0 && (
            <Button
              variant="primary"
              size="sm"
              stretch="auto"
              loading={retryingAll}
              label={`Retry all (${items.length})`}
              onClick={() => void retryAll()}
            />
          )}
        </div>
      </div>

      {error ? (
        <div className="text-body-sm-regular text-danger-primary">Couldn't load sync errors.</div>
      ) : !data ? (
        <div className="h-20 animate-pulse rounded-lg bg-layer-1" />
      ) : items.length === 0 ? (
        <div className="rounded-lg border border-subtle bg-layer-1 px-4 py-3 text-body-sm-regular text-tertiary">
          No sync errors.
        </div>
      ) : (
        <ul className="divide-y divide-subtle rounded-lg border border-subtle bg-layer-1">
          {items.map((record) => (
            <li key={record.id} className="flex flex-wrap items-start justify-between gap-4 p-4">
              <div className="min-w-0 flex-1 space-y-1">
                <div className="flex flex-wrap items-center gap-2 text-body-sm-medium text-primary">
                  <span className="rounded bg-layer-3 px-1.5 py-0.5 text-body-xs-medium text-secondary capitalize">
                    {record.kind}
                  </span>
                  {record.issue && (
                    <span>
                      {record.issue.key} · {record.issue.name}
                    </span>
                  )}
                  {record.entity.url ? (
                    <a
                      href={record.entity.url}
                      target="_blank"
                      rel="noreferrer"
                      className="text-body-xs-medium text-accent-primary hover:underline"
                    >
                      {record.entity.repository}#{record.entity.number}
                    </a>
                  ) : (
                    <span className="text-body-xs-regular text-tertiary">
                      {record.entity.repository}
                      {record.entity.number ? `#${record.entity.number}` : ""}
                    </span>
                  )}
                </div>
                <div className="font-mono text-body-xs-regular break-all text-danger-primary">{record.error}</div>
                <div className="text-body-xs-regular text-tertiary">
                  Failed {formatTime(record.updated_at)}
                  {record.last_synced_at ? ` · Last synced ${formatTime(record.last_synced_at)}` : ""}
                </div>
              </div>
              <div className="flex shrink-0 items-center gap-2">
                <Button
                  variant="secondary"
                  size="sm"
                  stretch="auto"
                  loading={busyId === record.id}
                  label="Retry"
                  onClick={() => void retryOne(record)}
                />
                <Button
                  variant="ghost"
                  size="sm"
                  stretch="auto"
                  disabled={busyId === record.id}
                  label="Dismiss"
                  onClick={() => void dismissOne(record)}
                />
              </div>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export function GitHubWorkspaceReset(props: { workspaceSlug: string; onReset: () => void }) {
  const { workspaceSlug, onReset } = props;
  const [open, setOpen] = useState(false);
  const [confirmation, setConfirmation] = useState("");
  const [busy, setBusy] = useState(false);

  const reset = async () => {
    if (confirmation.trim() !== workspaceSlug) return;
    setBusy(true);
    try {
      const result = await githubIntegrationService.resetWorkspace(workspaceSlug, workspaceSlug);
      setToast({
        type: "success",
        title: "GitHub integration reset",
        message: `Removed ${result.links} links, ${result.entities} GitHub objects and ${result.sync_records} sync records.`,
      });
      setConfirmation("");
      setOpen(false);
      onReset();
    } catch (err) {
      setToast({ type: "error", title: "Couldn't reset integration", message: (err as { error?: string })?.error });
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="space-y-3 rounded-lg border border-danger-subtle bg-layer-1 p-4">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="max-w-2xl">
          <h4 className="text-h6-medium text-danger-primary">Reset GitHub integration</h4>
          <p className="mt-1 text-body-sm-regular text-tertiary">
            Removes all linked pull requests, branches, commits, tracked GitHub objects and sync records for this
            workspace. Connected GitHub organizations, repositories, mappings, automation rules and settings stay intact
            without uninstalling the App.
          </p>
        </div>
        {!open && (
          <Button variant="danger" size="sm" stretch="auto" label="Reset integration" onClick={() => setOpen(true)} />
        )}
      </div>

      {open && (
        <div className="space-y-3 border-t border-subtle pt-3">
          <label className="block space-y-1.5">
            <span className="text-body-xs-regular text-secondary">
              Type <strong className="font-mono text-primary">{workspaceSlug}</strong> to confirm resetting this
              workspace's GitHub data.
            </span>
            <input
              className={`${inputClassName} max-w-sm`}
              placeholder={workspaceSlug}
              value={confirmation}
              onChange={(e) => setConfirmation(e.target.value)}
            />
          </label>
          <div className="flex items-center gap-2">
            <Button
              variant="danger"
              size="sm"
              stretch="auto"
              loading={busy}
              disabled={confirmation.trim() !== workspaceSlug}
              label="Confirm reset"
              onClick={() => void reset()}
            />
            <Button
              variant="secondary"
              size="sm"
              stretch="auto"
              disabled={busy}
              label="Cancel"
              onClick={() => {
                setOpen(false);
                setConfirmation("");
              }}
            />
          </div>
        </div>
      )}
    </section>
  );
}
