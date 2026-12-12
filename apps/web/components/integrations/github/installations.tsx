/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useState } from "react";
import { Button } from "@makeplane/propel/components/button";
import { setToast } from "@plane/blocks/toast";
// services
import { githubIntegrationService } from "@/services/integrations/github-integration.service";
// local
import type { TAvailableGitHubInstallation, TGitHubInstallation } from "./types";

type Props = {
  workspaceSlug: string;
  installations: TGitHubInstallation[];
  availableInstallations?: TAvailableGitHubInstallation[];
  isAdmin: boolean;
  onChange: () => void;
};

function formatResyncSummary(installation: TGitHubInstallation): string | null {
  const resync = installation.last_resync;
  if (!resync) return null;
  if (resync.status === "queued") return "Resyncing open pull requests in the background…";
  if (resync.status === "failed") return `Last resync failed: ${resync.error || "Unknown error"}`;
  const parts: string[] = [];
  if (typeof resync.repositories === "number") parts.push(`${resync.repositories} repos`);
  if (resync.pull_requests) {
    parts.push(`${resync.pull_requests.pull_requests} open PRs`);
    if (resync.pull_requests.closed) parts.push(`${resync.pull_requests.closed} closed/merged updated`);
    if (resync.pull_requests.errors) parts.push(`${resync.pull_requests.errors} errors`);
  }
  const finished = resync.finished_at ? new Date(resync.finished_at).toLocaleString() : null;
  return `Last resync${finished ? ` ${finished}` : ""}${parts.length ? ` · ${parts.join(", ")}` : ""}`;
}

