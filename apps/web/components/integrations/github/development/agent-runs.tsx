/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useState } from "react";
import useSWR from "swr";
import { RefreshOutline } from "@makeplane/propel/icons";
import { Tooltip } from "@makeplane/propel/components/tooltip";
import { setToast } from "@plane/blocks/toast";
import { calculateTimeAgo, calculateTimeAgoShort, cn } from "@plane/utils";
// services
import { githubIntegrationService } from "@/services/integrations/github-integration.service";

const STATUS_STYLE: Record<string, string> = {
  delivered: "text-success-primary",
  failed: "text-warning-primary",
  dead: "text-danger-primary",
  skipped: "text-tertiary",
  queued: "text-secondary",
  sending: "text-secondary",
};

/**
 * Agent runs for a work item (AGENT_PLAN F3): how many automatic runs went out per PR against the loop-guard cap,
 * whether the item is waiting for a person, and a button to re-run the agent by hand.
 */
export function DevelopmentAgentRuns(props: { workspaceSlug: string; issueId: string; canEdit: boolean }) {
  const { workspaceSlug, issueId, canEdit } = props;
  const { data, mutate } = useSWR(
    `GITHUB_AGENT_RUNS_${issueId}`,
    () => githubIntegrationService.getAgentRuns(workspaceSlug, issueId),
    { revalidateOnFocus: true, shouldRetryOnError: false }
  );
  const [busy, setBusy] = useState(false);

  if (!data || (!data.settings.enabled && data.recent_dispatches.length === 0)) return null;

  const last = data.recent_dispatches[0];
  const rerun = async () => {
    setBusy(true);
    try {
      const result = await githubIntegrationService.rerunAgent(workspaceSlug, issueId);
      setToast({
        type: "success",
        title: "Agent re-run queued",
        message: `${result.dispatches.length} trigger(s) will be sent.`,
      });
      void mutate();
    } catch (err) {
      setToast({ type: "error", title: "Couldn't re-run the agent", message: (err as { error?: string })?.error });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex flex-col gap-1.5 rounded-lg border border-subtle bg-layer-1 px-2.5 py-2">
      <div className="flex items-center justify-between gap-2">
        <span className="text-caption-md-medium text-primary">Agent runs</span>
        {data.needs_human && (
          <span className="rounded-sm bg-warning-subtle px-1.5 py-px text-caption-sm-medium text-warning-primary">
            Needs a person
          </span>
        )}
      </div>
      {data.counters.length > 0 ? (
        <ul className="flex flex-col gap-0.5">
          {data.counters.map((counter) => (
            <li key={counter.scope} className="flex min-w-0 items-center gap-1.5 text-caption-sm-regular text-tertiary">
              <span className="font-mono min-w-0 truncate">
                {counter.pull_request
                  ? `${counter.pull_request.repository?.split("/").pop() ?? ""}#${counter.pull_request.number}`
                  : "Work item"}
              </span>
              <span className={cn("shrink-0", counter.capped_at ? "text-danger-primary" : "text-secondary")}>
                {counter.attempts}/{counter.max} automatic
              </span>
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-caption-sm-regular text-tertiary">No automatic runs yet.</p>
      )}
      {last && (
        <div className="flex min-w-0 items-center gap-1.5 overflow-hidden text-caption-sm-regular whitespace-nowrap text-tertiary">
          <span>Last:</span>
          <span className={cn("shrink-0", STATUS_STYLE[last.status])}>{last.status}</span>
          <span className="min-w-0 truncate">{last.subscription.name}</span>
          <span className="shrink-0" title={calculateTimeAgo(last.created_at)}>
            · {calculateTimeAgoShort(last.created_at)}
          </span>
        </div>
      )}
      {canEdit && data.settings.enabled && (
        <Tooltip label="Send this work item's triggers again and reset the loop guard">
          <button
            type="button"
            disabled={busy}
            onClick={() => void rerun()}
            className="mt-0.5 inline-flex items-center gap-1.5 self-start rounded-md border border-dashed border-subtle px-2 py-1 text-caption-md-medium text-tertiary transition-colors hover:border-strong hover:bg-layer-2 hover:text-primary disabled:opacity-50 pointer-coarse:py-1.5"
          >
            <RefreshOutline className={cn("size-3.5", busy && "animate-spin")} />
            Re-run agent
          </button>
        </Tooltip>
      )}
    </div>
  );
}
