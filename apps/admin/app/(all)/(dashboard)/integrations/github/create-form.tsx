/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useState } from "react";
import { Button } from "@makeplane/propel/components/button";
import { setToast } from "@plane/blocks/toast";
// local
import { githubAppService, submitManifestForm } from "./service";
import type { TGitHubAppStatus, TGitHubEdition } from "./service";

export const inputClassName =
  "w-full rounded-md border border-subtle bg-layer-2 px-3 py-2 text-body-sm-regular text-primary placeholder:text-placeholder focus:border-accent-strong focus:outline-none";

export const EDITION_OPTIONS: { value: TGitHubEdition; label: string; description: string }[] = [
  { value: "github_com", label: "GitHub.com", description: "Standard github.com" },
  { value: "ghe_cloud", label: "GitHub Enterprise Cloud", description: "Data residency (*.ghe.com)" },
  { value: "ghes", label: "GitHub Enterprise Server", description: "Self-hosted custom domain" },
];

export function editionFromHost(host: string): TGitHubEdition {
  const normalized = (host || "github.com").trim().toLowerCase();
  if (normalized === "github.com") return "github_com";
  if (normalized.endsWith(".ghe.com")) return "ghe_cloud";
  return "ghes";
}

export function normalizeGheCloudHost(value: string): string {
  const trimmed = value
    .trim()
    .toLowerCase()
    .replace(/^https?:\/\//, "")
    .replace(/\/+$/, "");
  if (!trimmed) return "";
  return trimmed.includes(".") ? trimmed : `${trimmed}.ghe.com`;
}

export function Field(props: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <label className="flex flex-col gap-1.5">
      <span className="text-body-sm-medium text-primary">{props.label}</span>
      {props.children}
      {props.hint && <span className="text-body-xs-regular text-tertiary">{props.hint}</span>}
    </label>
  );
}

