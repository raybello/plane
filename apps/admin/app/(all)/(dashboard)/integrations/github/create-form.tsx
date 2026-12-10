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
import type { TGitHubAppStatus } from "./service";

export const inputClassName =
  "w-full rounded-md border border-subtle bg-layer-2 px-3 py-2 text-body-sm-regular text-primary placeholder:text-placeholder focus:border-accent-strong focus:outline-none";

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
  const [host, setHost] = useState("github.com");
  const [isPublic, setIsPublic] = useState(true);
  const [allowAutolinks, setAllowAutolinks] = useState(false);
  const [allowBranches, setAllowBranches] = useState(true);
  const [busy, setBusy] = useState(false);
  const isHttps = status.urls.plane.startsWith("https://");

  const create = async () => {
    setBusy(true);
    try {
      const { post_url, manifest } = await githubAppService.startManifest({
        name: name.trim(),
        host: host.trim() || "github.com",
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

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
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
        <Field label="GitHub host" hint="github.com, <name>.ghe.com, or your GitHub Enterprise Server host.">
          <input className={inputClassName} value={host} onChange={(e) => setHost(e.target.value)} />
        </Field>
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
            Create branches and draft pull requests from Plane
            <span className="block text-body-xs-regular text-tertiary">Needs write access to repository contents.</span>
          </span>
        </label>
      </div>

      <Button
        variant="primary"
        size="md"
        stretch="auto"
        loading={busy}
        disabled={!name.trim() || !isHttps}
        label="Create GitHub App"
        onClick={() => void create()}
      />
    </div>
  );
}
