/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useState } from "react";
import Link from "next/link";
import useSWR from "swr";
import {
  ClosedPrOutline,
  DraftPrOutline,
  GitMergeOutline,
  GitPullRequestOutline,
  RefreshOutline,
} from "@makeplane/propel/icons";
import { Tooltip } from "@makeplane/propel/components/tooltip";
import { calculateTimeAgo, calculateTimeAgoShort, cn } from "@plane/utils";
// services
import { githubIntegrationService } from "@/services/integrations/github-integration.service";
// local
import type { TAgentQueueItem, TAgentQueuePullRequest } from "./types";

const controlClassName =
  "h-8 min-w-0 rounded-md border border-subtle bg-layer-2 px-2.5 text-body-xs-regular text-primary pointer-coarse:text-[16px] focus:border-accent-strong focus:outline-none";

const STATE_GROUP_STYLE: Record<string, string> = {
  backlog: "bg-layer-2 text-tertiary",
  unstarted: "bg-layer-2 text-secondary",
  started: "bg-warning-subtle text-warning-primary",
  completed: "bg-success-subtle text-success-primary",
  cancelled: "bg-layer-2 text-tertiary",
  triage: "bg-layer-2 text-secondary",
};

const CHECK_DOT: Record<string, string> = {
  success: "bg-success-primary",
  failure: "bg-danger-primary",
  pending: "bg-warning-primary",
  neutral: "bg-layer-3",
};

function PrIcon({ pr }: { pr: TAgentQueuePullRequest }) {
  if (pr.state === "merged") return <GitMergeOutline className="size-3.5 shrink-0 text-accent-primary" />;
  if (pr.state === "closed") return <ClosedPrOutline className="size-3.5 shrink-0 text-danger-primary" />;
  if (pr.draft || pr.state === "draft") return <DraftPrOutline className="size-3.5 shrink-0 text-tertiary" />;
  return <GitPullRequestOutline className="size-3.5 shrink-0 text-success-primary" />;
}