function InstallationCard(props: {
  workspaceSlug: string;
  installation: TGitHubInstallation;
  isAdmin: boolean;
  onChange: () => void;
}) {
  const { workspaceSlug, installation, isAdmin, onChange } = props;
  const [busy, setBusy] = useState<"resync" | "disconnect" | null>(null);
  const [includePullRequests, setIncludePullRequests] = useState(true);
  const [expanded, setExpanded] = useState(installation.repositories.length <= 6);

  const resync = async () => {
    setBusy("resync");
    try {
      await githubIntegrationService.resyncInstallation(workspaceSlug, installation.id, includePullRequests);
      setToast({
        type: "success",
        title: includePullRequests ? "Resync started" : "Repositories resynced",
        message: includePullRequests
          ? "Repositories refreshed. Open pull requests are being refreshed in the background."
          : undefined,
      });
      onChange();
    } catch (error) {
      setToast({ type: "error", title: "Couldn't resync", message: (error as { error?: string })?.error });
    } finally {
      setBusy(null);
    }
  };

  const disconnect = async () => {
    const message = installation.is_shared
      ? `Disconnect ${installation.account_login} from this workspace? Linked pull requests in this workspace will stop updating, while other workspaces using this installation stay connected.`
      : `Disconnect ${installation.account_login}? The Plane App is uninstalled from it and linked pull requests stop updating.`;
    const confirmed = window.confirm(message);
    if (!confirmed) return;
    setBusy("disconnect");
    try {
      await githubIntegrationService.disconnectInstallation(workspaceSlug, installation.id);
      setToast({ type: "success", title: `${installation.account_login} disconnected` });
      onChange();
    } catch (error) {
      setToast({ type: "error", title: "Couldn't disconnect", message: (error as { error?: string })?.error });
      setBusy(null);
    }
  };

  const repositories = expanded ? installation.repositories : installation.repositories.slice(0, 6);
  const resyncSummary = formatResyncSummary(installation);

  return (
    <div className="rounded-lg border border-subtle bg-layer-1">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-subtle p-4">
        <div className="flex min-w-0 items-center gap-3">
          {installation.account_avatar_url ? (
            <img src={installation.account_avatar_url} alt="" className="size-9 shrink-0 rounded-md" />
          ) : (
            <div className="flex size-9 shrink-0 items-center justify-center rounded-md border border-subtle bg-layer-2 text-body-sm-semibold text-secondary uppercase">
              {installation.account_login.slice(0, 1) || "G"}
            </div>
          )}
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <span className="truncate text-body-sm-medium text-primary">{installation.account_login}</span>
              <span className="rounded-full border border-subtle bg-layer-2 px-2 py-0.5 text-body-xs-medium text-secondary">
                {installation.edition_label ||
                  (installation.host === "github.com" ? "GitHub.com" : "GitHub Enterprise")}
              </span>
              {installation.host !== "github.com" && (
                <span className="truncate text-body-xs-regular text-tertiary">{installation.host}</span>
              )}
              {installation.is_shared && (
                <span className="rounded-full border border-subtle bg-layer-2 px-2 py-0.5 text-body-xs-medium text-tertiary">
                  Shared
                </span>
              )}
            </div>
            <div className="text-body-xs-regular text-tertiary">
              {installation.account_type} ·{" "}
              {installation.repository_selection === "all" ? "All repositories" : "Selected repositories"}
              {installation.suspended && <span className="text-danger-primary"> · Suspended on GitHub</span>}
            </div>
            {resyncSummary && (
              <div
                className={
                  installation.last_resync?.status === "failed"
                    ? "text-body-xs-regular text-danger-primary"
                    : "text-body-xs-regular text-tertiary"
                }
              >
                {resyncSummary}
              </div>
            )}
          </div>
        </div>
        {isAdmin && (
          <div className="flex items-center gap-2">
            <a
              href={installation.settings_url}
              target="_blank"
              rel="noreferrer"
              className="text-body-sm-medium text-accent-primary hover:underline"
            >
              Choose repositories
            </a>
            <label className="flex items-center gap-1.5 text-body-xs-regular text-secondary">
              <input
                type="checkbox"
                checked={includePullRequests}
                disabled={busy === "resync" || installation.suspended}
                onChange={(event) => setIncludePullRequests(event.target.checked)}
              />
              Open PRs
            </label>
            <Button
              variant="secondary"
              size="sm"
              stretch="auto"
              loading={busy === "resync"}
              disabled={installation.suspended}
              label="Resync"
              onClick={() => void resync()}
            />
            <Button
              variant="danger"
              size="sm"
              stretch="auto"
              loading={busy === "disconnect"}
              label="Disconnect"
              onClick={() => void disconnect()}
            />
          </div>
        )}
      </div>
      <ul className="divide-y divide-subtle">
        {installation.repositories.length === 0 && (
          <li className="p-4 text-body-sm-regular text-tertiary">No repositories are shared with Plane yet.</li>
        )}
        {repositories.map((repository) => (
          <li key={repository.id} className="flex items-center justify-between gap-3 px-4 py-2.5">
            <a
              href={repository.html_url || undefined}
              target="_blank"
              rel="noreferrer"
              className="truncate text-body-sm-regular text-primary hover:underline"
            >
              {repository.full_name}
            </a>
            <span className="shrink-0 text-body-xs-regular text-tertiary">
              {[repository.is_private ? "Private" : "Public", repository.is_archived ? "Archived" : null]
                .filter(Boolean)
                .join(" · ")}
            </span>
          </li>
        ))}
      </ul>
      {installation.repositories.length > 6 && (
        <button
          type="button"
          className="w-full border-t border-subtle px-4 py-2 text-left text-body-xs-medium text-secondary hover:text-primary"
          onClick={() => setExpanded((value) => !value)}
        >
          {expanded ? "Show fewer" : `Show all ${installation.repositories.length} repositories`}
        </button>
      )}
    </div>
  );
}

