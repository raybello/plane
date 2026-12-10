/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { API_BASE_URL } from "@plane/constants";

export type TGitHubEdition = "github_com" | "ghe_cloud" | "ghes";

export type TGitHubAppStatus = {
  configured: boolean;
  enabled: boolean;
  app_id: string;
  slug: string;
  host: string;
  provider?: "github" | "github_enterprise";
  edition?: TGitHubEdition;
  edition_label?: string;
  web_base_url?: string;
  api_base_url?: string;
  has_custom_api_base_url?: boolean;
  html_url: string;
  owner: string;
  client_id: string;
  has_private_key: boolean;
  has_webhook_secret: boolean;
  has_client_secret: boolean;
  urls: { plane: string; webhook: string; oauth_callback: string; setup: string };
};

export type TManifestRequest = {
  name: string;
  host: string;
  api_base_url?: string;
  organization?: string;
  public: boolean;
  allow_autolinks: boolean;
  allow_branches: boolean;
};

export type TManualCredentials = {
  app_id: string;
  slug: string;
  client_id: string;
  client_secret: string;
  private_key: string;
  webhook_secret: string;
  host: string;
  api_base_url?: string;
};

const BASE = `${API_BASE_URL}/api/integrations/github/app/`;

async function request<T>(url: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(url, {
    credentials: "include",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    ...init,
  });
  if (response.status === 204) return undefined as T;
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body?.error ?? `Request failed (${response.status})`);
  return body as T;
}

export const githubAppService = {
  status: () => request<TGitHubAppStatus>(BASE),
  setEnabled: (enabled: boolean) =>
    request<TGitHubAppStatus>(BASE, { method: "PATCH", body: JSON.stringify({ enabled }) }),
  saveManual: (data: TManualCredentials) =>
    request<TGitHubAppStatus>(BASE, { method: "PUT", body: JSON.stringify(data) }),
  remove: () => request<void>(BASE, { method: "DELETE" }),
  startManifest: (data: TManifestRequest) =>
    request<{ post_url: string; manifest: Record<string, unknown>; state: string }>(`${BASE}manifest/`, {
      method: "POST",
      body: JSON.stringify(data),
    }),
};

/** GitHub's manifest flow needs a real form POST from the browser, with the manifest as a field. */
export function submitManifestForm(postUrl: string, manifest: Record<string, unknown>) {
  const form = document.createElement("form");
  form.method = "post";
  form.action = postUrl;
  const input = document.createElement("input");
  input.type = "hidden";
  input.name = "manifest";
  input.value = JSON.stringify(manifest);
  form.appendChild(input);
  document.body.appendChild(form);
  form.submit();
}
