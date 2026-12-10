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
import type {
  TAutomationExecutionStatus,
  TAutomationRuleAction,
  TAutomationRuleCondition,
  TProjectAutomationOptions,
  TProjectAutomationRule,
} from "./types";

const fieldClassName =
  "rounded-md border border-subtle bg-layer-2 px-2 py-1 text-body-xs-regular text-primary focus:border-accent-strong focus:outline-none";

type TActionDraft = TAutomationRuleAction & { key: string };

let nextActionKey = 0;
const newActionKey = () => `action-${(nextActionKey += 1)}`;

const STATUS_BADGE: Record<TAutomationExecutionStatus, string> = {
  succeeded: "bg-success-subtle text-success-primary",
  failed: "bg-danger-subtle text-danger-primary",
  skipped: "bg-layer-2 text-tertiary",
};

function defaultAction(options: TProjectAutomationOptions): TActionDraft {
  if (options.states.length > 0) {
    return { key: newActionKey(), type: "set_state", state_id: options.states[0].id };
  }
  return { key: newActionKey(), type: "comment", body: "" };
}

function summarizeConditions(
  conditions: TAutomationRuleCondition,
  repositories: TProjectAutomationOptions["repositories"]
): string[] {
  const parts: string[] = [];
  if (conditions.repository_id) {
    const repo = repositories.find((item) => item.id === conditions.repository_id);
    parts.push(`repo: ${repo?.full_name ?? conditions.repository_id}`);
  } else if (conditions.repository_full_name) {
    parts.push(`repo: ${conditions.repository_full_name}`);
  }
  if (conditions.base_branch) {
    parts.push(`base: ${conditions.base_branch}${conditions.base_branch_is_regex ? " (regex)" : ""}`);
  }
  if (conditions.label_name) {
    parts.push(`label: ${conditions.label_name}`);
  }
  if (conditions.labels && conditions.labels.length > 0) {
    parts.push(`labels: ${conditions.labels.join(", ")}`);
  }
  if (conditions.author_login) {
    parts.push(`author: @${conditions.author_login}`);
  }
  return parts;
}

function summarizeAction(action: TAutomationRuleAction, options: TProjectAutomationOptions): string {
  switch (action.type) {
    case "set_state": {
      const state = options.states.find((item) => item.id === action.state_id);
      return `Set state to ${state?.name ?? "unknown"}`;
    }
    case "add_label": {
      if (action.label_id) {
        const label = options.labels.find((item) => item.id === action.label_id);
        return `Add label ${label?.name ?? "unknown"}`;
      }
      return `Add label ${action.label_name ?? ""}`;
    }
    case "assign": {
      if (action.assignee_id === "pr_author") return "Assign PR author";
      const member = options.members.find((item) => item.id === action.assignee_id);
      return `Assign ${member?.display_name ?? "member"}`;
    }
    case "comment":
      return "Add comment";
    case "add_to_cycle": {
      const cycle = options.cycles.find((item) => item.id === action.cycle_id);
      return `Add to cycle ${cycle?.name ?? "unknown"}`;
    }
    case "add_to_module": {
      const mod = options.modules.find((item) => item.id === action.module_id);
      return `Add to module ${mod?.name ?? "unknown"}`;
    }
    default:
      return action.type;
  }
}

