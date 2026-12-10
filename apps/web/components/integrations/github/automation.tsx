/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useEffect, useState } from "react";
import useSWR from "swr";
import { Button } from "@makeplane/propel/components/button";
import { setToast } from "@plane/blocks/toast";
// services
import { githubIntegrationService } from "@/services/integrations/github-integration.service";
// local
import type { TAutomationRule, TProjectAutomation } from "./types";

const fieldClassName =
  "rounded-md border border-subtle bg-layer-2 px-2 py-1 text-body-xs-regular text-primary focus:border-accent-strong focus:outline-none";

type TBranchRule = TAutomationRule & { key: string };

let nextKey = 0;
const newKey = () => `rule-${(nextKey += 1)}`;

function StateSelect(props: {
  value: string | null;
  states: TProjectAutomation["states"];
  emptyLabel: string;
  onChange: (value: string | null) => void;
  disabled?: boolean;
}) {
  return (
    <select
      className={fieldClassName}
      value={props.value ?? ""}
      disabled={props.disabled}
      onChange={(event) => props.onChange(event.target.value || null)}
    >
      <option value="">{props.emptyLabel}</option>
      {props.states.map((state) => (
        <option key={state.id} value={state.id}>
          {state.name}
        </option>
      ))}
    </select>
  );
}

function ProjectAutomationEditor(props: { workspaceSlug: string; projectId: string; onSaved: () => void }) {
  const { workspaceSlug, projectId, onSaved } = props;
  const { data, mutate } = useSWR(`GITHUB_AUTOMATION_${projectId}`, () =>
    githubIntegrationService.getProjectAutomation(workspaceSlug, projectId)
  );
  const [enabled, setEnabled] = useState(true);
  const [preventBackwards, setPreventBackwards] = useState(false);
  const [base, setBase] = useState<Record<string, string | null>>({});
  const [branchRules, setBranchRules] = useState<TBranchRule[]>([]);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (!data) return;
    setEnabled(data.enabled);
    setPreventBackwards(data.prevent_backwards);
    if (data.using_defaults) {
      setBase({ ...data.defaults });
      setBranchRules([]);
      return;
    }
    const general: Record<string, string | null> = {};
    const specific: TBranchRule[] = [];
    for (const rule of data.rules) {
      if (!rule.base_branch_pattern && !rule.repository_id) general[rule.event] = rule.target_state_id;
      else specific.push({ ...rule, key: newKey() });
    }
    setBase(general);
    setBranchRules(specific);
  }, [data]);

  if (!data) return <div className="h-24 animate-pulse rounded-md bg-layer-1" />;

  const updateRule = (key: string, patch: Partial<TBranchRule>) =>
    setBranchRules((rules) => rules.map((rule) => (rule.key === key ? { ...rule, ...patch } : rule)));

  const save = async () => {
    setSaving(true);
    const rules: TAutomationRule[] = [
      ...branchRules.map(({ key: _key, ...rule }) => rule),
      ...Object.entries(base)
        .filter(([, stateId]) => stateId)
        .map(([event, stateId]) => ({
          event,
          target_state_id: stateId,
          repository_id: null,
          base_branch_pattern: "",
          is_regex: false,
        })),
    ];
    try {
      await mutate(
        githubIntegrationService.saveProjectAutomation(workspaceSlug, projectId, {
          enabled,
          prevent_backwards: preventBackwards,
          rules,
        }),
        { revalidate: false }
      );
      setToast({ type: "success", title: "Automation saved" });
      onSaved();
    } catch (error) {
      setToast({ type: "error", title: "Couldn't save", message: (error as { error?: string })?.error });
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="space-y-5 border-t border-subtle p-4">
      <div className="flex flex-wrap gap-6">
        <label className="flex items-center gap-2 text-body-sm-regular text-primary">
          <input type="checkbox" checked={enabled} onChange={(event) => setEnabled(event.target.checked)} />
          Move work items when their pull requests change
        </label>
        <label className="flex items-center gap-2 text-body-sm-regular text-primary">
          <input
            type="checkbox"
            checked={preventBackwards}
            onChange={(event) => setPreventBackwards(event.target.checked)}
          />
          Never move a work item to an earlier state
        </label>
      </div>

      <div>
        <div className="pb-2 text-body-sm-medium text-primary">When a linked pull request is…</div>
        {data.using_defaults && (
          <p className="pb-2 text-body-xs-regular text-tertiary">
            Using the defaults (opened → started, merged → completed). Change any row to customise.
          </p>
        )}
        <div className="grid grid-cols-1 gap-x-6 gap-y-2 md:grid-cols-2">
          {data.events.map((event) => (
            <div key={event.value} className="flex items-center justify-between gap-3">
              <span className="text-body-xs-regular text-secondary">{event.label}</span>
              <StateSelect
                value={base[event.value] ?? null}
                states={data.states}
                emptyLabel="Don't change"
                onChange={(value) => setBase((current) => ({ ...current, [event.value]: value }))}
              />
            </div>
          ))}
        </div>
        <p className="pt-2 text-body-xs-regular text-tertiary">
          Only links that close or contribute to a work item move it, and “contributes” links never complete it. With
          several pull requests, the work item moves when the last one gets there.
        </p>
      </div>

      <div>
        <div className="flex items-center justify-between pb-2">
          <span className="text-body-sm-medium text-primary">Repository and branch rules</span>
          <button
            type="button"
            className="text-body-xs-medium text-accent-primary hover:underline"
            onClick={() =>
              setBranchRules((rules) => [
                ...rules,
                {
                  key: newKey(),
                  event: "merged",
                  repository_id: null,
                  base_branch_pattern: "",
                  is_regex: false,
                  target_state_id: null,
                },
              ])
            }
          >
            + Add rule
          </button>
        </div>
        {branchRules.length === 0 && (
          <p className="text-body-xs-regular text-tertiary">
            For example: merged into <code>staging</code> → QA, merged into <code>main</code> → Deployed.
          </p>
        )}
        <div className="space-y-2">
          {branchRules.map((rule) => (
            <div key={rule.key} className="flex flex-wrap items-center gap-2">
              <select
                className={fieldClassName}
                value={rule.event}
                onChange={(event) => updateRule(rule.key, { event: event.target.value })}
              >
                {data.events.map((event) => (
                  <option key={event.value} value={event.value}>
                    {event.label}
                  </option>
                ))}
              </select>
              <span className="text-body-xs-regular text-tertiary">in</span>
              <select
                className={fieldClassName}
                value={rule.repository_id ?? ""}
                onChange={(event) => updateRule(rule.key, { repository_id: event.target.value || null })}
              >
                <option value="">any repository</option>
                {data.repositories.map((repo) => (
                  <option key={repo.id} value={repo.id}>
                    {repo.full_name}
                  </option>
                ))}
              </select>
              <span className="text-body-xs-regular text-tertiary">into</span>
              <input
                className={fieldClassName}
                placeholder="any branch"
                value={rule.base_branch_pattern}
                onChange={(event) => updateRule(rule.key, { base_branch_pattern: event.target.value })}
              />
              <label className="flex items-center gap-1 text-body-xs-regular text-tertiary">
                <input
                  type="checkbox"
                  checked={rule.is_regex}
                  onChange={(event) => updateRule(rule.key, { is_regex: event.target.checked })}
                />
                regex
              </label>
              <span className="text-body-xs-regular text-tertiary">→</span>
              <StateSelect
                value={rule.target_state_id}
                states={data.states}
                emptyLabel="No action"
                onChange={(value) => updateRule(rule.key, { target_state_id: value })}
              />
              <button
                type="button"
                className="text-body-xs-medium text-danger-primary hover:underline"
                onClick={() => setBranchRules((rules) => rules.filter((item) => item.key !== rule.key))}
              >
                Remove
              </button>
            </div>
          ))}
        </div>
      </div>

      <Button variant="primary" size="sm" stretch="auto" loading={saving} label="Save" onClick={() => void save()} />
    </div>
  );
}

