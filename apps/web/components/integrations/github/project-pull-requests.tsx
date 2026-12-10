/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useState } from "react";
import Link from "next/link";
import useSWR from "swr";
import { RefreshOutline } from "@makeplane/propel/icons";
import { cn } from "@plane/utils";
// services
import { githubIntegrationService } from "@/services/integrations/github-integration.service";
// local
import { PullRequestListItem } from "./pull-request-list-item";
import type { TProjectPullRequestsParams } from "./types";

const PAGE_SIZE = 50;

const STATE_OPTIONS = [
  { value: "open", label: "Open" },
  { value: "draft", label: "Draft" },
  { value: "merged", label: "Merged" },
  { value: "closed", label: "Closed" },
] as const;

const selectClassName =
  "rounded-md border border-subtle bg-layer-2 px-2.5 py-1.5 text-body-xs-regular text-primary focus:border-accent-strong focus:outline-none";

export function ProjectPullRequestsView({ workspaceSlug, projectId }: { workspaceSlug: string; projectId: string }) {
  const [selectedStates, setSelectedStates] = useState<string[]>([]);
  const [author, setAuthor] = useState("");
  const [repository, setRepository] = useState("");
  const [linked, setLinked] = useState<"" | "linked" | "unlinked">("");
  const [failing, setFailing] = useState(false);
  const [queryInput, setQueryInput] = useState("");
  const [query, setQuery] = useState("");
  const [offset, setOffset] = useState(0);

  const params: TProjectPullRequestsParams = {
    state: selectedStates.length > 0 ? selectedStates : undefined,
    author: author || undefined,
    repository: repository || undefined,
    linked: linked || undefined,
    failing: failing || undefined,
    q: query || undefined,
    limit: PAGE_SIZE,
    offset,
  };

  const swrKey = [
    "GITHUB_PROJECT_PRS",
    workspaceSlug,
    projectId,
    selectedStates.join(","),
    author,
    repository,
    linked,
    failing ? "1" : "0",
    query,
    offset,
  ];

  const { data, error, isValidating, mutate } = useSWR(
    swrKey,
    () => githubIntegrationService.getProjectPullRequests(workspaceSlug, projectId, params),
    { keepPreviousData: true, revalidateOnFocus: true }
  );

  const toggleState = (value: string) => {
    setOffset(0);
    setSelectedStates((prev) => (prev.includes(value) ? prev.filter((item) => item !== value) : [...prev, value]));
  };

  const hasFilters =
    selectedStates.length > 0 || Boolean(author) || Boolean(repository) || Boolean(linked) || failing || Boolean(query);

  const clearFilters = () => {
    setSelectedStates([]);
    setAuthor("");
    setRepository("");
    setLinked("");
    setFailing(false);
    setQueryInput("");
    setQuery("");
    setOffset(0);
  };

  if (error) {
    return (
      <div className="p-6 text-body-sm-regular text-danger-primary">
        Couldn&apos;t load pull requests for this project.
      </div>
    );
  }

  if (!data) {
    return (
      <div className="space-y-3 p-6">
        <div className="h-10 animate-pulse rounded-lg bg-layer-1" />
        <div className="h-40 animate-pulse rounded-lg bg-layer-1" />
      </div>
    );
  }

  if (!data.enabled) {
    return (
      <div className="p-6">
        <div className="rounded-lg border border-subtle bg-layer-1 p-6">
          <div className="text-h6-medium text-primary">GitHub integration is turned off</div>
          <p className="mt-1 text-body-sm-regular text-tertiary">
            Enable GitHub in God Mode and connect repositories in{" "}
            <Link href={`/${workspaceSlug}/settings/integrations`} className="text-accent-primary hover:underline">
              workspace integrations
            </Link>{" "}
            to see pull requests here.
          </p>
        </div>
      </div>
    );
  }

  const results = data.results ?? [];
  const total = data.total ?? 0;
  const repositories = data.repositories ?? [];
  const authors = data.authors ?? [];

  return (
    <div className="mx-auto w-full max-w-6xl space-y-4 p-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-1.5">
          {STATE_OPTIONS.map((option) => {
            const active = selectedStates.includes(option.value);
            return (
              <button
                key={option.value}
                type="button"
                onClick={() => toggleState(option.value)}
                className={cn(
                  "rounded-md border px-2.5 py-1 text-body-xs-medium transition-colors",
                  active
                    ? "border-accent-strong bg-accent-subtle text-accent-primary"
                    : "border-subtle bg-layer-1 text-secondary hover:text-primary"
                )}
              >
                {option.label}
              </button>
            );
          })}
          <button
            type="button"
            onClick={() => {
              setOffset(0);
              setFailing((value) => !value);
            }}
            className={cn(
              "rounded-md border px-2.5 py-1 text-body-xs-medium transition-colors",
              failing
                ? "border-danger-strong bg-danger-subtle text-danger-primary"
                : "border-subtle bg-layer-1 text-secondary hover:text-primary"
            )}
          >
            Failing checks
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <form
            onSubmit={(event) => {
              event.preventDefault();
              setOffset(0);
              setQuery(queryInput);
            }}
          >
            <input
              type="search"
              value={queryInput}
              onChange={(event) => {
                setQueryInput(event.target.value);
                if (event.target.value === "") {
                  setOffset(0);
                  setQuery("");
                }
              }}
              placeholder="Search title, #number, author"
              aria-label="Search pull requests"
              className={`${selectClassName} w-52`}
            />
          </form>

          {repositories.length > 1 && (
            <select
              aria-label="Filter by repository"
              className={selectClassName}
              value={repository}
              onChange={(event) => {
                setOffset(0);
                setRepository(event.target.value);
              }}
            >
              <option value="">All repositories</option>
              {repositories.map((repo) => (
                <option key={repo.id} value={repo.id}>
                  {repo.full_name}
                </option>
              ))}
            </select>
          )}

          {authors.length > 0 && (
            <select
              aria-label="Filter by author"
              className={selectClassName}
              value={author}
              onChange={(event) => {
                setOffset(0);
                setAuthor(event.target.value);
              }}
            >
              <option value="">All authors</option>
              {authors.map((login) => (
                <option key={login} value={login}>
                  @{login}
                </option>
              ))}
            </select>
          )}

          <select
            aria-label="Filter by linked work items"
            className={selectClassName}
            value={linked}
            onChange={(event) => {
              setOffset(0);
              setLinked(event.target.value as "" | "linked" | "unlinked");
            }}
          >
            <option value="">Linked and unlinked</option>
            <option value="linked">Linked to work item</option>
            <option value="unlinked">Unlinked</option>
          </select>

          {hasFilters && (
            <button
              type="button"
              onClick={clearFilters}
              className="text-body-xs-medium text-accent-primary hover:underline"
            >
              Clear
            </button>
          )}

          <button
            type="button"
            aria-label="Refresh pull requests"
            onClick={() => void mutate()}
            className="inline-flex items-center rounded-md border border-subtle bg-layer-1 p-1.5 text-secondary hover:text-primary"
          >
            <RefreshOutline className={isValidating ? "size-3.5 animate-spin" : "size-3.5"} />
          </button>
        </div>
      </div>

      {results.length === 0 ? (
        <div className="rounded-lg border border-subtle bg-layer-1/50 px-6 py-10 text-center">
          <div className="text-body-md-medium text-primary">
            {hasFilters ? "No pull requests match these filters" : "No pull requests yet"}
          </div>
          <p className="mt-1 text-body-sm-regular text-tertiary">
            {hasFilters ? (
              "Try adjusting or clearing your filters."
            ) : (
              <>
                Pull requests appear here once a repository is mapped to this project or a PR links to one of its work
                items. Manage mappings in{" "}
                <Link href={`/${workspaceSlug}/settings/integrations`} className="text-accent-primary hover:underline">
                  workspace integrations
                </Link>
                .
              </>
            )}
          </p>
        </div>
      ) : (
        <div className="divide-y divide-subtle rounded-lg border border-subtle bg-surface-1">
          {results.map((pr) => (
            <PullRequestListItem key={pr.id} pr={pr} workspaceSlug={workspaceSlug} />
          ))}
        </div>
      )}

      {total > PAGE_SIZE && (
        <div className="flex items-center justify-between text-body-xs-regular text-tertiary">
          <span>
            Showing {offset + 1}–{Math.min(offset + results.length, total)} of {total}
          </span>
          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={offset === 0}
              onClick={() => setOffset((prev) => Math.max(0, prev - PAGE_SIZE))}
              className="rounded-md border border-subtle bg-layer-1 px-2.5 py-1 text-secondary hover:text-primary disabled:opacity-40"
            >
              Previous
            </button>
            <button
              type="button"
              disabled={offset + PAGE_SIZE >= total}
              onClick={() => setOffset((prev) => prev + PAGE_SIZE)}
              className="rounded-md border border-subtle bg-layer-1 px-2.5 py-1 text-secondary hover:text-primary disabled:opacity-40"
            >
              Next
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
