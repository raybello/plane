/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useState } from "react";
import { observer } from "mobx-react";
import useSWR from "swr";
import { Button } from "@makeplane/propel/components/button";
import { setToast } from "@plane/blocks/toast";
// hooks
import { useMember } from "@/hooks/store/use-member";
// services
import { githubIntegrationService } from "@/services/integrations/github-integration.service";

const inputClassName =
  "rounded-md border border-subtle bg-layer-2 px-3 py-1.5 text-body-sm-regular text-primary placeholder:text-placeholder focus:border-accent-strong focus:outline-none";

export const GitHubUserMappings = observer(function GitHubUserMappings({ workspaceSlug }: { workspaceSlug: string }) {
  const {
    workspace: { getWorkspaceMemberIds, getWorkspaceMemberDetails },
  } = useMember();
  const { data: mappings, mutate } = useSWR(`GITHUB_USER_MAPPINGS_${workspaceSlug}`, () =>
    githubIntegrationService.listUserMappings(workspaceSlug)
  );
  const [login, setLogin] = useState("");
  const [userId, setUserId] = useState("");
  const [busy, setBusy] = useState(false);

  const memberIds = getWorkspaceMemberIds(workspaceSlug) ?? [];

  const add = async () => {
    setBusy(true);
    try {
      await githubIntegrationService.addUserMapping(workspaceSlug, { login: login.trim(), user_id: userId });
      setLogin("");
      setUserId("");
      void mutate();
    } catch (error) {
      setToast({ type: "error", title: "Couldn't add mapping", message: (error as { error?: string })?.error });
    } finally {
      setBusy(false);
    }
  };

  const remove = async (mappingId: string) => {
    try {
      await githubIntegrationService.removeUserMapping(workspaceSlug, mappingId);
      void mutate();
    } catch (error) {
      setToast({ type: "error", title: "Couldn't remove mapping", message: (error as { error?: string })?.error });
    }
  };

  return (
    <section className="space-y-4">
      <div>
        <h4 className="text-h6-medium text-primary">People on GitHub</h4>
        <p className="text-body-sm-regular text-tertiary">
          Members who connect their own GitHub account are matched automatically. Map anyone else here, for example
          people who only use GitHub.
        </p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <input
          className={inputClassName}
          placeholder="GitHub username"
          value={login}
          onChange={(event) => setLogin(event.target.value)}
        />
        <select className={inputClassName} value={userId} onChange={(event) => setUserId(event.target.value)}>
          <option value="">Plane member…</option>
          {memberIds.map((id) => {
            const details = getWorkspaceMemberDetails(id);
            if (!details) return null;
            return (
              <option key={id} value={details.member.id}>
                {details.member.display_name}
              </option>
            );
          })}
        </select>
        <Button
          variant="secondary"
          size="sm"
          stretch="auto"
          loading={busy}
          disabled={!login.trim() || !userId}
          label="Add"
          onClick={() => void add()}
        />
      </div>
      {mappings && mappings.length > 0 && (
        <ul className="divide-y divide-subtle rounded-lg border border-subtle">
          {mappings.map((mapping) => (
            <li key={mapping.id} className="flex items-center justify-between gap-3 px-4 py-2.5">
              <span className="text-body-sm-regular text-primary">
                @{mapping.login} → {mapping.user.display_name}
              </span>
              <button
                type="button"
                className="text-body-xs-medium text-danger-primary hover:underline"
                onClick={() => void remove(mapping.id)}
              >
                Remove
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
});
