/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useState } from "react";
import useSWR from "swr";
import { Button } from "@makeplane/propel/components/button";
import { setToast } from "@plane/blocks/toast";
import { cn } from "@plane/utils";
// local
import { inputClassName } from "../create-form";
import { githubHealthService } from "./service";
import type { TDeliveryStatus, THealthSummary, TWebhookDelivery, TWebhookDeliveryDetail } from "./service";

const STATUS_BADGE: Record<TDeliveryStatus, string> = {
  processed: "bg-success-subtle text-success-primary",
  ignored: "bg-layer-3 text-tertiary",
  received: "bg-layer-3 text-secondary",
  processing: "bg-accent-subtle text-accent-primary",
  failed: "bg-warning-subtle text-warning-primary",
  dead: "bg-danger-subtle text-danger-primary",
};

const selectClassName =
  "rounded-md border border-subtle bg-layer-2 px-3 py-2 text-body-sm-regular text-primary focus:border-accent-strong focus:outline-none";

function formatTime(value: string | null): string {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}

function DeliveryDetailDrawer(props: { deliveryId: string; onClose: () => void; onReplayed: () => void }) {
  const { deliveryId, onClose, onReplayed } = props;
  const { data, error, mutate } = useSWR<TWebhookDeliveryDetail>(`GITHUB_DELIVERY_DETAIL_${deliveryId}`, () =>
    githubHealthService.getDelivery(deliveryId)
  );
  const [replaying, setReplaying] = useState(false);

  const replay = async () => {
    setReplaying(true);
    try {
      await githubHealthService.replayDelivery(deliveryId);
      setToast({ type: "success", title: "Delivery queued for replay" });
      await mutate();
      onReplayed();
    } catch (err) {
      setToast({ type: "error", title: "Couldn't replay delivery", message: (err as Error).message });
    } finally {
      setReplaying(false);
    }
  };

  return (
    <div className="space-y-4 rounded-lg border border-subtle bg-layer-1 p-4">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-subtle pb-3">
        <div>
          <div className="text-h6-medium text-primary">Delivery detail</div>
          {data && (
            <div className="font-mono text-body-xs-regular text-tertiary">
              {data.delivery_id} · {data.event}
              {data.action ? `.${data.action}` : ""}
            </div>
          )}
        </div>
        <div className="flex items-center gap-2">
          {data?.can_replay && (
            <Button
              variant="secondary"
              size="sm"
              stretch="auto"
              loading={replaying}
              label="Replay"
              onClick={() => void replay()}
            />
          )}
          <Button variant="ghost" size="sm" stretch="auto" label="Close" onClick={onClose} />
        </div>
      </div>

      {error ? (
        <div className="text-body-sm-regular text-danger-primary">{(error as Error).message}</div>
      ) : !data ? (
        <div className="h-24 animate-pulse rounded bg-layer-2" />
      ) : (
        <div className="space-y-4">
          <div className="grid grid-cols-1 gap-3 text-body-xs-regular sm:grid-cols-3">
            <div>
              <span className="text-tertiary">Status: </span>
              <span className={cn("inline-block rounded px-1.5 py-0.5 font-medium", STATUS_BADGE[data.status])}>
                {data.status}
              </span>
            </div>
            <div>
              <span className="text-tertiary">Attempts: </span>
              <span className="text-primary">{data.attempts}</span>
            </div>
            <div>
              <span className="text-tertiary">Installation: </span>
              <span className="text-primary">{data.account_login || data.external_installation_id || "—"}</span>
            </div>
            <div>
              <span className="text-tertiary">Received: </span>
              <span className="text-primary">{formatTime(data.created_at)}</span>
            </div>
            <div>
              <span className="text-tertiary">Processed: </span>
              <span className="text-primary">{formatTime(data.processed_at)}</span>
            </div>
            <div>
              <span className="text-tertiary">Host: </span>
              <span className="text-primary">{data.host}</span>
            </div>
          </div>

          {data.last_error && (
            <div className="rounded-md border border-danger-subtle bg-danger-subtle p-3">
              <div className="text-body-xs-medium text-danger-primary">Last error</div>
              <pre className="font-mono mt-1 text-body-xs-regular break-all whitespace-pre-wrap text-danger-primary">
                {data.last_error}
              </pre>
            </div>
          )}

          {Object.keys(data.summary).length > 0 && (
            <div className="space-y-1 rounded-md border border-subtle bg-layer-2 p-3 text-body-xs-regular">
              <div className="text-body-xs-medium text-primary">Payload summary</div>
              {data.summary.repository && (
                <div>
                  <span className="text-tertiary">Repository: </span>
                  <span className="text-primary">{data.summary.repository}</span>
                </div>
              )}
              {data.summary.sender && (
                <div>
                  <span className="text-tertiary">Sender: </span>
                  <span className="text-primary">{data.summary.sender}</span>
                </div>
              )}
              {data.summary.pull_request && (
                <div>
                  <span className="text-tertiary">Pull request: </span>
                  {data.summary.pull_request.url ? (
                    <a
                      href={data.summary.pull_request.url}
                      target="_blank"
                      rel="noreferrer"
                      className="text-accent-primary hover:underline"
                    >
                      #{data.summary.pull_request.number} {data.summary.pull_request.title}
                    </a>
                  ) : (
                    <span className="text-primary">
                      #{data.summary.pull_request.number} {data.summary.pull_request.title}
                    </span>
                  )}
                </div>
              )}
              {data.summary.issue && (
                <div>
                  <span className="text-tertiary">Issue: </span>
                  {data.summary.issue.url ? (
                    <a
                      href={data.summary.issue.url}
                      target="_blank"
                      rel="noreferrer"
                      className="text-accent-primary hover:underline"
                    >
                      #{data.summary.issue.number} {data.summary.issue.title}
                    </a>
                  ) : (
                    <span className="text-primary">
                      #{data.summary.issue.number} {data.summary.issue.title}
                    </span>
                  )}
                </div>
              )}
              {data.summary.ref && (
                <div>
                  <span className="text-tertiary">Ref: </span>
                  <span className="font-mono text-primary">{data.summary.ref}</span>
                </div>
              )}
              {typeof data.summary.commits === "number" && (
                <div>
                  <span className="text-tertiary">Commits: </span>
                  <span className="text-primary">{data.summary.commits}</span>
                </div>
              )}
            </div>
          )}

          <div>
            <div className="mb-1 flex items-center justify-between text-body-xs-medium text-primary">
              <span>Payload</span>
              {data.payload_truncated && <span className="text-body-xs-regular text-tertiary">Truncated to 20 KB</span>}
            </div>
            <pre className="font-mono max-h-80 overflow-auto rounded-md border border-subtle bg-layer-2 p-3 text-body-xs-regular text-primary">
              {data.payload}
            </pre>
          </div>
        </div>
      )}
    </div>
  );
}

