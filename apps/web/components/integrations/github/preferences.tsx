/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import useSWR from "swr";
import { setToast } from "@plane/blocks/toast";
// services
import { githubIntegrationService } from "@/services/integrations/github-integration.service";
// local
import type { TGitHubSettings } from "./types";

const selectClassName =
  "rounded-md border border-subtle bg-layer-2 px-3 py-1.5 text-body-sm-regular text-primary focus:border-accent-strong focus:outline-none";

function Row(props: { title: string; description: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-4 px-4 py-3">
      <div className="max-w-xl min-w-0">
        <div className="text-body-sm-medium text-primary">{props.title}</div>
        <div className="text-body-xs-regular text-tertiary">{props.description}</div>
      </div>
      {props.children}
    </div>
  );
}

export function GitHubLinkingPreferences({ workspaceSlug, isAdmin }: { workspaceSlug: string; isAdmin: boolean }) {
  const { data, mutate } = useSWR(`GITHUB_SETTINGS_${workspaceSlug}`, () =>
    githubIntegrationService.getSettings(workspaceSlug)
  );
  if (!data) return null;

  const update = async (patch: Partial<TGitHubSettings>) => {
    try {
      await mutate(githubIntegrationService.updateSettings(workspaceSlug, patch), {
        optimisticData: { ...data, ...patch },
        rollbackOnError: true,
      });
    } catch (error) {
      setToast({ type: "error", title: "Couldn't save", message: (error as { error?: string })?.error });
    }
  };

  return (
    <section className="space-y-4">
      <div>
        <h4 className="text-h6-medium text-primary">Linking</h4>
        <p className="text-body-sm-regular text-tertiary">How pull requests, branches and commits find work items.</p>
      </div>
      <div className="divide-y divide-subtle rounded-lg border border-subtle">
        <Row
          title="Reference style"
          description={
            data.magic_word_mode === "linear"
              ? "IDs in branch names and PR titles close the work item. In descriptions use words like “Fixes SBX-12” (closes), “Refs SBX-12” (contributes) or “Skip SBX-12”."
              : "“[SBX-12]” in a PR title or description closes the work item and runs automations. A bare “SBX-12” is only a reference."
          }
        >
          <select
            className={selectClassName}
            value={data.magic_word_mode}
            disabled={!isAdmin}
            onChange={(event) =>
              void update({ magic_word_mode: event.target.value as TGitHubSettings["magic_word_mode"] })
            }
          >
            <option value="linear">Magic words</option>
            <option value="plane">Bracketed IDs</option>
          </select>
        </Row>
        <Row
          title="Comment on GitHub"
          description="Keep one comment on each linked pull request listing its work items. Titles of secret projects are never shown."
        >
          <input
            type="checkbox"
            aria-label="Comment on GitHub"
            checked={data.linkback_enabled}
            disabled={!isAdmin}
            onChange={(event) => void update({ linkback_enabled: event.target.checked })}
          />
        </Row>
        <Row
          title="Assign the PR author"
          description="When a pull request links a work item that has no assignee, assign the PR's author (if their GitHub account is known)."
        >
          <input
            type="checkbox"
            aria-label="Assign the PR author"
            checked={data.auto_assign_author}
            disabled={!isAdmin}
            onChange={(event) => void update({ auto_assign_author: event.target.checked })}
          />
        </Row>
      </div>
    </section>
  );
}
