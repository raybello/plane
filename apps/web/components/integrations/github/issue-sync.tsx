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
import type { TIssueSyncMapping, TIssueSyncOptions, TSyncDirection } from "./types";

const fieldClassName =
  "rounded-md border border-subtle bg-layer-2 px-2 py-1 text-body-xs-regular text-primary focus:border-accent-strong focus:outline-none";

const DIRECTION_LABEL: Record<TSyncDirection, string> = {
  none: "Off",
  inbound: "GitHub → Plane",
  outbound: "Plane → GitHub",
  bidirectional: "Both ways",
};

const STATE_ROWS: { key: "open" | "completed" | "not_planned" | "duplicate"; label: string }[] = [
  { key: "open", label: "Open issues" },
  { key: "completed", label: "Closed as completed" },
  { key: "not_planned", label: "Closed as not planned" },
  { key: "duplicate", label: "Closed as duplicate" },
];

function errorMessage(error: unknown) {
  return (error as { error?: string })?.error;
}

function MappingEditor(props: {
  workspaceSlug: string;
  mapping: TIssueSyncMapping;
  options: TIssueSyncOptions;
  onChange: () => void;
}) {
  const { workspaceSlug, mapping, options, onChange } = props;
  const states = options.projects.find((project) => project.id === mapping.project.id)?.states ?? [];

  const update = async (patch: Record<string, unknown>) => {
    try {
      await githubIntegrationService.updateIssueSync(workspaceSlug, mapping.id, patch);
      onChange();
    } catch (error) {
      setToast({ type: "error", title: "Couldn't save", message: errorMessage(error) });
    }
  };

  const remove = async () => {
    if (!window.confirm(`Stop syncing ${mapping.repository.full_name} with ${mapping.project.name}?`)) return;
    try {
      await githubIntegrationService.removeIssueSync(workspaceSlug, mapping.id);
      onChange();
    } catch (error) {
      setToast({ type: "error", title: "Couldn't remove", message: errorMessage(error) });
    }
  };

  return (
    <div className="space-y-4 border-t border-subtle p-4">
      <div className="flex flex-wrap items-center gap-3">
        <label className="flex items-center gap-2 text-body-xs-regular text-secondary">
          Direction
          <select
            className={fieldClassName}
            value={mapping.direction}
            onChange={(event) => void update({ direction: event.target.value })}
          >
            {(["bidirectional", "inbound", "outbound"] as TSyncDirection[]).map((direction) => (
              <option key={direction} value={direction}>
                {DIRECTION_LABEL[direction]}
              </option>
            ))}
          </select>
        </label>
        <label className="flex items-center gap-2 text-body-xs-regular text-secondary">
          Which issues
          <select
            className={fieldClassName}
            value={mapping.trigger}
            onChange={(event) => void update({ trigger: event.target.value })}
          >
            <option value="all">All new issues</option>
            <option value="label">Only labelled (“plane” on GitHub, “github” in Plane)</option>
          </select>
        </label>
      </div>

      <div>
        <div className="pb-2 text-body-xs-medium text-primary">States</div>
        <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
          {STATE_ROWS.map((row) => (
            <label
              key={row.key}
              className="flex items-center justify-between gap-3 text-body-xs-regular text-secondary"
            >
              {row.label}
              <select
                className={fieldClassName}
                value={mapping.state_map[row.key] ?? ""}
                onChange={(event) =>
                  void update({ state_map: { ...mapping.state_map, [row.key]: event.target.value || undefined } })
                }
              >
                <option value="">Automatic</option>
                {states.map((state) => (
                  <option key={state.id} value={state.id}>
                    {state.name}
                  </option>
                ))}
              </select>
            </label>
          ))}
        </div>
      </div>

      <div>
        <div className="pb-2 text-body-xs-medium text-primary">Fields</div>
        <div className="flex flex-wrap items-center gap-4">
          {(["labels", "assignees", "priority", "parent", "comments"] as const).map((key) => (
            <label key={key} className="flex items-center gap-1.5 text-body-xs-regular text-secondary">
              <input
                type="checkbox"
                checked={mapping.field_map[key]}
                onChange={(event) => void update({ field_map: { [key]: event.target.checked } })}
              />
              {key === "parent" ? "Sub-issues" : key[0].toUpperCase() + key.slice(1)}
            </label>
          ))}
          <label className="flex items-center gap-2 text-body-xs-regular text-secondary">
            Milestones as
            <select
              className={fieldClassName}
              value={mapping.field_map.milestone}
              onChange={(event) => void update({ field_map: { milestone: event.target.value } })}
            >
              <option value="module">Modules</option>
              <option value="cycle">Cycles</option>
              <option value="none">Don't sync</option>
            </select>
          </label>
        </div>
        <p className="pt-2 text-body-xs-regular text-tertiary">
          Title and description always sync. Comments sync both ways with mentions and attribution. Priority uses
          “priority: high” style labels on GitHub.
        </p>
      </div>

      <button
        type="button"
        className="text-body-xs-medium text-danger-primary hover:underline"
        onClick={() => void remove()}
      >
        Stop syncing
      </button>
    </div>
  );
}