export function CreateAppForm({ status }: { status: TGitHubAppStatus }) {
  const [name, setName] = useState("Plane");
  const [organization, setOrganization] = useState("");
  const [edition, setEdition] = useState<TGitHubEdition>("github_com");
  const [host, setHost] = useState("");
  const [apiBaseUrl, setApiBaseUrl] = useState("");
  const [isPublic, setIsPublic] = useState(true);
  const [allowAutolinks, setAllowAutolinks] = useState(false);
  const [allowBranches, setAllowBranches] = useState(true);
  const [busy, setBusy] = useState(false);
  const isHttps = status.urls.plane.startsWith("https://");

  const resolvedHost =
    edition === "github_com" ? "github.com" : edition === "ghe_cloud" ? normalizeGheCloudHost(host) : host.trim();

  const create = async () => {
    setBusy(true);
    try {
      const { post_url, manifest } = await githubAppService.startManifest({
        name: name.trim(),
        host: resolvedHost || "github.com",
        api_base_url: edition === "ghes" && apiBaseUrl.trim() ? apiBaseUrl.trim() : undefined,
        organization: organization.trim() || undefined,
        public: isPublic,
        allow_autolinks: allowAutolinks,
        allow_branches: allowBranches,
      });
      submitManifestForm(post_url, manifest);
    } catch (error) {
      setToast({ type: "error", title: "Couldn't start GitHub App setup", message: (error as Error).message });
      setBusy(false);
    }
  };

  return (
    <div className="space-y-6">
      <div>
        <div className="pb-1 text-h6-medium text-primary">Create the GitHub App</div>
        <div className="text-body-sm-regular text-tertiary">
          You'll be sent to GitHub to confirm. GitHub then sends the App's keys straight back to this instance, where
          they're stored encrypted. No copying secrets by hand.
        </div>
      </div>

      {!isHttps && (
        <div className="rounded-md border border-warning-subtle bg-warning-subtle px-4 py-2 text-body-sm-regular text-warning-primary">
          This instance's URL ({status.urls.plane || "not set"}) isn't a public https address. GitHub needs to reach it
          to deliver webhooks. Set WEB_URL first.
        </div>
      )}

      <div className="space-y-2">
        <div className="text-body-sm-medium text-primary">GitHub hosting</div>
        <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
          {EDITION_OPTIONS.map((option) => {
            const active = edition === option.value;
            return (
              <button
                key={option.value}
                type="button"
                onClick={() => {
                  setEdition(option.value);
                  if (option.value === "github_com") {
                    setHost("");
                    setApiBaseUrl("");
                  }
                }}
                className={`rounded-lg border p-3 text-left transition-colors ${
                  active ? "border-accent-strong bg-layer-2" : "border-subtle bg-layer-1 hover:border-strong"
                }`}
              >
                <div className="text-body-sm-medium text-primary">{option.label}</div>
                <div className="text-body-xs-regular text-tertiary">{option.description}</div>
              </button>
            );
          })}
        </div>
      </div>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        <Field label="App name" hint="Must be unique on GitHub, at most 34 characters.">
          <input className={inputClassName} value={name} maxLength={34} onChange={(e) => setName(e.target.value)} />
        </Field>
        <Field label="Owner organization" hint="Leave empty to create it under your personal account.">
          <input
            className={inputClassName}
            value={organization}
            placeholder="my-org"
            onChange={(e) => setOrganization(e.target.value)}
          />
        </Field>
        {edition === "ghe_cloud" && (
          <Field
            label="Enterprise Cloud host"
            hint="Your tenant subdomain (for example acme.ghe.com). API calls use https://api.<host>."
          >
            <input
              className={inputClassName}
              value={host}
              placeholder="acme.ghe.com"
              onChange={(e) => setHost(e.target.value)}
            />
          </Field>
        )}
        {edition === "ghes" && (
          <>
            <Field
              label="Enterprise Server host"
              hint="Hostname or https:// URL (ports supported, for example https://github.corp.example:8443)."
            >
              <input
                className={inputClassName}
                value={host}
                placeholder="github.corp.example"
                onChange={(e) => setHost(e.target.value)}
              />
            </Field>
            <Field label="Custom API base URL (optional)" hint="Defaults to https://<host>/api/v3 when left empty.">
              <input
                className={inputClassName}
                value={apiBaseUrl}
                placeholder="https://github.corp.example/api/v3"
                onChange={(e) => setApiBaseUrl(e.target.value)}
              />
            </Field>
          </>
        )}
      </div>

      <div className="space-y-3">
        <label className="flex items-start gap-2">
          <input type="checkbox" className="mt-1" checked={isPublic} onChange={(e) => setIsPublic(e.target.checked)} />
          <span className="text-body-sm-regular text-primary">
            Allow installing on any account
            <span className="block text-body-xs-regular text-tertiary">
              Needed to connect organizations other than the App owner. Installs only take effect once a workspace admin
              links them.
            </span>
          </span>
        </label>
        <label className="flex items-start gap-2">
          <input
            type="checkbox"
            className="mt-1"
            checked={allowAutolinks}
            onChange={(e) => setAllowAutolinks(e.target.checked)}
          />
          <span className="text-body-sm-regular text-primary">
            Set up GitHub autolinks automatically
            <span className="block text-body-xs-regular text-tertiary">
              Turns work item IDs on GitHub into links to Plane. Needs repository administration permission.
            </span>
          </span>
        </label>
        <label className="flex items-start gap-2">
          <input
            type="checkbox"
            className="mt-1"
            checked={allowBranches}
            onChange={(e) => setAllowBranches(e.target.checked)}
          />
          <span className="text-body-sm-regular text-primary">
            Create branches, draft pull requests and AGENTS.md updates from Plane
            <span className="block text-body-xs-regular text-tertiary">
              Needs write access to repository contents. Also used to keep the agent conventions in AGENTS.md.
            </span>
          </span>
        </label>
      </div>

      <Button
        variant="primary"
        size="md"
        stretch="auto"
        loading={busy}
        disabled={!name.trim() || !isHttps || (edition !== "github_com" && !resolvedHost)}
        label="Create GitHub App"
        onClick={() => void create()}
      />
    </div>
  );
}
