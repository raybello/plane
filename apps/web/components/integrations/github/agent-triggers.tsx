/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useState } from "react";
import useSWR from "swr";
import { Button } from "@makeplane/propel/components/button";
import { setToast } from "@plane/blocks/toast";
import { cn } from "@plane/utils";
// services
import { githubIntegrationService } from "@/services/integrations/github-integration.service";
// local
import type {
  TAgentDispatch,
  TAgentDispatchStatus,
  TAgentEventName,
  TAgentSubscription,
  TAgentSubscriptionPayload,
  TAgentTargetType,
  TAgentTriggerSettings,
  TAgentTriggersOverview,
} from "./types";

/** 16px text on touch screens so iOS Safari doesn't zoom into the field, and taller touch targets. */
const inputClassName =
  "h-8 w-full min-w-0 rounded-md border border-subtle bg-layer-2 px-2.5 text-body-sm-regular text-primary placeholder:text-placeholder focus:border-accent-strong focus:outline-none pointer-coarse:h-10 pointer-coarse:text-[16px]";
const checkRowClassName =
  "flex min-h-6 cursor-pointer items-center gap-2 text-body-sm-regular text-secondary pointer-coarse:min-h-10";
const checkboxClassName = "size-4 shrink-0";

const EVENT_LABELS: Record<TAgentEventName, string> = {
  "checks.failed": "Checks failed",
  "review.changes_requested": "Changes requested",
  "review.comment": "Review comment",
  "pr.merge_conflict": "Merge conflict",
  "work_item.assigned_to_agent": "Assigned to an agent",
  "work_item.commented": "Work item comment",
};

const TARGET_LABELS: Record<TAgentTargetType, string> = {
  webhook: "Signed HTTPS webhook",
  repository_dispatch: "GitHub repository_dispatch",
  workflow_dispatch: "GitHub workflow_dispatch",
};

const STATUS_BADGE: Record<TAgentDispatchStatus, string> = {
  queued: "bg-layer-2 text-secondary",
  sending: "bg-layer-2 text-secondary",
  delivered: "bg-success-subtle text-success-primary",
  failed: "bg-warning-subtle text-warning-primary",
  dead: "bg-danger-subtle text-danger-primary",
  skipped: "bg-layer-2 text-tertiary",
};

function errorMessage(err: unknown): string | undefined {
  return (err as { error?: string })?.error;
}

function formatTime(value: string | null): string {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}

function splitList(value: string): string[] {
  return value
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);
}

function targetSummary(sub: TAgentSubscription): string {
  const target = sub.target;
  if (sub.target_type === "webhook") return target.url ?? "";
  const repo = target.repository || "the PR's repository";
  if (sub.target_type === "repository_dispatch") return `${repo} · event ${target.event_type ?? "plane-agent"}`;
  return `${repo} · ${target.workflow ?? ""} @ ${target.ref || "PR head branch"}`;
}

function Field(props: { label: string; hint?: string; children: React.ReactNode; className?: string }) {
  return (
    <label className={cn("block min-w-0 space-y-1", props.className)}>
      <span className="text-body-xs-medium text-secondary">{props.label}</span>
      {props.children}
      {props.hint && <span className="block text-body-xs-regular text-tertiary">{props.hint}</span>}
    </label>
  );
}

// --- loop-guard settings ------------------------------------------------------------------

