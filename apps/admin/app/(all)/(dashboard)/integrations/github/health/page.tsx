/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useEffect, useState } from "react";
import useSWR from "swr";
import { Button } from "@makeplane/propel/components/button";
import { Skeleton } from "@plane/blocks/skeleton";
import { setToast } from "@plane/blocks/toast";
// components
import { PageWrapper } from "@/components/common/page-wrapper";
// local
import { GitHubAdminTabs } from "../tabs";
import type { Route } from "./+types/page";
import { DeliveriesTable } from "./deliveries-table";
import { GitHubHookDeliveriesSection, RateLimitsSection } from "./github-panel";
import { githubHealthService } from "./service";

function CounterCard(props: { label: string; value: number; tone?: "default" | "success" | "warning" | "danger" }) {
  const toneClass =
    props.tone === "success"
      ? "text-success-primary"
      : props.tone === "warning"
        ? "text-warning-primary"
        : props.tone === "danger"
          ? "text-danger-primary"
          : "text-primary";

  return (
    <div className="rounded-lg border border-subtle bg-layer-1 p-4">
      <div className="text-body-xs-regular text-tertiary">{props.label}</div>
      <div className={`mt-1 text-h4-semibold ${toneClass}`}>{props.value.toLocaleString()}</div>
    </div>
  );
}

function RetentionControls(props: { days: number; onUpdated: () => void }) {
  const { days, onUpdated } = props;
  const [draft, setDraft] = useState(String(days));
  const [saving, setSaving] = useState(false);
  const [pruning, setPruning] = useState(false);

  useEffect(() => {
    setDraft(String(days));
  }, [days]);

  const save = async () => {
    const parsed = Number(draft);
    if (!Number.isInteger(parsed) || parsed < 1 || parsed > 365) {
      setToast({ type: "error", title: "Retention must be between 1 and 365 days." });
      return;
    }
    setSaving(true);
    try {
      await githubHealthService.setRetentionDays(parsed);
      setToast({ type: "success", title: `Retention updated to ${parsed} days` });
      onUpdated();
    } catch (err) {
      setToast({ type: "error", title: "Couldn't save retention", message: (err as Error).message });
    } finally {
      setSaving(false);
    }
  };

  const prune = async () => {
    setPruning(true);
    try {
      const result = await githubHealthService.pruneDeliveries();
      setToast({
        type: "success",
        title: `Pruned ${result.deleted} ${result.deleted === 1 ? "delivery" : "deliveries"}`,
        message: `Kept the last ${result.retention_days} days plus all failed and dead rows.`,
      });
      onUpdated();
    } catch (err) {
      setToast({ type: "error", title: "Couldn't prune deliveries", message: (err as Error).message });
    } finally {
      setPruning(false);
    }
  };

  return (
    <div className="flex flex-wrap items-center justify-between gap-4 rounded-lg border border-subtle bg-layer-1 p-4">
      <div>
        <div className="text-body-sm-medium text-primary">Delivery retention</div>
        <div className="text-body-xs-regular text-tertiary">
          Processed and ignored deliveries older than this are pruned automatically. Failed and dead deliveries stay
          until replayed.
        </div>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <input
          type="number"
          min={1}
          max={365}
          aria-label="Retention days"
          className="w-24 rounded-md border border-subtle bg-surface-1 px-3 py-1.5 text-body-sm-regular text-primary focus:border-accent-strong focus:outline-none"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
        />
        <span className="text-body-xs-regular text-tertiary">days</span>
        <Button
          variant="secondary"
          size="sm"
          stretch="auto"
          loading={saving}
          disabled={draft === String(days)}
          label="Save"
          onClick={() => void save()}
        />
        <Button
          variant="secondary"
          size="sm"
          stretch="auto"
          loading={pruning}
          label="Prune now"
          onClick={() => void prune()}
        />
      </div>
    </div>
  );
}

function GitHubHealthPage(_props: Route.ComponentProps) {
  const { data: summary, error, mutate } = useSWR("GITHUB_HEALTH_SUMMARY", () => githubHealthService.summary());

  const refreshAll = () => void mutate();

  return (
    <PageWrapper
      header={{
        title: "GitHub Health",
        description:
          "Inspect webhook deliveries, replay failures, check GitHub delivery logs and monitor API rate limits.",
      }}
    >
      <GitHubAdminTabs active="health" />
      {error ? (
        <div className="text-body-sm-regular text-danger-primary">{(error as Error).message}</div>
      ) : !summary ? (
        <Skeleton className="space-y-6">
          <Skeleton.Item height="80px" width="100%" />
          <Skeleton.Item height="200px" width="100%" />
        </Skeleton>
      ) : (
        <div className="space-y-10">
          <section className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2 text-body-xs-regular text-tertiary">
              <span>Last 24 hours</span>
              <span>
                Last event: <strong className="font-medium text-primary">{summary.last_event || "None yet"}</strong>
                {summary.last_event_at ? ` · ${new Date(summary.last_event_at).toLocaleString()}` : ""}
              </span>
            </div>
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
              <CounterCard label="Processed" value={summary.last_24h.processed ?? 0} tone="success" />
              <CounterCard label="Ignored" value={summary.last_24h.ignored ?? 0} />
              <CounterCard
                label="In flight"
                value={(summary.last_24h.received ?? 0) + (summary.last_24h.processing ?? 0)}
              />
              <CounterCard label="Failed (retrying)" value={summary.last_24h.failed ?? 0} tone="warning" />
              <CounterCard label="Dead" value={summary.last_24h.dead ?? 0} tone="danger" />
            </div>
            <RetentionControls days={summary.retention_days} onUpdated={refreshAll} />
          </section>

          <DeliveriesTable summary={summary} onMutate={refreshAll} />
          <RateLimitsSection />
          <GitHubHookDeliveriesSection onRedelivered={refreshAll} />
        </div>
      )}
    </PageWrapper>
  );
}

export const meta: Route.MetaFunction = () => [{ title: "GitHub Health - God Mode" }];

export default GitHubHealthPage;
