/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useState } from "react";
import { Button } from "@makeplane/propel/components/button";
import { setToast } from "@plane/blocks/toast";
// local
import { EDITION_OPTIONS, Field, editionFromHost, inputClassName, normalizeGheCloudHost } from "./create-form";
import { githubAppService } from "./service";
import type { TGitHubAppStatus, TGitHubEdition, TManualCredentials } from "./service";

const keep = (has: boolean) => (has ? "Leave empty to keep the stored value." : undefined);

export function ManualCredentialsForm({ status, onSaved }: { status: TGitHubAppStatus; onSaved: () => void }) {
  const initialEdition = status.edition ?? editionFromHost(status.host || "github.com");
  const [edition, setEdition] = useState<TGitHubEdition>(initialEdition);
  const [values, setValues] = useState<TManualCredentials>({
    app_id: status.app_id,
    slug: status.slug,
    client_id: status.client_id,
    client_secret: "",
    private_key: "",
    webhook_secret: "",
    host: initialEdition === "github_com" ? "github.com" : status.host || "",
    api_base_url: status.has_custom_api_base_url ? status.api_base_url || "" : "",
  });
  const [busy, setBusy] = useState(false);
  const set = (key: keyof TManualCredentials) => (event: { target: { value: string } }) =>
    setValues((current) => ({ ...current, [key]: event.target.value }));

  const resolvedHost =
    edition === "github_com"
      ? "github.com"
      : edition === "ghe_cloud"
        ? normalizeGheCloudHost(values.host)
        : values.host.trim();

  const slugHint =
    edition === "ghes"
      ? `From ${resolvedHost || "<host>"}/github-apps/<slug>.`
      : `From ${resolvedHost || "github.com"}/apps/<slug>.`;

  const save = async () => {
    setBusy(true);
    try {
      await githubAppService.saveManual({
        ...values,
        host: resolvedHost || "github.com",
        api_base_url: edition === "ghes" ? (values.api_base_url || "").trim() : "",
      });
      setToast({ type: "success", title: "GitHub App credentials saved" });
      onSaved();
    } catch (error) {
      setToast({ type: "error", title: "Couldn't save", message: (error as Error).message });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-6">
      <div className="text-body-sm-regular text-tertiary">
        Set the App's webhook URL, callback URL and setup URL to the values shown on this page, subscribe it to the
        events listed in the integration docs, and opt out of expiring user tokens.
      </div>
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
                  setValues((current) => ({
                    ...current,
                    host:
                      option.value === "github_com" ? "github.com" : current.host === "github.com" ? "" : current.host,
                    api_base_url: option.value === "ghes" ? current.api_base_url : "",
                  }));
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
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        <Field label="App ID">
          <input className={inputClassName} value={values.app_id} onChange={set("app_id")} />
        </Field>
        <Field label="App slug" hint={slugHint}>
          <input className={inputClassName} value={values.slug} onChange={set("slug")} />
        </Field>
        <Field label="Client ID">
          <input className={inputClassName} value={values.client_id} onChange={set("client_id")} />
        </Field>
        <Field label="Client secret" hint={keep(status.has_client_secret)}>
          <input
            type="password"
            className={inputClassName}
            value={values.client_secret}
            onChange={set("client_secret")}
          />
        </Field>
        <Field label="Webhook secret" hint={keep(status.has_webhook_secret)}>
          <input
            type="password"
            className={inputClassName}
            value={values.webhook_secret}
            onChange={set("webhook_secret")}
          />
        </Field>
        {edition !== "github_com" && (
          <Field
            label={edition === "ghe_cloud" ? "Enterprise Cloud host" : "Enterprise Server host"}
            hint={edition === "ghe_cloud" ? "For example acme.ghe.com" : "For example github.corp.example"}
          >
            <input
              className={inputClassName}
              value={values.host}
              placeholder={edition === "ghe_cloud" ? "acme.ghe.com" : "github.corp.example"}
              onChange={set("host")}
            />
          </Field>
        )}
        {edition === "ghes" && (
          <Field label="Custom API base URL (optional)" hint="Defaults to https://<host>/api/v3 when left empty.">
            <input
              className={inputClassName}
              value={values.api_base_url || ""}
              placeholder="https://github.corp.example/api/v3"
              onChange={set("api_base_url")}
            />
          </Field>
        )}
      </div>
      <Field label="Private key (PEM)" hint={keep(status.has_private_key)}>
        <textarea
          className={`${inputClassName} font-mono h-32`}
          value={values.private_key}
          placeholder="-----BEGIN RSA PRIVATE KEY-----"
          onChange={set("private_key")}
        />
      </Field>
      <Button
        variant="primary"
        size="md"
        stretch="auto"
        loading={busy}
        disabled={edition !== "github_com" && !resolvedHost}
        label="Save credentials"
        onClick={() => void save()}
      />
    </div>
  );
}