function TriggerSettingsForm(props: {
  workspaceSlug: string;
  projectId: string;
  settings: TAgentTriggerSettings;
  onSaved: () => void;
}) {
  const { workspaceSlug, projectId, settings, onSaved } = props;
  const [maxDispatches, setMaxDispatches] = useState(String(settings.max_dispatches));
  const [cooldown, setCooldown] = useState(String(settings.cooldown_seconds));
  const [label, setLabel] = useState(settings.needs_human_label);
  const [busy, setBusy] = useState(false);

  const save = async (patch: Partial<TAgentTriggerSettings>) => {
    setBusy(true);
    try {
      await githubIntegrationService.updateAgentTriggerSettings(workspaceSlug, projectId, patch);
      setToast({ type: "success", title: "Agent trigger settings saved" });
      onSaved();
    } catch (err) {
      setToast({ type: "error", title: "Couldn't save settings", message: errorMessage(err) });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-4 rounded-lg border border-subtle bg-layer-1 p-4">
      <label className={checkRowClassName}>
        <input
          type="checkbox"
          className={checkboxClassName}
          aria-label="Send agent events for this project"
          checked={settings.enabled}
          disabled={busy}
          onChange={(event) => void save({ enabled: event.target.checked })}
        />
        <span>
          <span className="text-body-sm-medium text-primary">Send agent events for this project</span>
          <span className="block text-body-xs-regular text-tertiary">
            Off by default. While off, nothing below is delivered.
          </span>
        </span>
      </label>
      <div className="grid gap-3 sm:grid-cols-3">
        <Field label="Automatic runs before a person steps in" hint="Per pull request, or per work item.">
          <input
            className={inputClassName}
            type="number"
            inputMode="numeric"
            min={1}
            max={50}
            value={maxDispatches}
            onChange={(event) => setMaxDispatches(event.target.value)}
          />
        </Field>
        <Field label="Cooldown (seconds)" hint="Minimum time between two automatic runs.">
          <input
            className={inputClassName}
            type="number"
            inputMode="numeric"
            min={0}
            value={cooldown}
            onChange={(event) => setCooldown(event.target.value)}
          />
        </Field>
        <Field label="Label when the cap is reached" hint="Created in the project if it's missing.">
          <input className={inputClassName} value={label} onChange={(event) => setLabel(event.target.value)} />
        </Field>
      </div>
      <div className="flex justify-end">
        <Button
          variant="secondary"
          size="sm"
          stretch="auto"
          loading={busy}
          label="Save loop guards"
          onClick={() =>
            void save({
              max_dispatches: Number(maxDispatches),
              cooldown_seconds: Number(cooldown),
              needs_human_label: label,
            })
          }
        />
      </div>
    </div>
  );
}

// --- subscription form --------------------------------------------------------------------

function SubscriptionForm(props: {
  workspaceSlug: string;
  projectId: string;
  overview: TAgentTriggersOverview;
  initial: TAgentSubscription | null;
  onCancel: () => void;
  onSaved: (sub: TAgentSubscription) => void;
}) {
  const { workspaceSlug, projectId, overview, initial, onCancel, onSaved } = props;
  const [name, setName] = useState(initial?.name ?? "");
  const [events, setEvents] = useState<TAgentEventName[]>(initial?.events ?? ["checks.failed"]);
  const [targetType, setTargetType] = useState<TAgentTargetType>(initial?.target_type ?? "webhook");
  const [url, setUrl] = useState(initial?.target.url ?? "");
  const [repository, setRepository] = useState(initial?.target.repository ?? "");
  const [eventType, setEventType] = useState(initial?.target.event_type ?? "plane-agent");
  const [workflow, setWorkflow] = useState(initial?.target.workflow ?? "");
  const [ref, setRef] = useState(initial?.target.ref ?? "");
  const [secret, setSecret] = useState("");
  const [rotate, setRotate] = useState(false);
  const [repositories, setRepositories] = useState((initial?.filters.repositories ?? []).join(", "));
  const [branches, setBranches] = useState((initial?.filters.base_branches ?? []).join(", "));
  const [labels, setLabels] = useState((initial?.filters.labels ?? []).join(", "));
  const [agentOnly, setAgentOnly] = useState(initial?.filters.agent_only ?? false);
  const [agentIds, setAgentIds] = useState<string[]>(initial?.filters.agent_ids ?? []);
  const [busy, setBusy] = useState(false);

  const toggleEvent = (event: TAgentEventName) =>
    setEvents((current) => (current.includes(event) ? current.filter((item) => item !== event) : [...current, event]));
  const toggleAgent = (id: string) =>
    setAgentIds((current) => (current.includes(id) ? current.filter((item) => item !== id) : [...current, id]));

  const submit = async () => {
    const target =
      targetType === "webhook"
        ? { url }
        : targetType === "repository_dispatch"
          ? { repository, event_type: eventType }
          : { repository, workflow, ref };
    const payload: TAgentSubscriptionPayload = {
      name,
      events,
      target_type: targetType,
      target,
      filters: {
        repositories: splitList(repositories),
        base_branches: splitList(branches),
        labels: splitList(labels),
        agent_only: agentOnly,
        agent_ids: agentIds,
      },
    };
    if (targetType === "webhook" && secret.trim()) payload.secret = secret.trim();
    if (targetType === "webhook" && rotate) payload.rotate_secret = true;
    setBusy(true);
    try {
      const saved = initial
        ? await githubIntegrationService.updateAgentSubscription(workspaceSlug, projectId, initial.id, payload)
        : await githubIntegrationService.createAgentSubscription(workspaceSlug, projectId, payload);
      onSaved(saved);
    } catch (err) {
      setToast({ type: "error", title: "Couldn't save the trigger", message: errorMessage(err) });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-4 rounded-lg border border-subtle bg-layer-1 p-4">
      <div className="text-body-sm-medium text-primary">{initial ? `Edit ${initial.name}` : "New agent trigger"}</div>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Name">
          <input
            className={inputClassName}
            placeholder="Claude on failing checks"
            value={name}
            onChange={(event) => setName(event.target.value)}
          />
        </Field>
        <Field label="Deliver to">
          <select
            className={inputClassName}
            value={targetType}
            onChange={(event) => setTargetType(event.target.value as TAgentTargetType)}
          >
            {overview.target_types.map((type) => (
              <option key={type} value={type}>
                {TARGET_LABELS[type]}
              </option>
            ))}
          </select>
        </Field>
      </div>

      <fieldset className="space-y-1">
        <legend className="text-body-xs-medium text-secondary">Events</legend>
        <div className="grid gap-x-4 sm:grid-cols-2 lg:grid-cols-3">
          {overview.events.map((event) => (
            <label key={event} className={checkRowClassName}>
              <input
                type="checkbox"
                className={checkboxClassName}
                checked={events.includes(event)}
                onChange={() => toggleEvent(event)}
              />
              <span className="min-w-0">
                {EVENT_LABELS[event]} <code className="text-body-xs-regular text-tertiary">{event}</code>
              </span>
            </label>
          ))}
        </div>
      </fieldset>

      {targetType === "webhook" ? (
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="HTTPS URL" hint="Plane POSTs JSON signed with HMAC-SHA256 in X-Plane-Agent-Signature-256.">
            <input
              className={inputClassName}
              type="url"
              inputMode="url"
              placeholder="https://agents.example.com/plane"
              value={url}
              onChange={(event) => setUrl(event.target.value)}
            />
          </Field>
          <Field
            label="Signing secret"
            hint={
              initial?.has_secret
                ? "Stored encrypted. Leave empty to keep it, or tick rotate."
                : "Leave empty to generate one; it's shown once."
            }
          >
            <input
              className={inputClassName}
              type="password"
              autoComplete="new-password"
              value={secret}
              onChange={(event) => setSecret(event.target.value)}
            />
          </Field>
          {initial?.has_secret && (
            <label className={checkRowClassName}>
              <input
                type="checkbox"
                className={checkboxClassName}
                checked={rotate}
                onChange={(event) => setRotate(event.target.checked)}
              />
              Generate a new secret
            </label>
          )}
        </div>
      ) : (
        <div className="grid gap-3 sm:grid-cols-3">
          <Field label="Repository" hint="Empty: the pull request's repository.">
            <select
              className={inputClassName}
              value={repository}
              onChange={(event) => setRepository(event.target.value)}
            >
              <option value="">The PR's repository</option>
              {overview.repositories.map((repo) => (
                <option key={repo} value={repo}>
                  {repo}
                </option>
              ))}
            </select>
          </Field>
          {targetType === "repository_dispatch" ? (
            <Field label="event_type" hint="Match it in on.repository_dispatch.types.">
              <input
                className={inputClassName}
                value={eventType}
                onChange={(event) => setEventType(event.target.value)}
              />
            </Field>
          ) : (
            <>
              <Field label="Workflow file" hint="Declares the inputs plane_event, plane_work_item, plane_payload.">
                <input
                  className={inputClassName}
                  placeholder="agent.yml"
                  value={workflow}
                  onChange={(event) => setWorkflow(event.target.value)}
                />
              </Field>
              <Field label="Ref" hint="Empty: the PR's head branch, else the default branch.">
                <input className={inputClassName} value={ref} onChange={(event) => setRef(event.target.value)} />
              </Field>
            </>
          )}
        </div>
      )}

      <fieldset className="space-y-3 border-t border-subtle pt-3">
        <legend className="text-body-xs-medium text-secondary">Filters (optional)</legend>
        <div className="grid gap-3 sm:grid-cols-3">
          <Field label="Repositories" hint="Comma separated, owner/name. Only checked for PR events.">
            <input
              className={inputClassName}
              placeholder="acme/web"
              list="agent-trigger-repositories"
              value={repositories}
              onChange={(event) => setRepositories(event.target.value)}
            />
            <datalist id="agent-trigger-repositories">
              {overview.repositories.map((repo) => (
                <option key={repo} value={repo} />
              ))}
            </datalist>
          </Field>
          <Field label="Base branches" hint="Comma separated, for example main.">
            <input className={inputClassName} value={branches} onChange={(event) => setBranches(event.target.value)} />
          </Field>
          <Field label="Labels" hint="Work item or PR label, any of them.">
            <input className={inputClassName} value={labels} onChange={(event) => setLabels(event.target.value)} />
          </Field>
        </div>
        <label className={checkRowClassName}>
          <input
            type="checkbox"
            className={checkboxClassName}
            checked={agentOnly || agentIds.length > 0}
            onChange={(event) => setAgentOnly(event.target.checked)}
          />
          Only PRs and work items of an agent (authored by or assigned to one)
        </label>
        {overview.agents.length > 0 && (
          <div className="flex flex-wrap gap-x-4">
            {overview.agents.map((agent) => (
              <label key={agent.id} className={checkRowClassName}>
                <input
                  type="checkbox"
                  className={checkboxClassName}
                  checked={agentIds.includes(agent.id)}
                  onChange={() => toggleAgent(agent.id)}
                />
                {agent.name}
              </label>
            ))}
          </div>
        )}
      </fieldset>

      <div className="flex flex-wrap justify-end gap-2">
        <Button variant="secondary" size="sm" stretch="auto" disabled={busy} label="Cancel" onClick={onCancel} />
        <Button
          variant="primary"
          size="sm"
          stretch="auto"
          loading={busy}
          disabled={!name.trim() || events.length === 0}
          label={initial ? "Save trigger" : "Add trigger"}
          onClick={() => void submit()}
        />
      </div>
    </div>
  );
}

// --- dispatch log -------------------------------------------------------------------------

export function GitHubAgentDispatchLog(props: {
  workspaceSlug: string;
  projectId?: string;
  failedOnly?: boolean;
  title: string;
  description: string;
}) {
  const { workspaceSlug, projectId, failedOnly, title, description } = props;
  const [status, setStatus] = useState(failedOnly ? "failed,dead" : "");
  const [page, setPage] = useState(1);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [replayingAll, setReplayingAll] = useState(false);
  const { data, error, mutate, isValidating } = useSWR(
    `GITHUB_AGENT_DISPATCHES_${workspaceSlug}_${projectId ?? "all"}_${status}_${page}`,
    () => githubIntegrationService.listAgentDispatches(workspaceSlug, { project_id: projectId, status, page })
  );

  const replay = async (dispatch: TAgentDispatch) => {
    setBusyId(dispatch.id);
    try {
      await githubIntegrationService.replayAgentDispatch(workspaceSlug, dispatch.id);
      setToast({ type: "success", title: "Dispatch queued again" });
      await mutate();
    } catch (err) {
      setToast({ type: "error", title: "Couldn't replay", message: errorMessage(err) });
    } finally {
      setBusyId(null);
    }
  };

  const replayAll = async () => {
    setReplayingAll(true);
    try {
      const result = await githubIntegrationService.replayFailedAgentDispatches(workspaceSlug, projectId);
      setToast({ type: "success", title: `Queued ${result.replayed} dispatch(es) again` });
      await mutate();
    } catch (err) {
      setToast({ type: "error", title: "Couldn't replay", message: errorMessage(err) });
    } finally {
      setReplayingAll(false);
    }
  };

  const rows = data?.results ?? [];
  const hasFailed = rows.some((row) => row.status === "failed" || row.status === "dead");

  return (
    <section className="space-y-3">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h4 className="text-h6-medium text-primary">{title}</h4>
          <p className="text-body-sm-regular text-tertiary">{description}</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {!failedOnly && (
            <select
              aria-label="Filter by status"
              className={cn(inputClassName, "w-auto")}
              value={status}
              onChange={(event) => {
                setStatus(event.target.value);
                setPage(1);
              }}
            >
              <option value="">All statuses</option>
              <option value="delivered">Delivered</option>
              <option value="failed,dead">Failed</option>
              <option value="skipped">Skipped by a guard</option>
              <option value="queued,sending">In flight</option>
            </select>
          )}
          <Button
            variant="secondary"
            size="sm"
            stretch="auto"
            loading={isValidating}
            label="Refresh"
            onClick={() => void mutate()}
          />
          {hasFailed && (
            <Button
              variant="primary"
              size="sm"
              stretch="auto"
              loading={replayingAll}
              label="Replay failed"
              onClick={() => void replayAll()}
            />
          )}
        </div>
      </div>

      {error ? (
        <div className="text-body-sm-regular text-danger-primary">Couldn't load agent dispatches.</div>
      ) : !data ? (
        <div className="h-20 animate-pulse rounded-lg bg-layer-1" />
      ) : rows.length === 0 ? (
        <div className="rounded-lg border border-subtle bg-layer-1 px-4 py-3 text-body-sm-regular text-tertiary">
          {failedOnly ? "No failed agent dispatches." : "No agent dispatches yet."}
        </div>
      ) : (
        <ul className="divide-y divide-subtle rounded-lg border border-subtle bg-layer-1">
          {rows.map((row) => (
            <li key={row.id} className="flex flex-wrap items-start justify-between gap-3 p-3 sm:p-4">
              <div className="min-w-0 flex-1 space-y-1">
                <div className="flex flex-wrap items-center gap-2 text-body-sm-medium text-primary">
                  <span
                    className={cn("rounded px-1.5 py-0.5 text-body-xs-medium capitalize", STATUS_BADGE[row.status])}
                  >
                    {row.status}
                  </span>
                  <span>{EVENT_LABELS[row.event] ?? row.event}</span>
                  {row.work_item && <span className="text-secondary">{row.work_item.identifier}</span>}
                  {row.pull_request?.url && (
                    <a
                      href={row.pull_request.url}
                      target="_blank"
                      rel="noreferrer"
                      className="text-body-xs-medium text-accent-primary hover:underline"
                    >
                      {row.pull_request.repository}#{row.pull_request.number}
                    </a>
                  )}
                </div>
                <div className="text-body-xs-regular break-words text-tertiary">
                  {row.subscription.name} · {row.manual ? "manual re-run" : `automatic run ${row.attempt_number}`} ·{" "}
                  {row.attempts} attempt{row.attempts === 1 ? "" : "s"}
                  {row.response_status ? ` · HTTP ${row.response_status}` : ""} · {formatTime(row.created_at)}
                </div>
                {(row.last_error || row.reason) && (
                  <div
                    className={cn(
                      "text-body-xs-regular break-words",
                      row.last_error ? "font-mono text-danger-primary" : "text-tertiary"
                    )}
                  >
                    {row.last_error || row.reason}
                  </div>
                )}
              </div>
              {row.can_replay && row.status !== "delivered" && (
                <Button
                  variant="secondary"
                  size="sm"
                  stretch="auto"
                  loading={busyId === row.id}
                  label="Replay"
                  onClick={() => void replay(row)}
                />
              )}
            </li>
          ))}
        </ul>
      )}

      {data && data.total_pages > 1 && (
        <div className="flex items-center justify-end gap-2 text-body-xs-regular text-tertiary">
          <Button
            variant="ghost"
            size="sm"
            stretch="auto"
            disabled={page <= 1}
            label="Previous"
            onClick={() => setPage((value) => value - 1)}
          />
          <span>
            Page {data.page} of {data.total_pages}
          </span>
          <Button
            variant="ghost"
            size="sm"
            stretch="auto"
            disabled={page >= data.total_pages}
            label="Next"
            onClick={() => setPage((value) => value + 1)}
          />
        </div>
      )}
    </section>
  );
}

// --- project panel ------------------------------------------------------------------------

function ProjectAgentTriggers(props: {
  workspaceSlug: string;
  projectId: string;
  overview: TAgentTriggersOverview;
  settings: TAgentTriggerSettings;
  onChange: () => void;
}) {
  const { workspaceSlug, projectId, overview, settings, onChange } = props;
  const { data, error, mutate } = useSWR(`GITHUB_AGENT_SUBSCRIPTIONS_${projectId}`, () =>
    githubIntegrationService.listAgentSubscriptions(workspaceSlug, projectId)
  );
  const [editing, setEditing] = useState<TAgentSubscription | "new" | null>(null);
  const [newSecret, setNewSecret] = useState<{ name: string; secret: string } | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);

  const saved = (sub: TAgentSubscription) => {
    if (sub.secret) setNewSecret({ name: sub.name, secret: sub.secret });
    setEditing(null);
    setToast({ type: "success", title: "Agent trigger saved" });
    void mutate();
    onChange();
  };

  const toggle = async (sub: TAgentSubscription) => {
    setBusyId(sub.id);
    try {
      await githubIntegrationService.updateAgentSubscription(workspaceSlug, projectId, sub.id, {
        enabled: !sub.enabled,
      });
      await mutate();
    } catch (err) {
      setToast({ type: "error", title: "Couldn't update the trigger", message: errorMessage(err) });
    } finally {
      setBusyId(null);
    }
  };

  const remove = async (sub: TAgentSubscription) => {
    if (!window.confirm(`Delete the agent trigger "${sub.name}" and its delivery log?`)) return;
    setBusyId(sub.id);
    try {
      await githubIntegrationService.deleteAgentSubscription(workspaceSlug, projectId, sub.id);
      await mutate();
      onChange();
    } catch (err) {
      setToast({ type: "error", title: "Couldn't delete the trigger", message: errorMessage(err) });
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div className="space-y-6 border-t border-subtle p-3 sm:p-4">
      <TriggerSettingsForm workspaceSlug={workspaceSlug} projectId={projectId} settings={settings} onSaved={onChange} />

      {newSecret && (
        <div className="space-y-2 rounded-lg border border-warning-subtle bg-layer-1 p-4">
          <div className="text-body-sm-medium text-primary">Signing secret for {newSecret.name}</div>
          <p className="text-body-xs-regular text-tertiary">
            Copy it now; it won't be shown again. Verify each delivery by comparing X-Plane-Agent-Signature-256 with
            sha256= HMAC-SHA256 of the raw body.
          </p>
          <code className="font-mono block rounded bg-layer-2 p-2 text-body-xs-regular break-all text-primary">
            {newSecret.secret}
          </code>
          <div className="flex flex-wrap gap-2">
            <Button
              variant="secondary"
              size="sm"
              stretch="auto"
              label="Copy"
              onClick={() => void navigator.clipboard?.writeText(newSecret.secret)}
            />
            <Button variant="ghost" size="sm" stretch="auto" label="Done" onClick={() => setNewSecret(null)} />
          </div>
        </div>
      )}

      <section className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h5 className="text-body-sm-medium text-primary">Triggers</h5>
          {editing === null && (
            <Button variant="primary" size="sm" stretch="auto" label="Add trigger" onClick={() => setEditing("new")} />
          )}
        </div>
        {editing !== null && (
          <SubscriptionForm
            workspaceSlug={workspaceSlug}
            projectId={projectId}
            overview={overview}
            initial={editing === "new" ? null : editing}
            onCancel={() => setEditing(null)}
            onSaved={saved}
          />
        )}
        {error ? (
          <div className="text-body-sm-regular text-danger-primary">Couldn't load the triggers.</div>
        ) : !data ? (
          <div className="h-16 animate-pulse rounded-lg bg-layer-1" />
        ) : data.length === 0 ? (
          <div className="rounded-lg border border-subtle bg-layer-1 px-4 py-3 text-body-sm-regular text-tertiary">
            No triggers yet. Add one to wake an agent when checks fail or a reviewer asks for changes.
          </div>
        ) : (
          <ul className="divide-y divide-subtle rounded-lg border border-subtle bg-layer-1">
            {data.map((sub) => (
              <li key={sub.id} className="flex flex-col gap-3 p-3 sm:flex-row sm:items-start sm:justify-between sm:p-4">
                <div className="min-w-0 space-y-1 sm:flex-1">
                  <div className="flex flex-wrap items-center gap-2 text-body-sm-medium text-primary">
                    <span className="min-w-0 break-words">{sub.name}</span>
                    {!sub.enabled && (
                      <span className="rounded bg-layer-2 px-1.5 py-0.5 text-body-xs-medium text-tertiary">Off</span>
                    )}
                  </div>
                  <div className="flex flex-wrap gap-1">
                    {sub.events.map((event) => (
                      <span
                        key={event}
                        className="rounded border border-subtle px-1.5 py-0.5 text-body-xs-regular text-secondary"
                      >
                        {EVENT_LABELS[event] ?? event}
                      </span>
                    ))}
                  </div>
                  <div className="text-body-xs-regular wrap-anywhere text-tertiary">
                    {TARGET_LABELS[sub.target_type]} · {targetSummary(sub)}
                  </div>
                </div>
                <div className="flex shrink-0 flex-wrap items-center gap-2">
                  <label className={checkRowClassName}>
                    <input
                      type="checkbox"
                      className={checkboxClassName}
                      aria-label={`Enable ${sub.name}`}
                      checked={sub.enabled}
                      disabled={busyId === sub.id}
                      onChange={() => void toggle(sub)}
                    />
                    On
                  </label>
                  <Button variant="secondary" size="sm" stretch="auto" label="Edit" onClick={() => setEditing(sub)} />
                  <Button
                    variant="ghost"
                    size="sm"
                    stretch="auto"
                    disabled={busyId === sub.id}
                    label="Delete"
                    onClick={() => void remove(sub)}
                  />
                </div>
              </li>
            ))}
          </ul>
        )}
      </section>

      <GitHubAgentDispatchLog
        workspaceSlug={workspaceSlug}
        projectId={projectId}
        title="Recent deliveries"
        description="Every event sent to these triggers, with its status, attempts and loop-guard decisions."
      />
    </div>
  );
}

// --- tab root -----------------------------------------------------------------------------

export function GitHubAgentTriggers({ workspaceSlug }: { workspaceSlug: string }) {
  const { data, error, mutate } = useSWR(`GITHUB_AGENT_TRIGGERS_${workspaceSlug}`, () =>
    githubIntegrationService.getAgentTriggers(workspaceSlug)
  );
  const [openProject, setOpenProject] = useState<string | null>(null);

  if (error) return <div className="text-body-sm-regular text-danger-primary">Couldn't load agent triggers.</div>;
  if (!data) return <div className="h-40 animate-pulse rounded-lg bg-layer-1" />;

  return (
    <section className="space-y-4">
      <div className="max-w-3xl">
        <h4 className="text-h6-medium text-primary">Agent triggers</h4>
        <p className="text-body-sm-regular text-tertiary">
          Wake an AI coding agent when its checks fail, a reviewer asks for changes, a PR has a merge conflict, or a
          work item is assigned to it or commented on. Each event goes to a signed webhook or starts a GitHub Actions
          run, with the work item context included. Loop guards stop runaway retries and hand the item to a person.
        </p>
      </div>
      <div className="divide-y divide-subtle rounded-lg border border-subtle">
        {data.projects.length === 0 && <div className="p-4 text-body-sm-regular text-tertiary">No projects yet.</div>}
        {data.projects.map((project) => {
          const open = openProject === project.id;
          return (
            <div key={project.id}>
              <div className="flex flex-wrap items-center justify-between gap-3 px-3 py-3 sm:px-4">
                <div className="min-w-0">
                  <div className="text-body-sm-medium break-words text-primary">
                    {project.name} <span className="text-tertiary">· {project.identifier}</span>
                  </div>
                  <div className="flex flex-wrap items-center gap-2 text-body-xs-regular text-tertiary">
                    <span
                      className={cn(
                        "rounded px-1.5 py-0.5 text-body-xs-medium",
                        project.settings.enabled ? "bg-success-subtle text-success-primary" : "bg-layer-2 text-tertiary"
                      )}
                    >
                      {project.settings.enabled ? "On" : "Off"}
                    </span>
                    <span>
                      {project.subscription_count} trigger{project.subscription_count === 1 ? "" : "s"}
                    </span>
                    {project.dead_dispatch_count > 0 && (
                      <span className="text-danger-primary">{project.dead_dispatch_count} failed</span>
                    )}
                  </div>
                </div>
                <Button
                  variant="secondary"
                  size="sm"
                  stretch="auto"
                  label={open ? "Close" : "Manage"}
                  onClick={() => setOpenProject(open ? null : project.id)}
                />
              </div>
              {open && (
                <ProjectAgentTriggers
                  workspaceSlug={workspaceSlug}
                  projectId={project.id}
                  overview={data}
                  settings={project.settings}
                  onChange={() => void mutate()}
                />
              )}
            </div>
          );
        })}
      </div>
    </section>
  );
}
