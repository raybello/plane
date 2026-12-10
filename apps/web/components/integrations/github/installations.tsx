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
import type { TGitHubInstallation } from "./types";

type Props = {
  workspaceSlug: string;
  installations: TGitHubInstallation[];
  isAdmin: boolean;
  onChange: () => void;
};

function InstallationCard(props: {
  workspaceSlug: string;
  installation: TGitHubInstallation;
  isAdmin: boolean;
  onChange: () => void;
}) {
  const { workspaceSlug, installation, isAdmin, onChange } = props;
  const [busy, setBusy] = useState<"sync" | "disconnect" | null>(null);
  const [expanded, setExpanded] = useState(installation.repositories.length <= 6);

  const sync = async () => {
    setBusy("sync");
    try {
      await githubIntegrationService.syncInstallation(workspaceSlug, installation.id);
      setToast({ type: "success", title: "Repositories refreshed" });
      onChange();
    } catch (error) {
      setToast({ type: "error", title: "Couldn't refresh", message: (error as { error?: string })?.error });
    } finally {
      setBusy(null);
    }
  };

  const disconnect = async () => {
    const confirmed = window.confirm(
      `Disconnect ${installation.account_login}? The Plane App is uninstalled from it and linked pull requests stop updating.`
    );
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

  return (
    <div className="rounded-lg border border-subtle bg-layer-1">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-subtle p-4">
        <div className="flex min-w-0 items-center gap-3">
          {installation.account_avatar_url ? (
            <img src={installation.account_avatar_url} alt="" className="size-9 shrink-0 rounded-md" />
          ) : (
            <div className="size-9 shrink-0 rounded-md bg-layer-3" />
          )}
          <div className="min-w-0">
            <div className="truncate text-body-sm-medium text-primary">{installation.account_login}</div>
            <div className="text-body-xs-regular text-tertiary">
              {installation.account_type} ·{" "}
              {installation.repository_selection === "all" ? "All repositories" : "Selected repositories"}
              {installation.suspended && <span className="text-danger-primary"> · Suspended on GitHub</span>}
            </div>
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
            <Button
              variant="secondary"
              size="sm"
              stretch="auto"
              loading={busy === "sync"}
              label="Refresh"
              onClick={() => void sync()}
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
  const { workspaceSlug, installations, isAdmin, onChange } = props;
  const [starting, setStarting] = useState(false);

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
            ? "No GitHub organization is connected. You'll pick the organization and repositories on GitHub."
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
    </section>
  );
}
