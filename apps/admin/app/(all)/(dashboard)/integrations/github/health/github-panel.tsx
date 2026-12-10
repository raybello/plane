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
import { githubHealthService } from "./service";
import type { TGitHubHookDelivery, TRateLimitResource } from "./service";

function formatReset(epochSeconds: number): string {
  if (!epochSeconds) return "—";
  return new Date(epochSeconds * 1000).toLocaleTimeString();
}

function RateLimitBar({ label, resource }: { label: string; resource: TRateLimitResource }) {
  const pct = resource.limit > 0 ? Math.min(100, Math.round((resource.remaining / resource.limit) * 100)) : 0;
  const low = pct < 20;
  return (
    <div className="space-y-1">
      <div className="flex items-center justify-between text-body-xs-regular">
        <span className="text-secondary capitalize">{label}</span>
        <span className={cn("font-mono", low ? "text-danger-primary" : "text-primary")}>
          {resource.remaining.toLocaleString()} / {resource.limit.toLocaleString()}
          <span className="ml-1.5 text-tertiary">resets {formatReset(resource.reset)}</span>
        </span>
      </div>
      <div className="h-1.5 w-full overflow-hidden rounded-full bg-layer-3">
        <div
          className={cn("h-full rounded-full", low ? "bg-danger-primary" : "bg-accent-primary")}
          style={{ width: `${pct}%` }}
        />
      </div>
    </div>
  );
}

