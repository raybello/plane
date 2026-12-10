/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useState } from "react";
import { Button } from "@makeplane/propel/components/button";
import { setToast } from "@plane/blocks/toast";
// services
import { githubIntegrationService } from "@/services/integrations/github-integration.service";
// local
import type { TGitHubAccount } from "./types";

type Props = {
  account: TGitHubAccount | null;
  nextPath: string;
  onChange: () => void;
};

export function GitHubPersonalAccount(props: Props) {
  const { account, nextPath, onChange } = props;
  const [busy, setBusy] = useState(false);

  const connect = async () => {
    setBusy(true);
    try {
      const { url } = await githubIntegrationService.connectMyAccount(nextPath);
      window.location.href = url;
    } catch (error) {
      setToast({ type: "error", title: "Couldn't connect GitHub", message: (error as { error?: string })?.error });
      setBusy(false);
    }
  };

  const disconnect = async () => {
    if (
      !window.confirm("Disconnect your GitHub account? Comments and assignments from GitHub stop being linked to you.")
    )
      return;
    setBusy(true);
    try {
      await githubIntegrationService.disconnectMyAccount();
      setToast({ type: "success", title: "GitHub account disconnected" });
      onChange();
    } catch (error) {
      setToast({ type: "error", title: "Couldn't disconnect", message: (error as { error?: string })?.error });
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="space-y-4">
      <div>
        <h4 className="text-h6-medium text-primary">Your GitHub account</h4>
        <p className="text-body-sm-regular text-tertiary">
          Connect your account so pull requests, reviews and comments from GitHub are attributed to you, and so you can
          be assigned from GitHub.
        </p>
      </div>
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-subtle bg-layer-1 p-4">
        {account ? (
          <div className="flex min-w-0 items-center gap-3">
            {account.avatar_url && <img src={account.avatar_url} alt="" className="size-8 shrink-0 rounded-full" />}
            <div className="min-w-0">
              <div className="truncate text-body-sm-medium text-primary">@{account.login}</div>
              <div className="text-body-xs-regular text-tertiary">Connected on {account.host}</div>
            </div>
          </div>
        ) : (
          <div className="text-body-sm-regular text-tertiary">Not connected</div>
        )}
        <Button
          variant={account ? "secondary" : "primary"}
          size="sm"
          stretch="auto"
          loading={busy}
          label={account ? "Disconnect" : "Connect GitHub account"}
          onClick={() => void (account ? disconnect() : connect())}
        />
      </div>
    </section>
  );
}