function RuleEditorForm(props: {
  workspaceSlug: string;
  projectId: string;
  initial?: TProjectAutomationRule;
  triggers: { value: string; label: string }[];
  actionTypes: { value: string; label: string }[];
  options: TProjectAutomationOptions;
  onCancel: () => void;
  onSaved: () => void;
}) {
  const { workspaceSlug, projectId, initial, triggers, actionTypes, options, onCancel, onSaved } = props;
  const [name, setName] = useState(initial?.name ?? "");
  const [enabled, setEnabled] = useState(initial?.enabled ?? true);
  const [priority, setPriority] = useState(initial?.priority ?? 0);
  const [triggerType, setTriggerType] = useState(initial?.trigger_type ?? triggers[0]?.value ?? "pr_opened");

  const [repositoryId, setRepositoryId] = useState(initial?.conditions.repository_id ?? "");
  const [baseBranch, setBaseBranch] = useState(initial?.conditions.base_branch ?? "");
  const [baseBranchIsRegex, setBaseBranchIsRegex] = useState(Boolean(initial?.conditions.base_branch_is_regex));
  const [labelName, setLabelName] = useState(initial?.conditions.label_name ?? "");
  const [labelsCsv, setLabelsCsv] = useState((initial?.conditions.labels ?? []).join(", "));
  const [authorLogin, setAuthorLogin] = useState(initial?.conditions.author_login ?? "");

  const [actions, setActions] = useState<TActionDraft[]>(() =>
    initial && initial.actions.length > 0
      ? initial.actions.map((action) => ({ ...action, key: newActionKey() }))
      : [defaultAction(options)]
  );
  const [saving, setSaving] = useState(false);

  const updateAction = (key: string, patch: Partial<TActionDraft>) =>
    setActions((items) => items.map((item) => (item.key === key ? { ...item, ...patch } : item)));

  const changeActionType = (key: string, nextType: TAutomationRuleAction["type"]) => {
    const base: TActionDraft = { key, type: nextType };
    if (nextType === "set_state" && options.states[0]) base.state_id = options.states[0].id;
    if (nextType === "add_label" && options.labels[0]) base.label_id = options.labels[0].id;
    if (nextType === "assign") base.assignee_id = "pr_author";
    if (nextType === "comment") base.body = "";
    if (nextType === "add_to_cycle" && options.cycles[0]) base.cycle_id = options.cycles[0].id;
    if (nextType === "add_to_module" && options.modules[0]) base.module_id = options.modules[0].id;
    setActions((items) => items.map((item) => (item.key === key ? base : item)));
  };

  const handleSubmit = async () => {
    if (!name.trim()) {
      setToast({ type: "error", title: "Rule name is required" });
      return;
    }
    const conditions: TAutomationRuleCondition = {};
    if (repositoryId) conditions.repository_id = repositoryId;
    if (baseBranch.trim()) {
      conditions.base_branch = baseBranch.trim();
      if (baseBranchIsRegex) conditions.base_branch_is_regex = true;
    }
    if (labelName.trim()) conditions.label_name = labelName.trim();
    const parsedLabels = labelsCsv
      .split(",")
      .map((item) => item.trim())
      .filter(Boolean);
    if (parsedLabels.length > 0) conditions.labels = parsedLabels;
    if (authorLogin.trim()) conditions.author_login = authorLogin.trim();

    const cleanedActions: TAutomationRuleAction[] = actions.map(({ key: _key, ...rest }) => rest);

    setSaving(true);
    try {
      const payload = {
        name: name.trim(),
        enabled,
        priority: Number.isFinite(priority) ? priority : 0,
        trigger_type: triggerType,
        conditions,
        actions: cleanedActions,
      };
      if (initial) {
        await githubIntegrationService.updateProjectAutomationRule(workspaceSlug, projectId, initial.id, payload);
        setToast({ type: "success", title: "Automation rule updated" });
      } else {
        await githubIntegrationService.createProjectAutomationRule(workspaceSlug, projectId, payload);
        setToast({ type: "success", title: "Automation rule created" });
      }
      onSaved();
    } catch (error) {
      setToast({
        type: "error",
        title: "Couldn't save rule",
        message: (error as { error?: string })?.error,
      });
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="space-y-4 rounded-md border border-subtle bg-layer-1 p-4">
      <div className="text-body-sm-medium text-primary">{initial ? "Edit automation rule" : "New automation rule"}</div>

      <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
        <label className="space-y-1 md:col-span-2">
          <span className="block text-body-xs-medium text-secondary">Name</span>
          <input
            className={`${fieldClassName} w-full`}
            placeholder="e.g. Move to QA when checks pass"
            value={name}
            onChange={(event) => setName(event.target.value)}
          />
        </label>
        <label className="space-y-1">
          <span className="block text-body-xs-medium text-secondary">Priority</span>
          <input
            type="number"
            className={`${fieldClassName} w-full`}
            value={priority}
            onChange={(event) => setPriority(Number(event.target.value))}
          />
        </label>
      </div>

      <div className="flex flex-wrap items-center gap-4">
        <label className="space-y-1">
          <span className="block text-body-xs-medium text-secondary">Trigger</span>
          <select
            className={fieldClassName}
            value={triggerType}
            onChange={(event) => setTriggerType(event.target.value)}
          >
            {triggers.map((trigger) => (
              <option key={trigger.value} value={trigger.value}>
                {trigger.label}
              </option>
            ))}
          </select>
        </label>
        <label className="mt-5 flex items-center gap-2 text-body-xs-regular text-primary">
          <input type="checkbox" checked={enabled} onChange={(event) => setEnabled(event.target.checked)} />
          Enabled
        </label>
      </div>

      <div className="space-y-2 border-t border-subtle pt-3">
        <div className="text-body-xs-medium text-secondary">Conditions (optional, all must match)</div>
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
          <label className="space-y-1">
            <span className="block text-body-xs-regular text-tertiary">Repository</span>
            <select
              className={`${fieldClassName} w-full`}
              value={repositoryId}
              onChange={(event) => setRepositoryId(event.target.value)}
            >
              <option value="">Any repository</option>
              {options.repositories.map((repo) => (
                <option key={repo.id} value={repo.id}>
                  {repo.full_name}
                </option>
              ))}
            </select>
          </label>
          <div className="space-y-1">
            <span className="block text-body-xs-regular text-tertiary">Base branch</span>
            <div className="flex items-center gap-2">
              <input
                className={`${fieldClassName} flex-1`}
                placeholder="e.g. main or release/.*"
                value={baseBranch}
                onChange={(event) => setBaseBranch(event.target.value)}
              />
              <label className="flex items-center gap-1 text-body-xs-regular text-tertiary">
                <input
                  type="checkbox"
                  checked={baseBranchIsRegex}
                  onChange={(event) => setBaseBranchIsRegex(event.target.checked)}
                />
                regex
              </label>
            </div>
          </div>
          <label className="space-y-1">
            <span className="block text-body-xs-regular text-tertiary">
              {triggerType === "pr_label_added" || triggerType === "pr_label_removed"
                ? "Added or removed label"
                : "Label present on PR"}
            </span>
            <input
              className={`${fieldClassName} w-full`}
              placeholder="e.g. urgent"
              value={labelName}
              onChange={(event) => setLabelName(event.target.value)}
            />
          </label>
          <label className="space-y-1">
            <span className="block text-body-xs-regular text-tertiary">Author GitHub login</span>
            <input
              className={`${fieldClassName} w-full`}
              placeholder="e.g. octocat"
              value={authorLogin}
              onChange={(event) => setAuthorLogin(event.target.value)}
            />
          </label>
          <label className="space-y-1 md:col-span-2">
            <span className="block text-body-xs-regular text-tertiary">Required PR labels (comma-separated)</span>
            <input
              className={`${fieldClassName} w-full`}
              placeholder="e.g. backend, needs-review"
              value={labelsCsv}
              onChange={(event) => setLabelsCsv(event.target.value)}
            />
          </label>
        </div>
      </div>

      <div className="space-y-2 border-t border-subtle pt-3">
        <div className="flex items-center justify-between">
          <span className="text-body-xs-medium text-secondary">Actions</span>
          <button
            type="button"
            className="text-body-xs-medium text-accent-primary hover:underline"
            onClick={() => setActions((items) => [...items, defaultAction(options)])}
          >
            + Add action
          </button>
        </div>
        <div className="space-y-2">
          {actions.map((action) => (
            <div key={action.key} className="flex flex-wrap items-start gap-2 rounded-md border border-subtle p-2">
              <select
                className={fieldClassName}
                value={action.type}
                onChange={(event) => changeActionType(action.key, event.target.value as TAutomationRuleAction["type"])}
              >
                {actionTypes.map((item) => (
                  <option key={item.value} value={item.value}>
                    {item.label}
                  </option>
                ))}
              </select>

              {action.type === "set_state" && (
                <select
                  className={fieldClassName}
                  value={action.state_id ?? ""}
                  onChange={(event) => updateAction(action.key, { state_id: event.target.value })}
                >
                  <option value="">Select state</option>
                  {options.states.map((state) => (
                    <option key={state.id} value={state.id}>
                      {state.name}
                    </option>
                  ))}
                </select>
              )}

              {action.type === "add_label" && (
                <div className="flex flex-wrap items-center gap-2">
                  <select
                    className={fieldClassName}
                    value={action.label_id ?? ""}
                    onChange={(event) =>
                      updateAction(action.key, {
                        label_id: event.target.value || undefined,
                        label_name: event.target.value ? undefined : action.label_name,
                      })
                    }
                  >
                    <option value="">Create or match by name…</option>
                    {options.labels.map((label) => (
                      <option key={label.id} value={label.id}>
                        {label.name}
                      </option>
                    ))}
                  </select>
                  {!action.label_id && (
                    <input
                      className={fieldClassName}
                      placeholder="Label name"
                      value={action.label_name ?? ""}
                      onChange={(event) => updateAction(action.key, { label_name: event.target.value })}
                    />
                  )}
                </div>
              )}

              {action.type === "assign" && (
                <select
                  className={fieldClassName}
                  value={action.assignee_id ?? "pr_author"}
                  onChange={(event) => updateAction(action.key, { assignee_id: event.target.value })}
                >
                  <option value="pr_author">PR author</option>
                  {options.members.map((member) => (
                    <option key={member.id} value={member.id}>
                      {member.display_name}
                    </option>
                  ))}
                </select>
              )}

              {action.type === "comment" && (
                <textarea
                  className={`${fieldClassName} min-w-[260px] flex-1`}
                  rows={2}
                  placeholder="Comment text (variables: {pr_number}, {pr_title}, {pr_url}, {author}, {repo})"
                  value={action.body ?? ""}
                  onChange={(event) => updateAction(action.key, { body: event.target.value })}
                />
              )}

              {action.type === "add_to_cycle" && (
                <select
                  className={fieldClassName}
                  value={action.cycle_id ?? ""}
                  onChange={(event) => updateAction(action.key, { cycle_id: event.target.value })}
                >
                  <option value="">Select cycle</option>
                  {options.cycles.map((cycle) => (
                    <option key={cycle.id} value={cycle.id}>
                      {cycle.name}
                    </option>
                  ))}
                </select>
              )}

              {action.type === "add_to_module" && (
                <select
                  className={fieldClassName}
                  value={action.module_id ?? ""}
                  onChange={(event) => updateAction(action.key, { module_id: event.target.value })}
                >
                  <option value="">Select module</option>
                  {options.modules.map((mod) => (
                    <option key={mod.id} value={mod.id}>
                      {mod.name}
                    </option>
                  ))}
                </select>
              )}

              {actions.length > 1 && (
                <button
                  type="button"
                  className="ml-auto text-body-xs-medium text-danger-primary hover:underline"
                  onClick={() => setActions((items) => items.filter((item) => item.key !== action.key))}
                >
                  Remove
                </button>
              )}
            </div>
          ))}
        </div>
      </div>

      <div className="flex items-center gap-2 pt-2">
        <Button
          variant="primary"
          size="sm"
          stretch="auto"
          loading={saving}
          label={initial ? "Update rule" : "Create rule"}
          onClick={() => void handleSubmit()}
        />
        <Button variant="secondary" size="sm" stretch="auto" label="Cancel" onClick={onCancel} />
      </div>
    </div>
  );
}

function ExecutionLogPanel(props: {
  workspaceSlug: string;
  projectId: string;
  rules: TProjectAutomationRule[];
  triggerLabels: Record<string, string>;
}) {
  const { workspaceSlug, projectId, rules, triggerLabels } = props;
  const [ruleFilter, setRuleFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState("");

  const { data, isLoading, mutate } = useSWR(
    `GITHUB_AUTOMATION_EXECUTIONS_${projectId}_${ruleFilter}_${statusFilter}`,
    () =>
      githubIntegrationService.getProjectAutomationExecutions(workspaceSlug, projectId, {
        rule_id: ruleFilter || undefined,
        status: statusFilter || undefined,
        limit: 50,
      })
  );

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <select className={fieldClassName} value={ruleFilter} onChange={(event) => setRuleFilter(event.target.value)}>
          <option value="">All rules</option>
          {rules.map((rule) => (
            <option key={rule.id} value={rule.id}>
              {rule.name}
            </option>
          ))}
        </select>
        <select
          className={fieldClassName}
          value={statusFilter}
          onChange={(event) => setStatusFilter(event.target.value)}
        >
          <option value="">All statuses</option>
          <option value="succeeded">Succeeded</option>
          <option value="failed">Failed</option>
          <option value="skipped">Skipped</option>
        </select>
        <Button variant="secondary" size="sm" stretch="auto" label="Refresh" onClick={() => void mutate()} />
      </div>

      {isLoading && <div className="h-20 animate-pulse rounded-md bg-layer-1" />}
      {!isLoading && data && data.executions.length === 0 && (
        <div className="rounded-md border border-subtle p-4 text-body-xs-regular text-tertiary">
          No automation runs recorded yet.
        </div>
      )}
      {!isLoading && data && data.executions.length > 0 && (
        <div className="overflow-x-auto rounded-md border border-subtle">
          <table className="w-full text-left text-body-xs-regular">
            <thead className="border-b border-subtle bg-layer-1 text-tertiary">
              <tr>
                <th className="px-3 py-2 font-medium">Rule</th>
                <th className="px-3 py-2 font-medium">Trigger</th>
                <th className="px-3 py-2 font-medium">Work item</th>
                <th className="px-3 py-2 font-medium">Status</th>
                <th className="px-3 py-2 font-medium">Details</th>
                <th className="px-3 py-2 font-medium">Time</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-subtle">
              {data.executions.map((exec) => (
                <tr key={exec.id}>
                  <td className="px-3 py-2 text-primary">{exec.rule_name}</td>
                  <td className="px-3 py-2 text-secondary">
                    {triggerLabels[exec.trigger_event] ?? exec.trigger_event}
                  </td>
                  <td className="px-3 py-2 text-secondary">{exec.issue ? exec.issue.key : "—"}</td>
                  <td className="px-3 py-2">
                    <span
                      className={`inline-block rounded px-1.5 py-0.5 text-caption-sm-medium ${STATUS_BADGE[exec.status]}`}
                    >
                      {exec.status}
                    </span>
                  </td>
                  <td className="px-3 py-2 text-tertiary">
                    {exec.error ? (
                      <span className="text-danger-primary">{exec.error}</span>
                    ) : (
                      <span>
                        {exec.actions_applied.length} action{exec.actions_applied.length === 1 ? "" : "s"}
                      </span>
                    )}
                  </td>
                  <td className="px-3 py-2 whitespace-nowrap text-tertiary">
                    {new Date(exec.executed_at).toLocaleString()}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function ProjectAutomationsPanel(props: { workspaceSlug: string; projectId: string }) {
  const { workspaceSlug, projectId } = props;
  const { data, error, mutate } = useSWR(`GITHUB_AUTOMATION_RULES_${projectId}`, () =>
    githubIntegrationService.getProjectAutomationRules(workspaceSlug, projectId)
  );
  const [tab, setTab] = useState<"rules" | "executions">("rules");
  const [creating, setCreating] = useState(false);
  const [editingRule, setEditingRule] = useState<TProjectAutomationRule | null>(null);

  if (error) {
    return (
      <div className="border-t border-subtle p-4 text-body-xs-regular text-tertiary">
        Only project or workspace admins can manage automation rules for this project.
      </div>
    );
  }
  if (!data) return <div className="h-24 animate-pulse border-t border-subtle bg-layer-1" />;

  const triggerLabels: Record<string, string> = Object.fromEntries(
    data.triggers.map((item) => [item.value, item.label])
  );

  const toggleEnabled = async (rule: TProjectAutomationRule) => {
    try {
      await githubIntegrationService.updateProjectAutomationRule(workspaceSlug, projectId, rule.id, {
        enabled: !rule.enabled,
      });
      await mutate();
    } catch (err) {
      setToast({
        type: "error",
        title: "Couldn't update rule",
        message: (err as { error?: string })?.error,
      });
    }
  };

  const deleteRule = async (rule: TProjectAutomationRule) => {
    try {
      await githubIntegrationService.deleteProjectAutomationRule(workspaceSlug, projectId, rule.id);
      setToast({ type: "success", title: "Automation rule deleted" });
      await mutate();
    } catch (err) {
      setToast({
        type: "error",
        title: "Couldn't delete rule",
        message: (err as { error?: string })?.error,
      });
    }
  };

  return (
    <div className="space-y-4 border-t border-subtle p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <button
            type="button"
            className={`rounded-md px-3 py-1 text-body-xs-medium ${
              tab === "rules" ? "bg-accent-subtle text-accent-primary" : "text-secondary hover:bg-layer-1"
            }`}
            onClick={() => setTab("rules")}
          >
            Rules ({data.rules.length})
          </button>
          <button
            type="button"
            className={`rounded-md px-3 py-1 text-body-xs-medium ${
              tab === "executions" ? "bg-accent-subtle text-accent-primary" : "text-secondary hover:bg-layer-1"
            }`}
            onClick={() => setTab("executions")}
          >
            Execution log
          </button>
        </div>
        {tab === "rules" && !creating && !editingRule && (
          <Button variant="primary" size="sm" stretch="auto" label="+ New rule" onClick={() => setCreating(true)} />
        )}
      </div>

      {tab === "rules" && (
        <div className="space-y-3">
          {creating && (
            <RuleEditorForm
              workspaceSlug={workspaceSlug}
              projectId={projectId}
              triggers={data.triggers}
              actionTypes={data.action_types}
              options={data.options}
              onCancel={() => setCreating(false)}
              onSaved={() => {
                setCreating(false);
                void mutate();
              }}
            />
          )}

          {editingRule && (
            <RuleEditorForm
              key={editingRule.id}
              workspaceSlug={workspaceSlug}
              projectId={projectId}
              initial={editingRule}
              triggers={data.triggers}
              actionTypes={data.action_types}
              options={data.options}
              onCancel={() => setEditingRule(null)}
              onSaved={() => {
                setEditingRule(null);
                void mutate();
              }}
            />
          )}

          {data.rules.length === 0 && !creating && (
            <div className="rounded-md border border-subtle p-4 text-body-xs-regular text-tertiary">
              No automation rules yet. Create a rule to run actions on linked work items when pull requests, labels,
              reviews, or checks change.
            </div>
          )}

          {data.rules.length > 0 && (
            <div className="divide-y divide-subtle rounded-md border border-subtle">
              {data.rules.map((rule) => {
                const conditionSummary = summarizeConditions(rule.conditions, data.options.repositories);
                return (
                  <div key={rule.id} className="flex flex-wrap items-start justify-between gap-3 p-3">
                    <div className="min-w-0 space-y-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <input
                          type="checkbox"
                          checked={rule.enabled}
                          onChange={() => void toggleEnabled(rule)}
                          aria-label={`Enable ${rule.name}`}
                        />
                        <span className="text-body-sm-medium text-primary">{rule.name}</span>
                        <span className="rounded bg-layer-2 px-1.5 py-0.5 text-caption-sm-medium text-secondary">
                          {triggerLabels[rule.trigger_type] ?? rule.trigger_type}
                        </span>
                      </div>
                      {conditionSummary.length > 0 && (
                        <div className="text-body-xs-regular text-tertiary">When {conditionSummary.join(" · ")}</div>
                      )}
                      <div className="text-body-xs-regular text-secondary">
                        Then: {rule.actions.map((action) => summarizeAction(action, data.options)).join("; ")}
                      </div>
                    </div>
                    <div className="flex items-center gap-3">
                      <button
                        type="button"
                        className="text-body-xs-medium text-accent-primary hover:underline"
                        onClick={() => {
                          setCreating(false);
                          setEditingRule(rule);
                        }}
                      >
                        Edit
                      </button>
                      <button
                        type="button"
                        className="text-body-xs-medium text-danger-primary hover:underline"
                        onClick={() => void deleteRule(rule)}
                      >
                        Delete
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}

      {tab === "executions" && (
        <ExecutionLogPanel
          workspaceSlug={workspaceSlug}
          projectId={projectId}
          rules={data.rules}
          triggerLabels={triggerLabels}
        />
      )}
    </div>
  );
}

export function GitHubAutomationRules({ workspaceSlug }: { workspaceSlug: string }) {
  const { data } = useSWR(`GITHUB_AUTOMATION_SUMMARY_${workspaceSlug}`, () =>
    githubIntegrationService.getAutomationSummary(workspaceSlug)
  );
  const [openProject, setOpenProject] = useState<string | null>(null);
  if (!data) return null;

  return (
    <section className="space-y-4">
      <div>
        <h4 className="text-h6-medium text-primary">Automations engine</h4>
        <p className="text-body-sm-regular text-tertiary">
          Create project-scoped rules with conditions and actions for pull requests, labels, reviews, and checks, and
          inspect their execution log.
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
              </div>
              <Button
                variant="secondary"
                size="sm"
                stretch="auto"
                label={openProject === project.id ? "Close" : "Manage rules"}
                onClick={() => setOpenProject((current) => (current === project.id ? null : project.id))}
              />
            </div>
            {openProject === project.id && (
              <ProjectAutomationsPanel workspaceSlug={workspaceSlug} projectId={project.id} />
            )}
          </div>
        ))}
      </div>
    </section>
  );
}
