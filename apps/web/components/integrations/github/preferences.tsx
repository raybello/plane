/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useEffect, useState } from "react";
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
  const { data: projects } = useSWR(`GITHUB_AUTOMATION_SUMMARY_${workspaceSlug}`, () =>
    githubIntegrationService.getAutomationSummary(workspaceSlug)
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
        <Row
          title="Branch name format"
          description="Used by “Copy branch name” (⌘/Ctrl + Shift + . on a work item). Placeholders: {username} {identifier} {IDENTIFIER} {project} {number} {title}."
        >
          <TemplateInput
            value={data.branch_name_format}
            disabled={!isAdmin}
            onSave={(value) => void update({ branch_name_format: value })}
          />
        </Row>
        <Row
          title="Your branch name format"
          description="Overrides the workspace format for you. Leave empty to use it."
        >
          <PersonalTemplate workspaceSlug={workspaceSlug} />
        </Row>
        <Row
          title="When a branch name is copied"
          description="Move the work item to its first started state and assign it to the person who copied it."
        >
          <div className="flex items-center gap-4">
            <label className="flex items-center gap-1.5 text-body-xs-regular text-secondary">
              <input
                type="checkbox"
                checked={data.start_on_branch_copy}
                disabled={!isAdmin}
                onChange={(event) => void update({ start_on_branch_copy: event.target.checked })}
              />
              Start
            </label>
            <label className="flex items-center gap-1.5 text-body-xs-regular text-secondary">
              <input
                type="checkbox"
                checked={data.assign_on_branch_copy}
                disabled={!isAdmin}
                onChange={(event) => void update({ assign_on_branch_copy: event.target.checked })}
              />
              Assign
            </label>
          </div>
        </Row>
        <Row
          title="Close pull requests of cancelled work items"
          description="When a work item is cancelled or marked a duplicate, close its open pull requests — unless another open work item still needs them."
        >
          <input
            type="checkbox"
            aria-label="Close pull requests of cancelled work items"
            checked={data.close_prs_on_cancel}
            disabled={!isAdmin}
            onChange={(event) => void update({ close_prs_on_cancel: event.target.checked })}
          />
        </Row>
        <Row
          title="Merged outside GitHub label"
          description="For merge queues outside GitHub: closing a pull request with this label counts as merged."
        >
          <TemplateInput
            value={data.externally_merged_label}
            disabled={!isAdmin}
            onSave={(value) => void update({ externally_merged_label: value })}
          />
        </Row>
        <Row
          title="GitHub autolinks"
          description="Turn work item IDs on GitHub (SBX-12) into links to Plane on every connected repository. Needs the GitHub App's repository administration permission."
        >
          <div className="flex items-center gap-3">
            {data.autolinks_enabled && isAdmin && (
              <button
                type="button"
                className="text-body-xs-medium text-accent-primary hover:underline"
                onClick={() =>
                  void githubIntegrationService
                    .syncAutolinks(workspaceSlug)
                    .then(() => setToast({ type: "success", title: "Updating autolinks on GitHub" }))
                    .catch((error) =>
                      setToast({ type: "error", title: "Couldn't update autolinks", message: error?.error })
                    )
                }
              >
                Sync now
              </button>
            )}
            <input
              type="checkbox"
              aria-label="GitHub autolinks"
              checked={data.autolinks_enabled}
              disabled={!isAdmin}
              onChange={(event) => void update({ autolinks_enabled: event.target.checked })}
            />
          </div>
        </Row>
        <Row
          title="Inbox notifications"
          description="Notify mapped Plane users about review requests, approvals, change requests, failing checks and merged pull requests on linked work items."
        >
          <input
            type="checkbox"
            aria-label="Inbox notifications"
            checked={data.pr_notifications}
            disabled={!isAdmin}
            onChange={(event) => void update({ pr_notifications: event.target.checked })}
          />
        </Row>
        <Row
          title="Outgoing webhook events"
          description="Send work_item.pr_linked, work_item.pr_unlinked and work_item.pr_state_changed events to workspace webhooks subscribed to work item events."
        >
          <input
            type="checkbox"
            aria-label="Outgoing webhook events"
            checked={data.pr_webhook_events}
            disabled={!isAdmin}
            onChange={(event) => void update({ pr_webhook_events: event.target.checked })}
          />
        </Row>
        <Row
          title="Create work items from PROJ-NEW"
          description="Mentioning PROJ-NEW in a pull request title or description creates a work item in that project and links it."
        >
          <input
            type="checkbox"
            aria-label="Create work items from PROJ-NEW"
            checked={data.create_from_new_enabled}
            disabled={!isAdmin}
            onChange={(event) => void update({ create_from_new_enabled: event.target.checked })}
          />
        </Row>
        <Row
          title="AI work item details from pull requests"
          description="Use the configured instance LLM to draft title, description, labels, cycle and module for PROJ-NEW items. Falls back to the PR title and body if unconfigured."
        >
          <input
            type="checkbox"
            aria-label="AI work item details from pull requests"
            checked={data.ai_issue_from_pr_enabled}
            disabled={!isAdmin || !data.create_from_new_enabled}
            onChange={(event) => void update({ ai_issue_from_pr_enabled: event.target.checked })}
          />
        </Row>
        <Row
          title="Auto-link on merge"
          description="When an unlinked pull request is merged, automatically link high-confidence matching work items and suggest close matches for review."
        >
          <input
            type="checkbox"
            aria-label="Auto-link on merge"
            checked={data.auto_link_on_merge_enabled}
            disabled={!isAdmin}
            onChange={(event) => void update({ auto_link_on_merge_enabled: event.target.checked })}
          />
        </Row>
        <Row
          title="Create closing work item on merge"
          description="If a merged pull request has no linked work items and no high-confidence match, automatically create and link a closing work item."
        >
          <div className="flex flex-wrap items-center gap-3">
            {data.auto_create_on_merge_enabled && (
              <select
                className={selectClassName}
                aria-label="Target project for auto-created work items"
                value={data.auto_create_on_merge_project_id}
                disabled={!isAdmin}
                onChange={(event) => void update({ auto_create_on_merge_project_id: event.target.value })}
              >
                <option value="">Repository's mapped project</option>
                {(projects ?? []).map((project) => (
                  <option key={project.id} value={project.id}>
                    {project.identifier} — {project.name}
                  </option>
                ))}
              </select>
            )}
            <input
              type="checkbox"
              aria-label="Create closing work item on merge"
              checked={data.auto_create_on_merge_enabled}
              disabled={!isAdmin}
              onChange={(event) => void update({ auto_create_on_merge_enabled: event.target.checked })}
            />
          </div>
        </Row>
      </div>
    </section>
  );
}

function TemplateInput(props: { value: string; disabled?: boolean; onSave: (value: string) => void }) {
  const [value, setValue] = useState(props.value);
  useEffect(() => setValue(props.value), [props.value]);
  return (
    <input
      className={`${selectClassName} font-mono w-72`}
      value={value}
      disabled={props.disabled}
      placeholder="{username}/{identifier}-{title}"
      onChange={(event) => setValue(event.target.value)}
      onBlur={() => value !== props.value && props.onSave(value)}
    />
  );
}

function PersonalTemplate({ workspaceSlug }: { workspaceSlug: string }) {
  const { data, mutate } = useSWR(`GITHUB_MY_PREFERENCES_${workspaceSlug}`, () =>
    githubIntegrationService.getMyPreferences(workspaceSlug)
  );
  if (!data) return null;
  return (
    <TemplateInput
      value={data.branch_name_format}
      onSave={(value) =>
        void mutate(githubIntegrationService.updateMyPreferences(workspaceSlug, { branch_name_format: value }), {
          revalidate: false,
        })
      }
    />
  );
}
