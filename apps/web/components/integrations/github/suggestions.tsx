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
import type { TAutoLinkSuggestion, TPullRequestSuggestionGroup } from "./types";

export function GitHubAutoLinkSuggestions({ workspaceSlug }: { workspaceSlug: string }) {
  const { data, error, mutate, isValidating } = useSWR<TPullRequestSuggestionGroup[]>(
    `GITHUB_SUGGESTIONS_${workspaceSlug}`,
    () => githubIntegrationService.listSuggestions(workspaceSlug)
  );
  const [busyKey, setBusyKey] = useState<string | null>(null);

  const accept = async (group: TPullRequestSuggestionGroup, suggestion: TAutoLinkSuggestion) => {
    const key = `${group.entity_id}:${suggestion.issue_id}:accept`;
    setBusyKey(key);
    try {
      await githubIntegrationService.acceptSuggestion(workspaceSlug, group.entity_id, {
        issue_id: suggestion.issue_id,
        link_type: "contributes",
      });
      setToast({
        type: "success",
        title: `Linked ${suggestion.identifier} to PR #${group.number ?? ""}`,
      });
      await mutate();
    } catch (err) {
      setToast({
        type: "error",
        title: "Couldn't link work item",
        message: (err as { error?: string })?.error,
      });
    } finally {
      setBusyKey(null);
    }
  };

  const dismiss = async (group: TPullRequestSuggestionGroup, suggestion: TAutoLinkSuggestion) => {
    const key = `${group.entity_id}:${suggestion.issue_id}:dismiss`;
    setBusyKey(key);
    try {
      await githubIntegrationService.dismissSuggestion(workspaceSlug, group.entity_id, suggestion.issue_id);
      await mutate();
    } catch (err) {
      setToast({
        type: "error",
        title: "Couldn't dismiss suggestion",
        message: (err as { error?: string })?.error,
      });
    } finally {
      setBusyKey(null);
    }
  };

  const groups = data ?? [];
  if (!error && groups.length === 0) return null;

  return (
    <section className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h4 className="text-h6-medium text-primary">Auto-link suggestions</h4>
          <p className="text-body-sm-regular text-tertiary">
            Merged pull requests with possible matching work items. Accept to link, or dismiss to hide.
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
        <div className="rounded-lg border border-subtle p-4 text-body-sm-regular text-danger-primary">
          Couldn't load auto-link suggestions.
        </div>
      ) : (
        <div className="divide-y divide-subtle rounded-lg border border-subtle">
          {groups.map((group) => (
            <div key={group.entity_id} className="space-y-3 px-4 py-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="min-w-0">
                  <a
                    href={group.url}
                    target="_blank"
                    rel="noreferrer"
                    className="text-body-sm-medium text-primary hover:underline"
                  >
                    {group.repository ? `${group.repository} ` : ""}#{group.number} {group.title}
                  </a>
                  {group.author_login && (
                    <div className="text-body-xs-regular text-tertiary">Merged by @{group.author_login}</div>
                  )}
                </div>
              </div>
              <div className="space-y-2">
                {group.suggestions.map((suggestion) => {
                  const acceptKey = `${group.entity_id}:${suggestion.issue_id}:accept`;
                  const dismissKey = `${group.entity_id}:${suggestion.issue_id}:dismiss`;
                  const busy = busyKey === acceptKey || busyKey === dismissKey;
                  return (
                    <div
                      key={suggestion.issue_id}
                      className="flex flex-wrap items-center justify-between gap-3 rounded-md border border-subtle bg-layer-1 px-3 py-2"
                    >
                      <div className="min-w-0">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="font-mono text-body-xs-medium text-secondary">{suggestion.identifier}</span>
                          <span className="text-body-sm-regular text-primary">{suggestion.name}</span>
                          <span className="rounded bg-layer-2 px-1.5 py-0.5 text-caption-sm-medium text-tertiary">
                            {Math.round(suggestion.score * 100)}% match
                          </span>
                        </div>
                        {suggestion.reason && (
                          <div className="text-body-xs-regular text-tertiary">{suggestion.reason}</div>
                        )}
                      </div>
                      <div className="flex items-center gap-2">
                        <Button
                          variant="primary"
                          size="sm"
                          stretch="auto"
                          disabled={busy}
                          loading={busyKey === acceptKey}
                          label="Accept"
                          onClick={() => void accept(group, suggestion)}
                        />
                        <Button
                          variant="secondary"
                          size="sm"
                          stretch="auto"
                          disabled={busy}
                          loading={busyKey === dismissKey}
                          label="Dismiss"
                          onClick={() => void dismiss(group, suggestion)}
                        />
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          ))}
        </div>
      )}
    </section>
  );
}
