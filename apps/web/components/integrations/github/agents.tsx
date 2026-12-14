/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useState } from "react";
import type { ReactNode } from "react";
import useSWR from "swr";
import { Button } from "@makeplane/propel/components/button";
import { setToast } from "@plane/blocks/toast";
import { cn, copyTextToClipboard } from "@plane/utils";
// services
import { githubIntegrationService } from "@/services/integrations/github-integration.service";
// local
import type { TAgentToken, TAgentTokenScope, TIntegrationAgent } from "./types";

/** 16px text on touch screens so iOS Safari doesn't zoom into the field, and taller touch targets. */
const inputClassName =
  "h-8 w-full min-w-0 rounded-md border border-subtle bg-layer-2 px-2.5 text-body-sm-regular text-primary placeholder:text-placeholder focus:border-accent-strong focus:outline-none pointer-coarse:h-10 pointer-coarse:text-[16px]";
const checkRowClassName =
  "flex min-h-6 cursor-pointer items-center gap-2 text-body-sm-regular text-secondary pointer-coarse:min-h-10";
const checkboxClassName = "size-4 shrink-0";

const SCOPES: { value: TAgentTokenScope; label: string; hint: string }[] = [
  { value: "development", label: "Development", hint: "Branches, PR links, work context, start work" },
  { value: "work_items_read", label: "Read work items", hint: "Work items, states and members" },
  { value: "comments", label: "Comments", hint: "Read and post work item comments" },
];

const EXPIRY_OPTIONS = [7, 30, 90, 365];

type TProject = { id: string; name: string; identifier: string };

function errorMessage(err: unknown): string | undefined {
  return (err as { error?: string })?.error;
}

function formatDate(value: string | null): string {
  if (!value) return "Never";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleDateString();
}

function splitList(value: string): string[] {
  return value
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);
}

function Field({ label, hint, children }: { label: string; hint?: string; children: ReactNode }) {
  return (
    <label className="flex min-w-0 flex-col gap-1">
      <span className="text-body-xs-medium text-secondary">{label}</span>
      {children}
      {hint && <span className="text-body-xs-regular text-tertiary">{hint}</span>}
    </label>
  );
}

function ProjectChecklist(props: {
  projects: TProject[];
  value: string[];
  onChange: (value: string[]) => void;
  legend: string;
}) {
  const { projects, value, onChange, legend } = props;
  return (
    <fieldset className="min-w-0">
      <legend className="mb-1 text-body-xs-medium text-secondary">{legend}</legend>
      {projects.length === 0 ? (
        <p className="text-body-xs-regular text-tertiary">No projects in this workspace yet.</p>
      ) : (
        <div className="grid grid-cols-1 gap-x-4 sm:grid-cols-2">
          {projects.map((project) => (
            <label key={project.id} className={checkRowClassName}>
              <input
                type="checkbox"
                className={checkboxClassName}
                checked={value.includes(project.id)}
                onChange={(event) =>
                  onChange(event.target.checked ? [...value, project.id] : value.filter((id) => id !== project.id))
                }
              />
              <span className="min-w-0 truncate">
                {project.name} <span className="text-tertiary">· {project.identifier}</span>
              </span>
            </label>
          ))}
        </div>
      )}
    </fieldset>
  );
}

// --- agent form ---------------------------------------------------------------------------------