export function GitHubPullRequestAutomation({ workspaceSlug }: { workspaceSlug: string }) {
  const { data, mutate } = useSWR(`GITHUB_AUTOMATION_SUMMARY_${workspaceSlug}`, () =>
    githubIntegrationService.getAutomationSummary(workspaceSlug)
  );
  const [openProject, setOpenProject] = useState<string | null>(null);
  if (!data) return null;

  return (
    <section className="space-y-4">
      <div>
        <h4 className="text-h6-medium text-primary">Pull request automation</h4>
        <p className="text-body-sm-regular text-tertiary">
          Move linked work items as their pull requests are drafted, opened, reviewed and merged.
        </p>
      </div>
      <div className="divide-y divide-subtle rounded-lg border border-subtle">
        {data.length === 0 && <div className="p-4 text-body-sm-regular text-tertiary">No projects yet.</div>}
        {data.map((project) => (
          <div key={project.id}>
            <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-3">
              <div className="min-w-0">
                <div className="truncate text-body-sm-medium text-primary">
                  {project.name} <span className="text-tertiary">· {project.identifier}</span>
                </div>
                <div className="text-body-xs-regular text-tertiary">
                  {!project.enabled
                    ? "Off"
                    : project.rule_count
                      ? `${project.rule_count} rule${project.rule_count === 1 ? "" : "s"}`
                      : "Default rules"}
                  {project.prevent_backwards && " · never moves backwards"}
                </div>
              </div>
              <Button
                variant="secondary"
                size="sm"
                stretch="auto"
                label={openProject === project.id ? "Close" : "Configure"}
                onClick={() => setOpenProject((current) => (current === project.id ? null : project.id))}
              />
            </div>
            {openProject === project.id && (
              <ProjectAutomationEditor
                workspaceSlug={workspaceSlug}
                projectId={project.id}
                onSaved={() => void mutate()}
              />
            )}
          </div>
        ))}
      </div>
    </section>
  );
}
