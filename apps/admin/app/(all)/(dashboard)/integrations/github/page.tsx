/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useEffect, useState } from "react";
import { useSearchParams } from "react-router";
import useSWR from "swr";
import { Button } from "@makeplane/propel/components/button";
import { Skeleton } from "@plane/blocks/skeleton";
import { setToast } from "@plane/blocks/toast";
// components
import { CopyField } from "@/components/common/copy-field";
import { PageWrapper } from "@/components/common/page-wrapper";
// local
import type { Route } from "./+types/page";
import { CreateAppForm } from "./create-form";
import { ManualCredentialsForm } from "./manual-form";
import { githubAppService } from "./service";
import type { TGitHubAppStatus } from "./service";
import { GitHubAdminTabs } from "./tabs";

function StatusRow({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-center justify-between gap-4 border-b border-subtle py-2 last:border-0">
      <span className="text-body-sm-regular text-tertiary">{label}</span>
      <span className="text-body-sm-medium break-all text-primary">{value || "—"}</span>
    </div>
  );
}

function ConfiguredApp({ status, onChange }: { status: TGitHubAppStatus; onChange: () => void }) {
  const [busy, setBusy] = useState(false);

  const toggle = async () => {
    setBusy(true);
    try {
      await githubAppService.setEnabled(!status.enabled);
      setToast({
        type: "success",
        title: status.enabled ? "GitHub integration turned off" : "GitHub integration turned on",
      });
      onChange();
    } catch (error) {
      setToast({ type: "error", title: "Couldn't update", message: (error as Error).message });
    } finally {
      setBusy(false);
    }
  };

  const remove = async () => {
    if (
      !window.confirm(
        "Remove the GitHub App credentials from this instance? Workspaces stop syncing until a new App is set up."
      )
    )
      return;
    setBusy(true);
    try {
      await githubAppService.remove();
      setToast({ type: "success", title: "GitHub App removed" });
      onChange();
    } catch (error) {
      setToast({ type: "error", title: "Couldn't remove", message: (error as Error).message });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-8">
      <div className="flex flex-wrap items-center justify-between gap-4 rounded-lg border border-subtle bg-layer-1 p-4">
        <div>
          <div className="text-h6-medium text-primary">
            {status.enabled ? "GitHub integration is on" : "GitHub integration is off"}
          </div>
          <div className="text-body-sm-regular text-tertiary">
            {status.enabled
              ? "Workspace admins can connect GitHub organizations from their workspace settings."
              : "Turn it on to let workspace admins connect GitHub. Webhooks are rejected while it's off."}
          </div>
        </div>
        <Button
          variant={status.enabled ? "secondary" : "primary"}
          size="md"
          stretch="auto"
          loading={busy}
          label={status.enabled ? "Turn off" : "Turn on"}
          onClick={() => void toggle()}
        />
      </div>

      <div>
        <div className="flex flex-wrap items-center gap-2 pb-2">
          <div className="text-h6-medium text-primary">GitHub App</div>
          <span className="rounded-full border border-subtle bg-layer-2 px-2.5 py-0.5 text-body-xs-medium text-secondary">
            {status.edition_label || "GitHub.com"}
          </span>
        </div>
        <div className="rounded-lg border border-subtle px-4">
          <StatusRow label="Name (slug)" value={status.slug} />
          <StatusRow label="App ID" value={status.app_id} />
          <StatusRow label="Client ID" value={status.client_id} />
          <StatusRow label="Owner" value={status.owner} />
          <StatusRow label="GitHub host" value={status.host} />
          <StatusRow label="API base URL" value={status.api_base_url || ""} />
          <StatusRow
            label="Secrets"
            value={[
              status.has_private_key ? "private key ✓" : "private key missing",
              status.has_webhook_secret ? "webhook secret ✓" : "webhook secret missing",
              status.has_client_secret ? "client secret ✓" : "client secret missing",
            ].join(" · ")}
          />
        </div>
        {status.html_url && (
          <a
            href={status.html_url}
            target="_blank"
            rel="noreferrer"
            className="mt-2 inline-block text-body-sm-medium text-accent-primary hover:underline"
          >
            Open the App on GitHub
          </a>
        )}
      </div>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        <CopyField label="Webhook URL" url={status.urls.webhook} description="GitHub sends events here." />
        <CopyField
          label="Callback URL"
          url={status.urls.oauth_callback}
          description="Used when people connect their GitHub account."
        />
        <CopyField
          label="Setup URL"
          url={status.urls.setup}
          description="GitHub redirects here after the App is installed or updated."
        />
      </div>

      <details className="rounded-lg border border-subtle p-4">
        <summary className="cursor-pointer text-body-sm-medium text-primary">Update credentials manually</summary>
        <div className="pt-4">
          <ManualCredentialsForm status={status} onSaved={onChange} />
        </div>
      </details>

      <Button
        variant="danger"
        size="md"
        stretch="auto"
        loading={busy}
        label="Remove GitHub App"
        onClick={() => void remove()}
      />
    </div>
  );
}

function GitHubAppPage(_props: Route.ComponentProps) {
  const [searchParams, setSearchParams] = useSearchParams();
  const { data: status, mutate, error } = useSWR("GITHUB_APP_STATUS", () => githubAppService.status());

  useEffect(() => {
    const created = searchParams.get("created");
    const failure = searchParams.get("error");
    if (!created && !failure) return;
    if (created)
      setToast({ type: "success", title: "GitHub App created", message: "Turn the integration on to finish." });
    if (failure) setToast({ type: "error", title: "GitHub App setup failed", message: failure });
    setSearchParams({}, { replace: true });
  }, [searchParams, setSearchParams]);

  return (
    <PageWrapper
      header={{
        title: "GitHub",
        description:
          "Create the GitHub App that links work items with branches, pull requests, commits and GitHub issues in every workspace.",
      }}
    >
      <GitHubAdminTabs active="setup" />
      {error ? (
        <div className="text-body-sm-regular text-danger-primary">{(error as Error).message}</div>
      ) : !status ? (
        <Skeleton className="space-y-6">
          <Skeleton.Item height="60px" width="60%" />
          <Skeleton.Item height="160px" width="100%" />
        </Skeleton>
      ) : status.configured ? (
        <ConfiguredApp status={status} onChange={() => void mutate()} />
      ) : (
        <div className="space-y-10">
          <CreateAppForm status={status} />
          <details className="rounded-lg border border-subtle p-4">
            <summary className="cursor-pointer text-body-sm-medium text-primary">
              Already have a GitHub App? Enter its credentials
            </summary>
            <div className="pt-4">
              <ManualCredentialsForm status={status} onSaved={() => void mutate()} />
            </div>
          </details>
        </div>
      )}
    </PageWrapper>
  );
}

export const meta: Route.MetaFunction = () => [{ title: "GitHub - God Mode" }];

export default GitHubAppPage;