export function GitHubIssueSync({ workspaceSlug }: { workspaceSlug: string }) {
  const { data, mutate } = useSWR(`GITHUB_ISSUE_SYNC_${workspaceSlug}`, () =>
    githubIntegrationService.getIssueSync(workspaceSlug)
  );
  const [repositoryId, setRepositoryId] = useState("");
  const [projectId, setProjectId] = useState("");
  const [direction, setDirection] = useState<TSyncDirection>("bidirectional");
  const [open, setOpen] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  if (!data) return null;

  const add = async () => {
    setBusy(true);
    try {
      const mapping = await githubIntegrationService.createIssueSync(workspaceSlug, {
        repository_id: repositoryId,
        project_id: projectId,
        direction,
      });
      setRepositoryId("");
      setProjectId("");
      setOpen(mapping.id);
      void mutate();
    } catch (error) {
      setToast({ type: "error", title: "Couldn't add", message: errorMessage(error) });
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="space-y-4">
      <div>
        <h4 className="text-h6-medium text-primary">GitHub Issues sync</h4>
        <p className="text-body-sm-regular text-tertiary">
          Keep GitHub issues and work items in step: title, description, state, labels, assignees, priority, milestones
          and sub-issues.
        </p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <select
          className={fieldClassName}
          value={repositoryId}
          onChange={(event) => setRepositoryId(event.target.value)}
        >
          <option value="">Repository…</option>
          {data.repositories.map((repo) => (
            <option key={repo.id} value={repo.id}>
              {repo.full_name}
            </option>
          ))}
        </select>
        <span className="text-body-xs-regular text-tertiary">↔</span>
        <select className={fieldClassName} value={projectId} onChange={(event) => setProjectId(event.target.value)}>
          <option value="">Project…</option>
          {data.projects.map((project) => (
            <option key={project.id} value={project.id}>
              {project.name}
            </option>
          ))}
        </select>
        <select
          className={fieldClassName}
          value={direction}
          onChange={(event) => setDirection(event.target.value as TSyncDirection)}
        >
          {(["bidirectional", "inbound", "outbound"] as TSyncDirection[]).map((value) => (
            <option key={value} value={value}>
              {DIRECTION_LABEL[value]}
            </option>
          ))}
        </select>
        <Button
          variant="secondary"
          size="sm"
          stretch="auto"
          loading={busy}
          disabled={!repositoryId || !projectId}
          label="Add sync"
          onClick={() => void add()}
        />
      </div>
      {data.mappings.length > 0 && (
        <div className="divide-y divide-subtle rounded-lg border border-subtle">
          {data.mappings.map((mapping) => (
            <div key={mapping.id}>
              <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-3">
                <div className="min-w-0 text-body-sm-medium text-primary">
                  {mapping.repository.full_name} <span className="text-tertiary">↔</span> {mapping.project.name}
                  <div className="text-body-xs-regular text-tertiary">
                    {DIRECTION_LABEL[mapping.direction]} ·{" "}
                    {mapping.trigger === "all" ? "all new issues" : "labelled issues only"}
                  </div>
                </div>
                <Button
                  variant="secondary"
                  size="sm"
                  stretch="auto"
                  label={open === mapping.id ? "Close" : "Configure"}
                  onClick={() => setOpen((current) => (current === mapping.id ? null : mapping.id))}
                />
              </div>
              {open === mapping.id && (
                <MappingEditor
                  workspaceSlug={workspaceSlug}
                  mapping={mapping}
                  options={data}
                  onChange={() => void mutate()}
                />
              )}
            </div>
          ))}
        </div>
      )}
    </section>
  );
}