function AgentForm(props: {
  workspaceSlug: string;
  projects: TProject[];
  initial?: TIntegrationAgent;
  onSaved: () => void;
  onCancel: () => void;
}) {
  const { workspaceSlug, projects, initial, onSaved, onCancel } = props;
  const [name, setName] = useState(initial?.name ?? "");
  const [slug, setSlug] = useState(initial?.slug ?? "");
  const [logins, setLogins] = useState((initial?.github_logins ?? []).join(", "));
  const [projectIds, setProjectIds] = useState<string[]>(initial?.project_ids ?? []);
  const [busy, setBusy] = useState(false);

  const save = async () => {
    setBusy(true);
    try {
      const payload = { name: name.trim(), github_logins: splitList(logins), project_ids: projectIds };
      if (initial) await githubIntegrationService.updateAgent(workspaceSlug, initial.id, payload);
      else await githubIntegrationService.createAgent(workspaceSlug, { ...payload, slug: slug.trim() || undefined });
      setToast({ type: "success", title: initial ? "Agent updated" : "Agent added" });
      onSaved();
    } catch (err) {
      setToast({ type: "error", title: "Couldn't save the agent", message: errorMessage(err) });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex flex-col gap-3 rounded-lg border border-subtle bg-layer-1 p-3 sm:p-4">
      <div className="text-body-sm-medium text-primary">{initial ? `Edit ${initial.name}` : "New agent"}</div>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <Field label="Name" hint="Shown on work items and activity, for example Claude.">
          <input className={inputClassName} value={name} onChange={(event) => setName(event.target.value)} />
        </Field>
        {initial ? (
          <Field label="Slug" hint="Used in Plane-Agent trailers and API paths.">
            <input className={cn(inputClassName, "text-tertiary")} value={initial.slug} disabled />
          </Field>
        ) : (
          <Field label="Slug (optional)" hint="Generated from the name when empty.">
            <input
              className={inputClassName}
              value={slug}
              placeholder="claude"
              onChange={(event) => setSlug(event.target.value)}
            />
          </Field>
        )}
      </div>
      <Field
        label="GitHub logins"
        hint="Comma separated. PRs and commits by these accounts are credited to the agent, e.g. claude[bot]."
      >
        <input
          className={inputClassName}
          value={logins}
          placeholder="claude[bot]"
          onChange={(event) => setLogins(event.target.value)}
        />
      </Field>
      <ProjectChecklist
        legend="Projects (the agent can be assigned work items here)"
        projects={projects}
        value={projectIds}
        onChange={setProjectIds}
      />
      <div className="flex flex-wrap justify-end gap-2">
        <Button variant="ghost" size="sm" stretch="auto" label="Cancel" onClick={onCancel} />
        <Button
          variant="primary"
          size="sm"
          stretch="auto"
          loading={busy}
          disabled={!name.trim()}
          label={initial ? "Save" : "Add agent"}
          onClick={() => void save()}
        />
      </div>
    </div>
  );
}

// --- tokens -------------------------------------------------------------------------------------

const TOKEN_STATUS: Record<TAgentToken["status"], string> = {
  active: "bg-success-subtle text-success-primary",
  expired: "bg-layer-2 text-tertiary",
  revoked: "bg-layer-2 text-tertiary",
};

function AgentTokens(props: { workspaceSlug: string; agent: TIntegrationAgent; projects: TProject[] }) {
  const { workspaceSlug, agent, projects } = props;
  const { data, error, mutate } = useSWR(`GITHUB_AGENT_TOKENS_${agent.id}`, () =>
    githubIntegrationService.listAgentTokens(workspaceSlug, agent.id)
  );
  const [creating, setCreating] = useState(false);
  const [label, setLabel] = useState("");
  const [projectIds, setProjectIds] = useState<string[]>(agent.project_ids);
  const [scopes, setScopes] = useState<TAgentTokenScope[]>(SCOPES.map((scope) => scope.value));
  const [days, setDays] = useState(30);
  const [busy, setBusy] = useState(false);
  const [secret, setSecret] = useState<string | null>(null);
  const agentProjects = projects.filter((project) => agent.project_ids.includes(project.id));

  const create = async () => {
    setBusy(true);
    try {
      const token = await githubIntegrationService.createAgentToken(workspaceSlug, agent.id, {
        project_ids: projectIds,
        scopes,
        expires_in_days: days,
        label: label.trim(),
      });
      setSecret(token.token ?? null);
      setCreating(false);
      setLabel("");
      void mutate();
    } catch (err) {
      setToast({ type: "error", title: "Couldn't create the token", message: errorMessage(err) });
    } finally {
      setBusy(false);
    }
  };

  const revoke = async (token: TAgentToken) => {
    if (!window.confirm(`Revoke token ${token.label || token.token_hint}? Agents using it stop working.`)) return;
    try {
      await githubIntegrationService.revokeAgentToken(workspaceSlug, agent.id, token.id);
      void mutate();
    } catch (err) {
      setToast({ type: "error", title: "Couldn't revoke the token", message: errorMessage(err) });
    }
  };

  return (
    <div className="flex flex-col gap-3 border-t border-subtle pt-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <div className="text-body-sm-medium text-primary">API tokens</div>
          <p className="text-body-xs-regular text-tertiary">
            Scoped to projects and endpoint groups, and always expiring. Never workspace admin.
          </p>
        </div>
        {!creating && !secret && (
          <Button variant="secondary" size="sm" stretch="auto" label="New token" onClick={() => setCreating(true)} />
        )}
      </div>

      {secret && (
        <div className="flex flex-col gap-2 rounded-md border border-warning-subtle bg-warning-subtle/40 p-3">
          <div className="text-body-xs-medium text-primary">Copy the token now. It isn't shown again.</div>
          <code className="font-mono block rounded bg-layer-2 p-2 text-body-xs-regular break-all text-primary">
            {secret}
          </code>
          <div className="flex flex-wrap justify-end gap-2">
            <Button
              variant="secondary"
              size="sm"
              stretch="auto"
              label="Copy"
              onClick={() =>
                void copyTextToClipboard(secret).then(() => setToast({ type: "success", title: "Token copied" }))
              }
            />
            <Button variant="primary" size="sm" stretch="auto" label="Done" onClick={() => setSecret(null)} />
          </div>
        </div>
      )}

      {creating && (
        <div className="flex flex-col gap-3 rounded-md border border-subtle bg-layer-1 p-3">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <Field label="Label (optional)" hint="Where the token is used, for example GitHub Actions.">
              <input className={inputClassName} value={label} onChange={(event) => setLabel(event.target.value)} />
            </Field>
            <Field label="Expires after">
              <select className={inputClassName} value={days} onChange={(event) => setDays(Number(event.target.value))}>
                {EXPIRY_OPTIONS.map((option) => (
                  <option key={option} value={option}>
                    {option} days
                  </option>
                ))}
              </select>
            </Field>
          </div>
          <ProjectChecklist legend="Projects" projects={agentProjects} value={projectIds} onChange={setProjectIds} />
          <fieldset>
            <legend className="mb-1 text-body-xs-medium text-secondary">Allowed endpoints</legend>
            {SCOPES.map((scope) => (
              <label key={scope.value} className={checkRowClassName}>
                <input
                  type="checkbox"
                  className={checkboxClassName}
                  checked={scopes.includes(scope.value)}
                  onChange={(event) =>
                    setScopes(
                      event.target.checked ? [...scopes, scope.value] : scopes.filter((item) => item !== scope.value)
                    )
                  }
                />
                <span>
                  {scope.label} <span className="text-tertiary">· {scope.hint}</span>
                </span>
              </label>
            ))}
          </fieldset>
          <div className="flex flex-wrap justify-end gap-2">
            <Button variant="ghost" size="sm" stretch="auto" label="Cancel" onClick={() => setCreating(false)} />
            <Button
              variant="primary"
              size="sm"
              stretch="auto"
              loading={busy}
              disabled={projectIds.length === 0 || scopes.length === 0}
              label="Create token"
              onClick={() => void create()}
            />
          </div>
        </div>
      )}

      {error ? (
        <p className="text-body-xs-regular text-danger-primary">Couldn't load the tokens.</p>
      ) : !data ? (
        <div className="h-10 animate-pulse rounded-md bg-layer-1" />
      ) : data.length === 0 ? (
        <p className="text-body-xs-regular text-tertiary">No tokens yet.</p>
      ) : (
        <ul className="divide-y divide-subtle rounded-md border border-subtle">
          {data.map((token) => (
            <li
              key={token.id}
              className="flex flex-col gap-2 p-3 sm:flex-row sm:items-center sm:justify-between sm:gap-3"
            >
              <div className="min-w-0 space-y-0.5">
                <div className="flex flex-wrap items-center gap-2 text-body-sm-medium text-primary">
                  <span className="min-w-0 break-words">{token.label || "Untitled token"}</span>
                  <code className="font-mono text-body-xs-regular text-tertiary">{token.token_hint}</code>
                  <span className={cn("rounded px-1.5 py-0.5 text-body-xs-medium", TOKEN_STATUS[token.status])}>
                    {token.status}
                  </span>
                </div>
                <div className="text-body-xs-regular text-tertiary">
                  {token.scopes.join(", ") || "no scopes"} · {token.project_ids.length} project(s) · expires{" "}
                  {formatDate(token.expired_at)} · last used {formatDate(token.last_used)}
                </div>
              </div>
              {token.status === "active" && (
                <div className="shrink-0">
                  <Button variant="ghost" size="sm" stretch="auto" label="Revoke" onClick={() => void revoke(token)} />
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

// --- tab root -----------------------------------------------------------------------------------

export function GitHubAgents({ workspaceSlug }: { workspaceSlug: string }) {
  const { data, error, mutate } = useSWR(`GITHUB_AGENTS_${workspaceSlug}`, () =>
    githubIntegrationService.listAgents(workspaceSlug)
  );
  const { data: overview } = useSWR(`GITHUB_AGENT_TRIGGERS_${workspaceSlug}`, () =>
    githubIntegrationService.getAgentTriggers(workspaceSlug)
  );
  const projects: TProject[] = (overview?.projects ?? []).map(({ id, name, identifier }) => ({
    id,
    name,
    identifier,
  }));
  const [adding, setAdding] = useState(false);
  const [editing, setEditing] = useState<string | null>(null);
  const [openTokens, setOpenTokens] = useState<string | null>(null);

  const setActive = async (agent: TIntegrationAgent, isActive: boolean) => {
    if (!isActive && !window.confirm(`Deactivate ${agent.name}? Its tokens are revoked and it stops being credited.`))
      return;
    try {
      if (isActive) await githubIntegrationService.updateAgent(workspaceSlug, agent.id, { is_active: true });
      else await githubIntegrationService.deactivateAgent(workspaceSlug, agent.id);
      void mutate();
    } catch (err) {
      setToast({ type: "error", title: "Couldn't update the agent", message: errorMessage(err) });
    }
  };

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h3 className="text-body-md-medium text-primary">Agents</h3>
          <p className="mt-0.5 max-w-2xl text-body-sm-regular text-tertiary">
            Register the coding agents that work in this workspace. Each one gets a bot member you can assign work items
            to, is credited for the PRs it opens, and uses its own scoped, expiring API tokens.
          </p>
        </div>
        {!adding && (
          <Button variant="primary" size="sm" stretch="auto" label="Add agent" onClick={() => setAdding(true)} />
        )}
      </div>

      {adding && (
        <AgentForm
          workspaceSlug={workspaceSlug}
          projects={projects}
          onSaved={() => {
            setAdding(false);
            void mutate();
          }}
          onCancel={() => setAdding(false)}
        />
      )}

      {error ? (
        <p className="text-body-sm-regular text-danger-primary">Couldn't load the agents.</p>
      ) : !data ? (
        <div className="h-24 animate-pulse rounded-lg bg-layer-1" />
      ) : data.length === 0 && !adding ? (
        <div className="rounded-lg border border-dashed border-subtle px-4 py-8 text-center">
          <div className="text-body-sm-medium text-primary">No agents yet</div>
          <p className="mt-1 text-body-xs-regular text-tertiary">
            Add one to assign it work items and credit its pull requests.
          </p>
        </div>
      ) : (
        <ul className="flex flex-col gap-3">
          {data.map((agent) =>
            editing === agent.id ? (
              <li key={agent.id}>
                <AgentForm
                  workspaceSlug={workspaceSlug}
                  projects={projects}
                  initial={agent}
                  onSaved={() => {
                    setEditing(null);
                    void mutate();
                  }}
                  onCancel={() => setEditing(null)}
                />
              </li>
            ) : (
              <li key={agent.id} className="flex flex-col gap-3 rounded-lg border border-subtle bg-layer-1 p-3 sm:p-4">
                <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
                  <div className="min-w-0 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-body-sm-medium break-words text-primary">{agent.name}</span>
                      <code className="font-mono text-body-xs-regular text-tertiary">{agent.slug}</code>
                      <span
                        className={cn(
                          "rounded px-1.5 py-0.5 text-body-xs-medium",
                          agent.is_active ? "bg-success-subtle text-success-primary" : "bg-layer-2 text-tertiary"
                        )}
                      >
                        {agent.is_active ? "Active" : "Inactive"}
                      </span>
                    </div>
                    <div className="flex flex-wrap gap-1">
                      {agent.github_logins.length === 0 ? (
                        <span className="text-body-xs-regular text-tertiary">No GitHub logins</span>
                      ) : (
                        agent.github_logins.map((login) => (
                          <span
                            key={login}
                            className="font-mono rounded border border-subtle px-1.5 py-0.5 text-body-xs-regular text-secondary"
                          >
                            {login}
                          </span>
                        ))
                      )}
                    </div>
                    <div className="text-body-xs-regular text-tertiary">
                      {agent.project_ids.length} project(s) · {agent.active_token_count} active token(s)
                    </div>
                  </div>
                  <div className="flex shrink-0 flex-wrap items-center gap-2">
                    <Button
                      variant="secondary"
                      size="sm"
                      stretch="auto"
                      label={openTokens === agent.id ? "Hide tokens" : "Tokens"}
                      disabled={!agent.is_active}
                      onClick={() => setOpenTokens(openTokens === agent.id ? null : agent.id)}
                    />
                    <Button
                      variant="secondary"
                      size="sm"
                      stretch="auto"
                      label="Edit"
                      onClick={() => setEditing(agent.id)}
                    />
                    <Button
                      variant="ghost"
                      size="sm"
                      stretch="auto"
                      label={agent.is_active ? "Deactivate" : "Reactivate"}
                      onClick={() => void setActive(agent, !agent.is_active)}
                    />
                  </div>
                </div>
                {openTokens === agent.id && agent.is_active && (
                  <AgentTokens workspaceSlug={workspaceSlug} agent={agent} projects={projects} />
                )}
              </li>
            )
          )}
        </ul>
      )}
    </div>
  );
}
