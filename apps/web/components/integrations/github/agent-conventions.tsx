/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useState } from "react";
import useSWR from "swr";
import { setToast } from "@plane/blocks/toast";
import { cn, copyTextToClipboard } from "@plane/utils";
// services
import { githubIntegrationService } from "@/services/integrations/github-integration.service";
// local
import type { TAgentConventions, TAgentConventionsRepository } from "./types";

const selectClassName =
  "min-w-0 max-w-full rounded-md border border-subtle bg-layer-2 px-3 py-1.5 text-body-sm-regular text-primary focus:border-accent-strong focus:outline-none";
const linkButtonClassName =
  "inline-flex min-h-8 items-center text-body-xs-medium text-accent-primary hover:underline disabled:opacity-50";

const STATE_LABELS: Record<string, string> = {
  opened: "Pull request opened",
  updated: "Pull request updated",
  unchanged: "Pull request up to date",
  up_to_date: "AGENTS.md is up to date",
  error: "Sync failed",
};

function needsPolling(data?: TAgentConventions) {
  return Boolean(data?.repositories.some((repo) => repo.enabled && !repo.status));
}

export function GitHubAgentConventions({ workspaceSlug }: { workspaceSlug: string }) {
  const [repository, setRepository] = useState("");
  const { data, error, mutate } = useSWR(
    `GITHUB_AGENT_CONVENTIONS_${workspaceSlug}_${repository}`,
    () => githubIntegrationService.getAgentConventions(workspaceSlug, repository || undefined),
    { refreshInterval: (latest) => (needsPolling(latest) ? 5000 : 0) }
  );

  if (error)
    return <div className="text-body-sm-regular text-danger-primary">Couldn't load the agent conventions.</div>;
  if (!data) return <div className="h-40 animate-pulse rounded-lg bg-layer-1" />;

  const copy = () =>
    void copyTextToClipboard(data.markdown)
      .then(() => setToast({ type: "success", title: "Copied", message: "Paste it into AGENTS.md or CLAUDE.md." }))
      .catch(() => setToast({ type: "error", title: "Couldn't copy" }));

  const toggle = async (repo: TAgentConventionsRepository, enabled: boolean) => {
    try {
      const updated = await githubIntegrationService.setAgentConventionsSync(workspaceSlug, repo.id, enabled);
      await mutate(
        { ...data, repositories: data.repositories.map((item) => (item.id === repo.id ? updated : item)) },
        { revalidate: false }
      );
      if (enabled) setToast({ type: "success", title: "Opening a pull request on GitHub", message: repo.full_name });
    } catch (err) {
      setToast({ type: "error", title: "Couldn't save", message: (err as { error?: string })?.error });
    }
  };

  const syncNow = async (repo: TAgentConventionsRepository) => {
    try {
      await githubIntegrationService.syncAgentConventions(workspaceSlug, repo.id);
      setToast({ type: "success", title: "Updating AGENTS.md on GitHub", message: repo.full_name });
    } catch (err) {
      setToast({ type: "error", title: "Couldn't sync", message: (err as { error?: string })?.error });
    }
  };

  return (
    <div className="space-y-10">
      <section className="space-y-4">
        <div>
          <h4 className="text-h6-medium text-primary">Agent conventions</h4>
          <p className="text-body-sm-regular text-tertiary">
            What coding agents (Claude Code, Codex, Cursor…) need to know to link their work: branch names, magic words,
            trailers, PROJ-NEW, the project ↔ repository map and the MCP endpoint. Generated from this workspace's
            settings.
          </p>
        </div>
        <div className="overflow-hidden rounded-lg border border-subtle">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-subtle bg-layer-1 px-4 py-2">
            <label className="flex min-w-0 flex-wrap items-center gap-2 text-body-xs-regular text-secondary">
              Preview for
              <select
                className={selectClassName}
                value={repository}
                onChange={(event) => setRepository(event.target.value)}
              >
                <option value="">Whole workspace</option>
                {data.repositories.map((repo) => (
                  <option key={repo.id} value={repo.id}>
                    {repo.full_name}
                  </option>
                ))}
              </select>
            </label>
            <button
              type="button"
              onClick={copy}
              className="min-h-8 rounded-md border border-subtle bg-surface-1 px-3 py-1 text-body-xs-medium text-primary hover:bg-layer-2"
            >
              Copy Markdown
            </button>
          </div>
          <pre className="font-mono max-h-96 overflow-auto px-4 py-3 text-body-xs-regular break-words whitespace-pre-wrap text-secondary">
            {data.markdown}
          </pre>
        </div>
        <p className="text-body-xs-regular break-words text-tertiary">
          Agents can fetch it with an API token:{" "}
          <code className="font-mono break-all">GET /api/v1/workspaces/{workspaceSlug}/agent-conventions/?raw=1</code>.
          MCP endpoint: <code className="font-mono break-all">{data.mcp_url}</code>
        </p>
      </section>

      <section className="space-y-4">
        <div>
          <h4 className="text-h6-medium text-primary">Keep AGENTS.md in sync</h4>
          <p className="text-body-sm-regular text-tertiary">
            The GitHub App opens one pull request from <code className="font-mono">{data.branch}</code> that writes this
            block into AGENTS.md (created if missing) and CLAUDE.md (if present), and updates it whenever the settings,
            mappings or project keys change. Needs the App's “Contents: Read and write” permission.
          </p>
        </div>
        {data.repositories.length === 0 ? (
          <div className="rounded-lg border border-subtle px-4 py-3 text-body-sm-regular text-tertiary">
            No repositories are connected yet.
          </div>
        ) : (
          <ul className="divide-y divide-subtle rounded-lg border border-subtle">
            {data.repositories.map((repo) => (
              <RepositoryRow
                key={repo.id}
                repo={repo}
                isAdmin={data.is_admin}
                onToggle={(enabled) => void toggle(repo, enabled)}
                onSync={() => void syncNow(repo)}
              />
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}

function RepositoryRow(props: {
  repo: TAgentConventionsRepository;
  isAdmin: boolean;
  onToggle: (enabled: boolean) => void;
  onSync: () => void;
}) {
  const { repo, isAdmin } = props;
  const status = repo.status;
  const missingPermission = repo.enabled && repo.contents_permission !== "write";
  return (
    <li className="flex flex-wrap items-center justify-between gap-3 px-4 py-3">
      <div className="min-w-0 flex-1 space-y-1">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <span className="text-body-sm-medium break-all text-primary">{repo.full_name}</span>
          {repo.projects.map((key) => (
            <span
              key={key}
              className="rounded-full border border-subtle bg-layer-2 px-2 py-0.5 text-body-xs-medium text-secondary"
            >
              {key}
            </span>
          ))}
        </div>
        {repo.enabled && (
          <div
            className={cn(
              "text-body-xs-regular break-words",
              status?.state === "error" ? "text-danger-primary" : "text-tertiary"
            )}
          >
            {!status && "Waiting for the first sync…"}
            {status && (STATE_LABELS[status.state] ?? status.state)}
            {status?.pull_request?.url && status.state !== "up_to_date" && (
              <>
                {" · "}
                <a href={status.pull_request.url} target="_blank" rel="noreferrer" className="hover:underline">
                  #{status.pull_request.number}
                </a>
              </>
            )}
            {status?.error && <span className="block">{status.error}</span>}
          </div>
        )}
        {missingPermission && (
          <div className="text-body-xs-regular text-warning-primary">
            This installation hasn't granted “Contents: Read and write”. Accept the updated permissions on GitHub.
          </div>
        )}
      </div>
      <div className="flex shrink-0 items-center gap-3">
        {repo.enabled && isAdmin && (
          <button type="button" className={linkButtonClassName} onClick={props.onSync}>
            Sync now
          </button>
        )}
        <label className="flex min-h-8 items-center gap-1.5 text-body-xs-regular text-secondary">
          <input
            type="checkbox"
            aria-label={`Keep AGENTS.md in sync in ${repo.full_name}`}
            checked={repo.enabled}
            disabled={!isAdmin}
            onChange={(event) => props.onToggle(event.target.checked)}
          />
          Sync
        </label>
      </div>
    </li>
  );
}