export function RateLimitsSection() {
  const { data, error, mutate, isValidating } = useSWR("GITHUB_RATE_LIMITS", () => githubHealthService.rateLimits());

  return (
    <section className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h4 className="text-h6-medium text-primary">GitHub API rate limits</h4>
          <p className="text-body-sm-regular text-tertiary">
            Remaining hourly budget per installation (queried live from GitHub).
          </p>
        </div>
        <Button
          variant="secondary"
          size="sm"
          stretch="auto"
          loading={isValidating}
          label="Refresh"
          onClick={() => void mutate()}
        />
      </div>

      {error ? (
        <div className="text-body-sm-regular text-danger-primary">{(error as Error).message}</div>
      ) : !data ? (
        <div className="h-24 animate-pulse rounded-lg bg-layer-1" />
      ) : data.installations.length === 0 ? (
        <div className="rounded-lg border border-dashed border-subtle p-6 text-center text-body-sm-regular text-tertiary">
          No GitHub installations connected yet.
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          {data.installations.map((inst) => (
            <div
              key={inst.external_installation_id}
              className="space-y-3 rounded-lg border border-subtle bg-layer-1 p-4"
            >
              <div className="flex items-center justify-between gap-2">
                <div>
                  <div className="text-body-sm-medium text-primary">{inst.account_login}</div>
                  <div className="text-body-xs-regular text-tertiary">
                    Workspace: {inst.workspace} · ID {inst.external_installation_id}
                  </div>
                </div>
                {inst.suspended && (
                  <span className="rounded bg-danger-subtle px-2 py-0.5 text-body-xs-medium text-danger-primary">
                    Suspended
                  </span>
                )}
              </div>
              {inst.error ? (
                <div className="text-body-xs-regular text-danger-primary">{inst.error}</div>
              ) : inst.suspended ? (
                <div className="text-body-xs-regular text-tertiary">
                  Rate limits aren't fetched while the installation is suspended.
                </div>
              ) : (
                <div className="space-y-2.5">
                  {(["core", "search", "graphql"] as const).map((name) =>
                    inst.resources[name] ? (
                      <RateLimitBar key={name} label={name} resource={inst.resources[name]} />
                    ) : null
                  )}
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </section>
  );
}

export function GitHubHookDeliveriesSection({ onRedelivered }: { onRedelivered: () => void }) {
  const [cursor, setCursor] = useState<string | null>(null);
  const [redeliveringId, setRedeliveringId] = useState<number | null>(null);
  const [testing, setTesting] = useState(false);

  const { data, error, mutate, isValidating } = useSWR(`GITHUB_HOOK_DELIVERIES_${cursor ?? "first"}`, () =>
    githubHealthService.listGitHubDeliveries(cursor, 25)
  );

  const redeliver = async (row: TGitHubHookDelivery) => {
    setRedeliveringId(row.id);
    try {
      await githubHealthService.redeliverFromGitHub(row.id);
      setToast({
        type: "success",
        title: "Redelivery requested from GitHub",
        message: `Delivery #${row.id} (${row.event})`,
      });
      onRedelivered();
    } catch (err) {
      setToast({ type: "error", title: "Redelivery failed", message: (err as Error).message });
    } finally {
      setRedeliveringId(null);
    }
  };

  const sendTest = async () => {
    setTesting(true);
    try {
      const result = await githubHealthService.sendTestDelivery();
      setToast({
        type: "success",
        title: "Test delivery requested",
        message: `GitHub is resending ${result.redelivered.event} (#${result.redelivered.id}).`,
      });
      await mutate();
      onRedelivered();
    } catch (err) {
      setToast({ type: "error", title: "Couldn't send test delivery", message: (err as Error).message });
    } finally {
      setTesting(false);
    }
  };

  return (
    <section className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 flex-1">
          <h4 className="text-h6-medium text-primary">GitHub webhook log</h4>
          <p className="text-body-sm-regular text-tertiary">
            GitHub's own delivery log for the App webhook. Use this to spot or redeliver events that never reached
            Plane.
          </p>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <Button
            variant="secondary"
            size="sm"
            stretch="auto"
            loading={testing}
            label="Send test delivery"
            onClick={() => void sendTest()}
          />
          <Button
            variant="secondary"
            size="sm"
            stretch="auto"
            loading={isValidating}
            label="Refresh"
            onClick={() => void mutate()}
          />
        </div>
      </div>

      {error ? (
        <div className="text-body-sm-regular text-danger-primary">{(error as Error).message}</div>
      ) : !data ? (
        <div className="h-32 animate-pulse rounded-lg bg-layer-1" />
      ) : data.results.length === 0 ? (
        <div className="rounded-lg border border-dashed border-subtle p-6 text-center text-body-sm-regular text-tertiary">
          GitHub has no webhook deliveries recorded yet.
        </div>
      ) : (
        <div className="overflow-x-auto rounded-lg border border-subtle">
          <table className="w-full text-left text-body-xs-regular">
            <thead className="border-b border-subtle bg-layer-1 text-tertiary">
              <tr>
                <th className="px-3 py-2 font-medium">HTTP</th>
                <th className="px-3 py-2 font-medium">Event</th>
                <th className="px-3 py-2 font-medium">Plane</th>
                <th className="px-3 py-2 font-medium">Delivered</th>
                <th className="px-3 py-2 font-medium">Duration</th>
                <th className="px-3 py-2 text-right font-medium">Action</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-subtle">
              {data.results.map((row) => {
                const ok = row.status_code >= 200 && row.status_code < 300;
                return (
                  <tr key={row.id} className="hover:bg-layer-1">
                    <td className="px-3 py-2">
                      <span
                        className={cn(
                          "font-mono inline-block rounded px-1.5 py-0.5 font-medium",
                          ok ? "bg-success-subtle text-success-primary" : "bg-danger-subtle text-danger-primary"
                        )}
                      >
                        {row.status_code}
                      </span>
                      {row.redelivery && <span className="ml-1.5 text-tertiary">redelivery</span>}
                    </td>
                    <td className="font-mono px-3 py-2 text-primary">
                      {row.event}
                      {row.action ? `.${row.action}` : ""}
                    </td>
                    <td className="px-3 py-2">
                      {row.stored ? (
                        <span className="text-success-primary">Stored</span>
                      ) : (
                        <span className="text-warning-primary">Not stored</span>
                      )}
                    </td>
                    <td className="px-3 py-2 whitespace-nowrap text-tertiary">
                      {row.delivered_at ? new Date(row.delivered_at).toLocaleString() : "—"}
                    </td>
                    <td className="px-3 py-2 text-tertiary">
                      {typeof row.duration === "number" ? `${row.duration.toFixed(2)}s` : "—"}
                    </td>
                    <td className="px-3 py-2 text-right whitespace-nowrap">
                      <button
                        type="button"
                        disabled={redeliveringId === row.id}
                        className="text-body-xs-medium text-accent-primary hover:underline disabled:opacity-50"
                        onClick={() => void redeliver(row)}
                      >
                        {redeliveringId === row.id ? "Sending…" : "Redeliver"}
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {(cursor || data?.next_cursor) && (
        <div className="flex items-center justify-end gap-2">
          {cursor && (
            <Button variant="secondary" size="sm" stretch="auto" label="First page" onClick={() => setCursor(null)} />
          )}
          {data?.next_cursor && (
            <Button
              variant="secondary"
              size="sm"
              stretch="auto"
              label="Next page"
              onClick={() => setCursor(data.next_cursor)}
            />
          )}
        </div>
      )}
    </section>
  );
}