export function DeliveriesTable(props: { summary: THealthSummary; onMutate: () => void }) {
  const { summary, onMutate } = props;
  const [status, setStatus] = useState("");
  const [event, setEvent] = useState("");
  const [installation, setInstallation] = useState("");
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [replayingId, setReplayingId] = useState<string | null>(null);
  const [bulkBusy, setBulkBusy] = useState(false);

  const key = `GITHUB_DELIVERIES_${status}_${event}_${installation}_${search}_${page}`;
  const { data, error, mutate, isValidating } = useSWR(key, () =>
    githubHealthService.listDeliveries({
      status: status || undefined,
      event: event || undefined,
      installation: installation || undefined,
      search: search.trim() || undefined,
      page,
      per_page: 25,
    })
  );

  const failedAndDeadCount = (summary.totals.failed ?? 0) + (summary.totals.dead ?? 0);

  const replayOne = async (row: TWebhookDelivery) => {
    setReplayingId(row.id);
    try {
      await githubHealthService.replayDelivery(row.id);
      setToast({ type: "success", title: "Delivery queued for replay" });
      await mutate();
      onMutate();
    } catch (err) {
      setToast({ type: "error", title: "Couldn't replay", message: (err as Error).message });
    } finally {
      setReplayingId(null);
    }
  };

  const replayFailedAndDead = async () => {
    if (!window.confirm(`Replay all failed and dead deliveries (${failedAndDeadCount} total, up to 500 at a time)?`))
      return;
    setBulkBusy(true);
    try {
      const result = await githubHealthService.bulkReplay(["failed", "dead"]);
      setToast({
        type: "success",
        title: `Queued ${result.replayed} ${result.replayed === 1 ? "delivery" : "deliveries"} for replay`,
      });
      await mutate();
      onMutate();
    } catch (err) {
      setToast({ type: "error", title: "Bulk replay failed", message: (err as Error).message });
    } finally {
      setBulkBusy(false);
    }
  };

  const updateFilter = (setter: (value: string) => void) => (value: string) => {
    setter(value);
    setPage(1);
  };

  return (
    <section className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h4 className="text-h6-medium text-primary">Webhook deliveries</h4>
          <p className="text-body-sm-regular text-tertiary">
            Events received by Plane from the GitHub App. Inspect payloads or replay failed deliveries.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button
            variant="secondary"
            size="sm"
            stretch="auto"
            loading={isValidating}
            label="Refresh"
            onClick={() => {
              void mutate();
              onMutate();
            }}
          />
          <Button
            variant="primary"
            size="sm"
            stretch="auto"
            loading={bulkBusy}
            disabled={failedAndDeadCount === 0}
            label={`Replay failed & dead (${failedAndDeadCount})`}
            onClick={() => void replayFailedAndDead()}
          />
        </div>
      </div>

      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <select
          aria-label="Filter by status"
          className={selectClassName}
          value={status}
          onChange={(e) => updateFilter(setStatus)(e.target.value)}
        >
          <option value="">All statuses</option>
          <option value="failed,dead">Failed & dead</option>
          <option value="processed">Processed</option>
          <option value="ignored">Ignored</option>
          <option value="failed">Failed</option>
          <option value="dead">Dead</option>
          <option value="received">Received</option>
          <option value="processing">Processing</option>
        </select>

        <select
          aria-label="Filter by event"
          className={selectClassName}
          value={event}
          onChange={(e) => updateFilter(setEvent)(e.target.value)}
        >
          <option value="">All events</option>
          {summary.events.map((name) => (
            <option key={name} value={name}>
              {name}
            </option>
          ))}
        </select>

        <select
          aria-label="Filter by installation"
          className={selectClassName}
          value={installation}
          onChange={(e) => updateFilter(setInstallation)(e.target.value)}
        >
          <option value="">All installations</option>
          {summary.installations.map((inst) => (
            <option key={inst.external_installation_id} value={String(inst.external_installation_id)}>
              {inst.account_login} ({inst.workspace})
            </option>
          ))}
        </select>

        <input
          aria-label="Search deliveries"
          className={inputClassName}
          placeholder="Search delivery ID or error"
          value={search}
          onChange={(e) => updateFilter(setSearch)(e.target.value)}
        />
      </div>

      {selectedId && (
        <DeliveryDetailDrawer
          deliveryId={selectedId}
          onClose={() => setSelectedId(null)}
          onReplayed={() => {
            void mutate();
            onMutate();
          }}
        />
      )}

      {error ? (
        <div className="text-body-sm-regular text-danger-primary">{(error as Error).message}</div>
      ) : !data ? (
        <div className="h-40 animate-pulse rounded-lg bg-layer-1" />
      ) : data.results.length === 0 ? (
        <div className="rounded-lg border border-dashed border-subtle p-6 text-center text-body-sm-regular text-tertiary">
          No webhook deliveries match these filters.
        </div>
      ) : (
        <div className="overflow-x-auto rounded-lg border border-subtle">
          <table className="w-full text-left text-body-xs-regular">
            <thead className="border-b border-subtle bg-layer-1 text-tertiary">
              <tr>
                <th className="px-3 py-2 font-medium">Status</th>
                <th className="px-3 py-2 font-medium">Event</th>
                <th className="px-3 py-2 font-medium">Installation</th>
                <th className="px-3 py-2 font-medium">Attempts</th>
                <th className="px-3 py-2 font-medium">Received</th>
                <th className="px-3 py-2 font-medium">Error</th>
                <th className="px-3 py-2 text-right font-medium">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-subtle">
              {data.results.map((row) => (
                <tr key={row.id} className={cn("hover:bg-layer-1", selectedId === row.id && "bg-layer-1")}>
                  <td className="px-3 py-2">
                    <span className={cn("inline-block rounded px-1.5 py-0.5 font-medium", STATUS_BADGE[row.status])}>
                      {row.status}
                    </span>
                  </td>
                  <td className="font-mono px-3 py-2 text-primary">
                    {row.event}
                    {row.action ? `.${row.action}` : ""}
                  </td>
                  <td className="px-3 py-2 text-secondary">
                    {row.account_login || row.external_installation_id || "—"}
                  </td>
                  <td className="px-3 py-2 text-secondary">{row.attempts}</td>
                  <td className="px-3 py-2 whitespace-nowrap text-tertiary">{formatTime(row.created_at)}</td>
                  <td className="font-mono max-w-xs truncate px-3 py-2 text-danger-primary" title={row.last_error}>
                    {row.last_error || "—"}
                  </td>
                  <td className="px-3 py-2 text-right whitespace-nowrap">
                    <div className="inline-flex items-center gap-2">
                      <button
                        type="button"
                        className="text-body-xs-medium text-accent-primary hover:underline"
                        onClick={() => setSelectedId(selectedId === row.id ? null : row.id)}
                      >
                        {selectedId === row.id ? "Hide" : "Inspect"}
                      </button>
                      {row.can_replay && (
                        <button
                          type="button"
                          disabled={replayingId === row.id}
                          className="text-body-xs-medium text-primary hover:underline disabled:opacity-50"
                          onClick={() => void replayOne(row)}
                        >
                          {replayingId === row.id ? "Replaying…" : "Replay"}
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {data && data.total_pages > 1 && (
        <div className="flex items-center justify-between text-body-xs-regular text-tertiary">
          <span>
            Page {data.page} of {data.total_pages} ({data.count} deliveries)
          </span>
          <div className="flex items-center gap-2">
            <Button
              variant="secondary"
              size="sm"
              stretch="auto"
              disabled={page <= 1}
              label="Previous"
              onClick={() => setPage((value) => Math.max(1, value - 1))}
            />
            <Button
              variant="secondary"
              size="sm"
              stretch="auto"
              disabled={page >= data.total_pages}
              label="Next"
              onClick={() => setPage((value) => Math.min(data.total_pages, value + 1))}
            />
          </div>
        </div>
      )}
    </section>
  );
}
