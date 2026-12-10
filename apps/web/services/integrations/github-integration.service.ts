/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { API_BASE_URL } from "@plane/constants";
import type {
  TGitHubAccount,
  TGitHubInstallation,
  TGitHubUserMapping,
  TWorkspaceGitHub,
} from "@/components/integrations/github/types";
import { APIService } from "@/services/api.service";

function unwrap<T>(promise: Promise<{ data: T }>): Promise<T> {
  return promise
    .then((response) => response?.data)
    .catch((error) => {
      throw error?.response?.data ?? error;
    });
}

export class GitHubIntegrationService extends APIService {
  constructor() {
    super(API_BASE_URL);
  }

  getWorkspace(workspaceSlug: string): Promise<TWorkspaceGitHub> {
    return unwrap(this.get(`/api/integrations/workspaces/${workspaceSlug}/github/`));
  }

  startInstall(workspaceSlug: string): Promise<{ url: string }> {
    return unwrap(this.post(`/api/integrations/workspaces/${workspaceSlug}/github/install/`));
  }

  syncInstallation(workspaceSlug: string, installationId: string): Promise<TGitHubInstallation> {
    return unwrap(this.post(`/api/integrations/workspaces/${workspaceSlug}/github/installations/${installationId}/`));
  }

  disconnectInstallation(workspaceSlug: string, installationId: string): Promise<void> {
    return unwrap(this.delete(`/api/integrations/workspaces/${workspaceSlug}/github/installations/${installationId}/`));
  }

  listUserMappings(workspaceSlug: string): Promise<TGitHubUserMapping[]> {
    return unwrap(this.get(`/api/integrations/workspaces/${workspaceSlug}/github/user-mappings/`));
  }

  addUserMapping(workspaceSlug: string, data: { login: string; user_id: string }): Promise<TGitHubUserMapping> {
    return unwrap(this.post(`/api/integrations/workspaces/${workspaceSlug}/github/user-mappings/`, data));
  }

  removeUserMapping(workspaceSlug: string, mappingId: string): Promise<void> {
    return unwrap(this.delete(`/api/integrations/workspaces/${workspaceSlug}/github/user-mappings/${mappingId}/`));
  }

  getMyAccount(): Promise<{ account: TGitHubAccount | null }> {
    return unwrap(this.get(`/api/integrations/users/me/github/`));
  }

  connectMyAccount(nextPath: string): Promise<{ url: string }> {
    return unwrap(this.post(`/api/integrations/users/me/github/connect/`, { next_path: nextPath }));
  }

  disconnectMyAccount(): Promise<void> {
    return unwrap(this.delete(`/api/integrations/users/me/github/`));
  }
}

export const githubIntegrationService = new GitHubIntegrationService();
