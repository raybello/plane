/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useState } from "react";
import { Button } from "@makeplane/propel/components/button";
import { setToast } from "@plane/blocks/toast";
// local
import { Field, inputClassName } from "./create-form";
import { githubAppService } from "./service";
import type { TGitHubAppStatus, TManualCredentials } from "./service";

const keep = (has: boolean) => (has ? "Leave empty to keep the stored value." : undefined);

export function ManualCredentialsForm({ status, onSaved }: { status: TGitHubAppStatus; onSaved: () => void }) {
  const [values, setValues] = useState<TManualCredentials>({
    app_id: status.app_id,
    slug: status.slug,
    client_id: status.client_id,
    client_secret: "",
    private_key: "",
    webhook_secret: "",
    host: status.host || "github.com",
  });
  const [busy, setBusy] = useState(false);
  const set = (key: keyof TManualCredentials) => (event: { target: { value: string } }) =>
    setValues((current) => ({ ...current, [key]: event.target.value }));

  const save = async () => {
    setBusy(true);
    try {
      await githubAppService.saveManual(values);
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
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        <Field label="App ID">
          <input className={inputClassName} value={values.app_id} onChange={set("app_id")} />
        </Field>
        <Field label="App slug" hint="From github.com/apps/<slug>.">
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
        <Field label="GitHub host">
          <input className={inputClassName} value={values.host} onChange={set("host")} />
        </Field>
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
        label="Save credentials"
        onClick={() => void save()}
      />
    </div>
  );
}
