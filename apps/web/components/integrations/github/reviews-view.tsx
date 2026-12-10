/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import Link from "next/link";
import useSWR from "swr";
import { RefreshOutline } from "@makeplane/propel/icons";
// services
import { githubIntegrationService } from "@/services/integrations/github-integration.service";
// local
import { PullRequestListItem } from "./pull-request-list-item";
import type { TPullRequestListItem } from "./types";

function ReviewSection({
  title,
  emptyText,
  items,
  workspaceSlug,
}: {
  title: string;
  emptyText: string;
  items: TPullRequestListItem[];
  workspaceSlug: string;
}) {
  return (
    <section className="space-y-2">
      <div className="flex items-center justify-between">
        <h2 className="text-body-md-medium text-primary">
          {title} <span className="text-body-sm-regular text-tertiary">({items.length})</span>
        </h2>
      </div>
      {items.length === 0 ? (
        <div className="rounded-lg border border-subtle bg-layer-1/50 px-4 py-6 text-body-sm-regular text-tertiary">
          {emptyText}
        </div>
      ) : (
        <div className="divide-y divide-subtle rounded-lg border border-subtle bg-surface-1">
          {items.map((pr) => (
            <PullRequestListItem key={pr.id} pr={pr} workspaceSlug={workspaceSlug} />
          ))}
        </div>
      )}
    </section>
  );
}

export function GitHubReviewsView({ workspaceSlug }: { workspaceSlug: string }) {
  const { data, error, isValidating, mutate } = useSWR(
    `GITHUB_REVIEWS_${workspaceSlug}`,
    () => githubIntegrationService.getReviews(workspaceSlug),
    { revalidateOnFocus: true }
  );

  if (error) {
    return (
      <div className="p-6 text-body-sm-regular text-danger-primary">
        Couldn&apos;t load your GitHub reviews. Try refreshing.
      </div>
    );
  }

  if (!data) {
    return (
      <div className="space-y-4 p-6">
        <div className="h-24 animate-pulse rounded-lg bg-layer-1" />
        <div className="h-24 animate-pulse rounded-lg bg-layer-1" />
      </div>
    );
  }

  if (!data.enabled) {
    return (
      <div className="p-6">
        <div className="rounded-lg border border-subtle bg-layer-1 p-6">
          <div className="text-h6-medium text-primary">GitHub integration is turned off</div>
          <p className="mt-1 text-body-sm-regular text-tertiary">
            Ask an instance admin to enable GitHub in God Mode, then connect a repository in{" "}
            <Link href={`/${workspaceSlug}/settings/integrations`} className="text-accent-primary hover:underline">
              workspace integrations
            </Link>
            .
          </p>
        </div>
      </div>
    );
  }

  const logins = data.logins ?? [];
  if (logins.length === 0) {
    return (
      <div className="p-6">
        <div className="rounded-lg border border-subtle bg-layer-1 p-6">
          <div className="text-h6-medium text-primary">Connect your GitHub account</div>
          <p className="mt-1 text-body-sm-regular text-tertiary">
            Link your personal GitHub account (or ask a workspace admin to map your GitHub username) to see pull
            requests awaiting your review and your open PRs here.
          </p>
          <div className="mt-4">
            <Link
              href={`/${workspaceSlug}/settings/integrations`}
              className="inline-flex items-center rounded-md bg-accent-primary px-3 py-1.5 text-body-sm-medium text-on-color hover:bg-accent-primary/90"
            >
              Open GitHub settings
            </Link>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="mx-auto w-full max-w-5xl space-y-8 p-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="text-body-sm-regular text-tertiary">
          Showing pull requests for{" "}
          <span className="font-mono text-primary">{logins.map((l) => `@${l}`).join(", ")}</span>
        </div>
        <div className="flex items-center gap-3">
          <button
            type="button"
            className="inline-flex items-center gap-1.5 rounded-md border border-subtle bg-layer-1 px-2.5 py-1 text-body-xs-medium text-secondary hover:text-primary"
            onClick={() => void mutate()}
          >
            <RefreshOutline className={isValidating ? "size-3.5 animate-spin" : "size-3.5"} />
            Refresh
          </button>
          <Link
            href={`/${workspaceSlug}/settings/integrations`}
            className="text-body-xs-medium text-accent-primary hover:underline"
          >
            GitHub settings
          </Link>
        </div>
      </div>

      <ReviewSection
        title="Awaiting your review"
        emptyText="No open pull requests are waiting for your review."
        items={data.awaiting_review ?? []}
        workspaceSlug={workspaceSlug}
      />

      <ReviewSection
        title="Your open pull requests"
        emptyText="You have no open or draft pull requests in connected repositories."
        items={data.my_open ?? []}
        workspaceSlug={workspaceSlug}
      />

      <ReviewSection
        title="Recently merged"
        emptyText="None of your pull requests were merged in the last 14 days."
        items={data.recently_merged ?? []}
        workspaceSlug={workspaceSlug}
      />
    </div>
  );
}
