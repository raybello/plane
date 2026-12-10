/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { API_BASE_URL } from "@plane/constants";

export type TDeliveryStatus = "received" | "processing" | "processed" | "ignored" | "failed" | "dead";

export type THealthInstallation = {
  external_installation_id: number;
  account_login: string;
  workspace: string;
  suspended: boolean;
};

export type THealthSummary = {
  last_24h: Record<TDeliveryStatus, number>;
  totals: Record<TDeliveryStatus, number>;
  last_event_at: string | null;
  last_event: string | null;
  oldest_delivery_at: string | null;
  retention_days: number;
  events: string[];
  installations: THealthInstallation[];
};

export type TWebhookDelivery = {
  id: string;
  delivery_id: string;
  event: string;
  action: string;
  host: string;
  status: TDeliveryStatus;
  attempts: number;
  external_installation_id: number | null;
  account_login: string | null;
  last_error: string;
  created_at: string;
  updated_at: string;
  processed_at: string | null;
  can_replay: boolean;
};

export type TWebhookDeliveryDetail = TWebhookDelivery & {
  summary: {
    repository?: string;
    sender?: string;
    installation?: number;
    keys?: string[];
    pull_request?: { number?: number; title?: string; url?: string };
    issue?: { number?: number; title?: string; url?: string };
    ref?: string;
    commits?: number;
  };
  payload: string;
  payload_truncated: boolean;
};

export type TDeliveryPage = {
  results: TWebhookDelivery[];
  count: number;
  page: number;
  per_page: number;
  total_pages: number;
};

export type TGitHubHookDelivery = {
  id: number;
  guid: string;
  delivered_at: string;
  redelivery: boolean;
  duration: number;
  status: string;
  status_code: number;
  event: string;
  action: string | null;
  installation_id: number | null;
  repository_id: number | null;
  stored: boolean;
};

export type TGitHubHookDeliveryPage = {
  results: TGitHubHookDelivery[];
  next_cursor: string | null;
};

export type TRateLimitResource = {
  limit: number;
  remaining: number;
  used: number;
  reset: number;
};

export type TInstallationRateLimit = {
  external_installation_id: number;
  account_login: string;
  workspace: string;
  suspended: boolean;
  resources: Partial<Record<"core" | "search" | "graphql", TRateLimitResource>>;
  error: string;
};

export type TDeliveryFilters = {
  status?: string;
  event?: string;
  installation?: string;
  search?: string;
  page?: number;
  per_page?: number;
};

const BASE = `${API_BASE_URL}/api/integrations/github/health/`;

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

function queryString(params: Record<string, string | number | undefined>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== "") search.set(key, String(value));
  }
  const encoded = search.toString();
  return encoded ? `?${encoded}` : "";
}

export const githubHealthService = {
  summary: () => request<THealthSummary>(BASE),
  setRetentionDays: (retention_days: number) =>
    request<THealthSummary>(BASE, { method: "PATCH", body: JSON.stringify({ retention_days }) }),
  listDeliveries: (filters: TDeliveryFilters) => request<TDeliveryPage>(`${BASE}deliveries/${queryString(filters)}`),
  getDelivery: (id: string) => request<TWebhookDeliveryDetail>(`${BASE}deliveries/${id}/`),
  replayDelivery: (id: string) => request<TWebhookDelivery>(`${BASE}deliveries/${id}/replay/`, { method: "POST" }),
  bulkReplay: (statuses: ("failed" | "dead")[] = ["failed", "dead"]) =>
    request<{ replayed: number }>(`${BASE}deliveries/replay/`, {
      method: "POST",
      body: JSON.stringify({ statuses }),
    }),
  pruneDeliveries: () =>
    request<{ deleted: number; retention_days: number }>(`${BASE}deliveries/prune/`, { method: "POST" }),
  listGitHubDeliveries: (cursor?: string | null, per_page = 25) =>
    request<TGitHubHookDeliveryPage>(
      `${BASE}hook-deliveries/${queryString({ per_page, cursor: cursor ?? undefined })}`
    ),
  redeliverFromGitHub: (hookDeliveryId: number) =>
    request<{ redelivered: number }>(`${BASE}hook-deliveries/${hookDeliveryId}/redeliver/`, { method: "POST" }),
  sendTestDelivery: () =>
    request<{ redelivered: { id: number; guid: string; event: string } }>(`${BASE}test/`, { method: "POST" }),
  rateLimits: () => request<{ installations: TInstallationRateLimit[] }>(`${BASE}rate-limits/`),
};