function QueueRow({ item, workspaceSlug }: { item: TAgentQueueItem; workspaceSlug: string }) {
  const { work_item: workItem } = item;
  const group = workItem.state?.group ?? "backlog";
  return (
    <li className="flex flex-col gap-2 px-3 py-3 sm:px-4">
      <div className="flex min-w-0 items-start justify-between gap-3">
        <div className="min-w-0">
          <Link
            href={`/${workspaceSlug}/browse/${workItem.identifier}/`}
            className="line-clamp-2 text-body-sm-medium break-words text-primary hover:underline"
          >
            <span className="font-mono text-tertiary">{workItem.identifier}</span> {workItem.name}
          </Link>
          <div className="mt-1 flex min-w-0 items-center gap-1.5 overflow-hidden text-caption-sm-regular whitespace-nowrap text-tertiary">
            {workItem.state && (
              <span className={cn("shrink-0 rounded-sm px-1.5 py-px text-caption-sm-medium", STATE_GROUP_STYLE[group])}>
                {workItem.state.name}
              </span>
            )}
            <span
              className={cn(
                "shrink-0 rounded-sm px-1.5 py-px text-caption-sm-medium",
                item.agent ? "bg-accent-subtle text-accent-primary" : "border border-dashed border-subtle"
              )}
            >
              {item.agent ? item.agent.name : "Any agent"}
            </span>
            <span className="min-w-0 truncate">{item.reason === "label" ? "via label" : "assigned"}</span>
            <span className="shrink-0" title={calculateTimeAgo(item.assigned_at)}>
              · {calculateTimeAgoShort(item.assigned_at)}
            </span>
          </div>
        </div>
      </div>
      {item.pull_requests.length > 0 ? (
        <ul className="flex flex-col gap-1 pl-0 sm:pl-3">
          {item.pull_requests.map((pr) => (
            <li key={pr.link_id} className="flex min-w-0 items-center gap-2 text-caption-sm-regular text-secondary">
              <PrIcon pr={pr} />
              <a
                href={pr.url || undefined}
                target="_blank"
                rel="noreferrer"
                className="min-w-0 truncate hover:underline"
                title={pr.title}
              >
                <span className="font-mono">
                  {pr.repository?.split("/").pop()}#{pr.number}
                </span>{" "}
                {pr.title}
              </a>
              {pr.agent && (
                <span className="shrink-0 rounded-sm bg-accent-subtle px-1 text-caption-sm-medium text-accent-primary">
                  by {pr.agent.name}
                </span>
              )}
              {pr.checks && pr.checks.total > 0 && (
                <Tooltip
                  label={
                    pr.checks.failed
                      ? `${pr.checks.failed} of ${pr.checks.total} checks failing`
                      : `${pr.checks.total} checks ${pr.checks.state}`
                  }
                >
                  <span className={cn("inline-block size-2 shrink-0 rounded-full", CHECK_DOT[pr.checks.state])} />
                </Tooltip>
              )}
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-caption-sm-regular text-tertiary sm:pl-3">No pull request yet.</p>
      )}
    </li>
  );
}

/** Work items queued for coding agents in a project, with their pull requests (AGENT_PLAN D4). */
export function ProjectAgentQueueView({ workspaceSlug, projectId }: { workspaceSlug: string; projectId: string }) {
  const [agentId, setAgentId] = useState("");
  const [includeClosed, setIncludeClosed] = useState(false);
  const { data, error, isValidating, mutate } = useSWR(
    ["GITHUB_AGENT_QUEUE", workspaceSlug, projectId, agentId, includeClosed ? "1" : "0"],
    () =>
      githubIntegrationService.getAgentQueue(workspaceSlug, {
        project_id: projectId,
        agent_id: agentId || undefined,
        include_closed: includeClosed,
      }),
    { keepPreviousData: true, revalidateOnFocus: true }
  );

  if (error) {
    return (
      <p className="text-body-sm-regular text-danger-primary">
        Couldn&apos;t load the agent queue. Only workspace members with access to this project can see it.
      </p>
    );
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <select
          aria-label="Filter by agent"
          className={cn(controlClassName, "flex-1 sm:flex-none")}
          value={agentId}
          onChange={(event) => setAgentId(event.target.value)}
        >
          <option value="">All agents</option>
          {(data?.agents ?? []).map((agent) => (
            <option key={agent.id} value={agent.id}>
              {agent.name}
            </option>
          ))}
        </select>
        <label className="flex h-8 cursor-pointer items-center gap-2 px-1 text-body-xs-regular text-secondary pointer-coarse:h-10">
          <input
            type="checkbox"
            className="size-4"
            checked={includeClosed}
            onChange={(event) => setIncludeClosed(event.target.checked)}
          />
          Show done
        </label>
        <button
          type="button"
          aria-label="Refresh agent queue"
          onClick={() => void mutate()}
          className="ml-auto inline-flex size-8 shrink-0 items-center justify-center rounded-md border border-subtle bg-layer-1 text-secondary hover:text-primary"
        >
          <RefreshOutline className={cn("size-3.5", isValidating && "animate-spin")} />
        </button>
      </div>

      {!data ? (
        <div className="h-32 animate-pulse rounded-lg bg-layer-1" />
      ) : data.items.length === 0 ? (
        <div className="rounded-lg border border-subtle bg-layer-1/50 px-6 py-10 text-center">
          <div className="text-body-md-medium text-primary">Nothing queued for agents</div>
          <p className="mt-1 text-body-sm-regular text-tertiary">
            {data.agents.length === 0
              ? "Register an agent in workspace settings → Integrations → GitHub → Agents, then assign it work items."
              : "Assign a work item to an agent, or add the agent:ready label, to queue it here."}
          </p>
        </div>
      ) : (
        <ul className="divide-y divide-subtle rounded-lg border border-subtle bg-surface-1">
          {data.items.map((item) => (
            <QueueRow key={item.assignment_id} item={item} workspaceSlug={workspaceSlug} />
          ))}
        </ul>
      )}
    </div>
  );
}