export function GitHubInstallations(props: Props) {
  const { workspaceSlug, installations, availableInstallations = [], isAdmin, onChange } = props;
  const [starting, setStarting] = useState(false);
  const [attachingId, setAttachingId] = useState<number | null>(null);

  const connect = async () => {
    setStarting(true);
    try {
      const { url } = await githubIntegrationService.startInstall(workspaceSlug);
      window.location.href = url;
    } catch (error) {
      setToast({
        type: "error",
        title: "Couldn't start the GitHub install",
        message: (error as { error?: string })?.error,
      });
      setStarting(false);
    }
  };

  const attach = async (candidate: TAvailableGitHubInstallation) => {
    setAttachingId(candidate.external_installation_id);
    try {
      await githubIntegrationService.attachInstallation(workspaceSlug, candidate.external_installation_id);
      setToast({
        type: "success",
        title: "GitHub connected",
        message: `${candidate.account_login} is now connected to this workspace.`,
      });
      onChange();
    } catch (error) {
      setToast({
        type: "error",
        title: "Couldn't connect organization",
        message: (error as { error?: string })?.error,
      });
    } finally {
      setAttachingId(null);
    }
  };

  return (
    <section className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h4 className="text-h6-medium text-primary">GitHub organizations</h4>
          <p className="text-body-sm-regular text-tertiary">
            Repositories from these accounts can link pull requests, branches and commits to work items.
          </p>
        </div>
        {isAdmin && (
          <Button
            variant="primary"
            size="md"
            stretch="auto"
            loading={starting}
            label={installations.length ? "Connect another organization" : "Connect GitHub"}
            onClick={() => void connect()}
          />
        )}
      </div>
      {installations.length === 0 ? (
        <div className="rounded-lg border border-dashed border-subtle p-6 text-center text-body-sm-regular text-tertiary">
          {isAdmin
            ? "No GitHub organization is connected. Connect one from another workspace below, or install the App on a new account on GitHub."
            : "No GitHub organization is connected yet. Ask a workspace admin to connect one."}
        </div>
      ) : (
        installations.map((installation) => (
          <InstallationCard
            key={installation.id}
            workspaceSlug={workspaceSlug}
            installation={installation}
            isAdmin={isAdmin}
            onChange={onChange}
          />
        ))
      )}
      {isAdmin && availableInstallations.length > 0 && (
        <div className="rounded-lg border border-subtle bg-layer-1">
          <div className="border-b border-subtle px-4 py-3">
            <div className="text-body-sm-medium text-primary">Already installed in your other workspaces</div>
            <div className="text-body-xs-regular text-tertiary">
              Reuse an existing GitHub App installation in this workspace without reinstalling it on GitHub.
            </div>
          </div>
          <ul className="divide-y divide-subtle">
            {availableInstallations.map((candidate) => (
              <li
                key={candidate.external_installation_id}
                className="flex flex-wrap items-center justify-between gap-3 px-4 py-3"
              >
                <div className="flex min-w-0 items-center gap-3">
                  {candidate.account_avatar_url ? (
                    <img src={candidate.account_avatar_url} alt="" className="size-8 shrink-0 rounded-md" />
                  ) : (
                    <div className="flex size-8 shrink-0 items-center justify-center rounded-md border border-subtle bg-layer-2 text-body-xs-semibold text-secondary uppercase">
                      {candidate.account_login.slice(0, 1) || "G"}
                    </div>
                  )}
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="truncate text-body-sm-medium text-primary">{candidate.account_login}</span>
                      <span className="rounded-full border border-subtle bg-layer-2 px-2 py-0.5 text-body-xs-medium text-secondary">
                        {candidate.edition_label ||
                          (candidate.host === "github.com" ? "GitHub.com" : "GitHub Enterprise")}
                      </span>
                    </div>
                    <div className="text-body-xs-regular text-tertiary">
                      Connected in {candidate.workspaces.join(", ")} · {candidate.repository_count}{" "}
                      {candidate.repository_count === 1 ? "repository" : "repositories"}
                      {candidate.suspended && <span className="text-danger-primary"> · Suspended on GitHub</span>}
                    </div>
                  </div>
                </div>
                <Button
                  variant="secondary"
                  size="sm"
                  stretch="auto"
                  loading={attachingId === candidate.external_installation_id}
                  disabled={candidate.suspended || attachingId !== null}
                  label="Connect to this workspace"
                  onClick={() => void attach(candidate)}
                />
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}
