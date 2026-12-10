/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

export type TGitHubAccount = {
  id: string;
  login: string;
  avatar_url: string;
  host: string;
  external_user_id: number;
  connected_at: string;
};

export type TGitHubRepository = {
  id: string;
  external_repo_id: number;
  full_name: string;
  default_branch: string;
  is_private: boolean;
  is_archived: boolean;
  html_url: string;
};

export type TGitHubInstallation = {
  id: string;
  host: string;
  external_installation_id: number;
  account_login: string;
  account_type: string;
  account_avatar_url: string;
  repository_selection: "all" | "selected";
  suspended: boolean;
  installed_by: string | null;
  created_at: string;
  settings_url: string;
  repositories: TGitHubRepository[];
};

export type TWorkspaceGitHub = {
  app: { configured: boolean; enabled: boolean; slug: string; host: string; html_url: string };
  installations: TGitHubInstallation[];
  account: TGitHubAccount | null;
  is_admin: boolean;
};

export type TGitHubUserMapping = {
  id: string;
  login: string;
  external_user_id: number;
  user: { id: string; display_name: string; email: string };
};
