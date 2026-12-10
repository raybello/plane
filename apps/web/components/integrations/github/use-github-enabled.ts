/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import useSWR from "swr";
// services
import { githubIntegrationService } from "@/services/integrations/github-integration.service";

/**
 * Returns true when the GitHub integration is enabled on the instance and at least one
 * installation is connected to the workspace. Shares the SWR cache with the settings page.
 */
export function useGitHubWorkspaceEnabled(workspaceSlug: string | undefined): boolean {
  const { data } = useSWR(
    workspaceSlug ? `GITHUB_INTEGRATION_${workspaceSlug}` : null,
    () => githubIntegrationService.getWorkspace(workspaceSlug as string),
    { dedupingInterval: 60_000, revalidateOnFocus: false, shouldRetryOnError: false }
  );
  return Boolean(data?.app?.enabled && data.installations.length > 0);
}
