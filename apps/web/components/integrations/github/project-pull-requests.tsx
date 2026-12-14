/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useState } from "react";
import Link from "next/link";
import { useSearchParams } from "react-router";
import useSWR from "swr";
import { CloseOutline, FilterOutline, RefreshOutline, SearchOutline } from "@makeplane/propel/icons";
import { cn } from "@plane/utils";
// services
import { githubIntegrationService } from "@/services/integrations/github-integration.service";
// local
import { ProjectAgentQueueView } from "./agent-queue";
import { PullRequestListItem } from "./pull-request-list-item";
import type { TProjectPullRequestsParams } from "./types";

const PAGE_SIZE = 50;

const STATE_OPTIONS = [
  { value: "", label: "All" },
  { value: "open", label: "Open" },
  { value: "draft", label: "Draft" },
  { value: "merged", label: "Merged" },
  { value: "closed", label: "Closed" },
] as const;

const controlClassName =
  "h-8 min-w-0 rounded-md border border-subtle bg-layer-2 px-2.5 text-body-xs-regular text-primary pointer-coarse:text-[16px] placeholder:text-placeholder focus:border-accent-strong focus:outline-none";

function FilterChip({ label, onRemove }: { label: string; onRemove: () => void }) {
  return (
    <span className="inline-flex max-w-full items-center gap-1 rounded-full border border-subtle bg-layer-1 py-0.5 pr-1 pl-2.5 text-caption-sm-medium text-secondary">
      <span className="truncate">{label}</span>
      <button
        type="button"
        aria-label={`Remove filter ${label}`}
        onClick={onRemove}
        className="rounded-full p-0.5 text-tertiary hover:bg-layer-2 hover:text-primary pointer-coarse:p-1"
      >
        <CloseOutline className="size-3" />
      </button>
    </span>
  );
}

function ProjectPullRequestsList({ workspaceSlug, projectId }: { workspaceSlug: string; projectId: string }) {
  const [stateFilter, setStateFilter] = useState("");
  const [showFilters, setShowFilters] = useState(false);
  const [author, setAuthor] = useState("");
  const [repository, setRepository] = useState("");
  const [linked, setLinked] = useState<"" | "linked" | "unlinked">("");
  const [failing, setFailing] = useState(false);
  const [queryInput, setQueryInput] = useState("");
  const [query, setQuery] = useState("");
  const [offset, setOffset] = useState(0);

  const params: TProjectPullRequestsParams = {
    state: stateFilter ? [stateFilter] : undefined,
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
    stateFilter,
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

  /** Apply a filter change and jump back to the first page. */
  const updateFilter = (apply: () => void) => {
    setOffset(0);
    apply();
  };

  const hasFilters =
    Boolean(stateFilter) || Boolean(author) || Boolean(repository) || Boolean(linked) || failing || Boolean(query);

  const clearFilters = () => {
    setStateFilter("");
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

  const activeFilterCount = [author, repository, linked, failing].filter(Boolean).length;

  const filterChips: { key: string; label: string; onRemove: () => void }[] = [];
  if (repository) {
    const repo = repositories.find((item) => item.id === repository);
    filterChips.push({
      key: "repository",
      label: repo?.full_name.split("/").pop() ?? "Repository",
      onRemove: () => updateFilter(() => setRepository("")),
    });
  }
  if (author)
    filterChips.push({
      key: "author",
      label: `@${author}`,
      onRemove: () => updateFilter(() => setAuthor("")),
    });
  if (linked)
    filterChips.push({
      key: "linked",
      label: linked === "linked" ? "Linked" : "Unlinked",
      onRemove: () => updateFilter(() => setLinked("")),
    });
  if (failing)
    filterChips.push({
      key: "failing",
      label: "Failing checks",
      onRemove: () => updateFilter(() => setFailing(false)),
    });

  return (
    <div className="mx-auto w-full max-w-5xl space-y-3 px-3 pt-3 pb-4 sm:px-6 sm:pb-6">
      <div className="space-y-3">
        <div className="flex items-center gap-2">
          <form
            className="relative min-w-0 flex-1"
            onSubmit={(event) => {
              event.preventDefault();
              updateFilter(() => setQuery(queryInput.trim()));
            }}
          >
            <SearchOutline className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-placeholder" />
            <input
              type="search"
              value={queryInput}
              onChange={(event) => {
                setQueryInput(event.target.value);
                if (event.target.value === "") updateFilter(() => setQuery(""));
              }}
              placeholder="Search pull requests"
              aria-label="Search pull requests by title, number or author"
              className={cn(controlClassName, "w-full pl-8")}
            />
          </form>

          <button
            type="button"
            aria-expanded={showFilters}
            aria-controls="pr-filters"
            onClick={() => setShowFilters((value) => !value)}
            className={cn(
              "inline-flex h-8 shrink-0 items-center gap-1.5 rounded-md border px-2.5 text-body-xs-medium transition-colors",
              showFilters || activeFilterCount > 0
                ? "border-accent-strong bg-accent-subtle text-accent-primary"
                : "border-subtle bg-layer-1 text-secondary hover:text-primary"
            )}
          >
            <FilterOutline className="size-3.5" />
            <span className="hidden sm:inline">Filters</span>
            {activeFilterCount > 0 && (
              <span className="rounded-full bg-accent-primary px-1.5 text-caption-sm-medium text-on-color">
                {activeFilterCount}
              </span>
            )}
          </button>

          <button
            type="button"
            aria-label="Refresh pull requests"
            onClick={() => void mutate()}
            className="inline-flex size-8 shrink-0 items-center justify-center rounded-md border border-subtle bg-layer-1 text-secondary hover:text-primary"
          >
            <RefreshOutline className={cn("size-3.5", isValidating && "animate-spin")} />
          </button>
        </div>

        {showFilters && (
          <div
            id="pr-filters"
            className="grid grid-cols-1 gap-2 rounded-lg border border-subtle bg-layer-1 p-3 sm:grid-cols-2 lg:grid-cols-4"
          >
            {repositories.length > 1 && (
              <select
                aria-label="Filter by repository"
                className={controlClassName}
                value={repository}
                onChange={(event) => updateFilter(() => setRepository(event.target.value))}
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
                className={controlClassName}
                value={author}
                onChange={(event) => updateFilter(() => setAuthor(event.target.value))}
              >
                <option value="">Any author</option>
                {authors.map((login) => (
                  <option key={login} value={login}>
                    @{login}
                  </option>
                ))}
              </select>
            )}
            <select
              aria-label="Filter by linked work items"
              className={controlClassName}
              value={linked}
              onChange={(event) => updateFilter(() => setLinked(event.target.value as "" | "linked" | "unlinked"))}
            >
              <option value="">Any work item link</option>
              <option value="linked">Linked to a work item</option>
              <option value="unlinked">Not linked</option>
            </select>
            <label className="flex h-8 cursor-pointer items-center gap-2 px-1 text-body-xs-regular text-secondary">
              <input
                type="checkbox"
                checked={failing}
                onChange={(event) => updateFilter(() => setFailing(event.target.checked))}
                className="size-3.5"
              />
              Only failing checks
            </label>
          </div>
        )}

        <div className="flex items-center justify-between gap-3 border-b border-subtle">
          <div role="tablist" aria-label="Pull request state" className="-mb-px flex overflow-x-auto">
            {STATE_OPTIONS.map((option) => {
              const active = stateFilter === option.value;
              return (
                <button
                  key={option.value || "all"}
                  type="button"
                  role="tab"
                  aria-selected={active}
                  onClick={() => updateFilter(() => setStateFilter(option.value))}
                  className={cn(
                    "shrink-0 border-b-2 px-3 py-2 text-body-xs-medium whitespace-nowrap transition-colors",
                    active
                      ? "border-accent-primary text-primary"
                      : "border-transparent text-tertiary hover:text-secondary"
                  )}
                >
                  {option.label}
                </button>
              );
            })}
          </div>
          <span className="hidden shrink-0 text-caption-sm-regular text-tertiary sm:inline">
            {total} {total === 1 ? "pull request" : "pull requests"}
          </span>
        </div>

        {(filterChips.length > 0 || query) && (
          <div className="flex flex-wrap items-center gap-1.5">
            {query && (
              <FilterChip
                label={`“${query}”`}
                onRemove={() =>
                  updateFilter(() => {
                    setQueryInput("");
                    setQuery("");
                  })
                }
              />
            )}
            {filterChips.map((chip) => (
              <FilterChip key={chip.key} label={chip.label} onRemove={chip.onRemove} />
            ))}
            <button
              type="button"
              onClick={clearFilters}
              className="px-1 text-caption-sm-medium text-accent-primary hover:underline"
            >
              Clear all
            </button>
          </div>
        )}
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
        <div className="flex items-center justify-between gap-3 text-body-xs-regular text-tertiary">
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

const VIEWS = [
  { value: "prs", label: "Pull requests" },
  { value: "agents", label: "Agent queue" },
] as const;

/** The project's development page: its pull requests, or the work items queued for coding agents. */
export function ProjectPullRequestsView({ workspaceSlug, projectId }: { workspaceSlug: string; projectId: string }) {
  const [searchParams, setSearchParams] = useSearchParams();
  const view = searchParams.get("view") === "agents" ? "agents" : "prs";

  const select = (value: string) => {
    const next = new URLSearchParams(searchParams);
    if (value === "prs") next.delete("view");
    else next.set("view", value);
    setSearchParams(next, { replace: true });
  };

  return (
    <>
      <div className="mx-auto w-full max-w-5xl px-3 pt-4 sm:px-6 sm:pt-6">
        <div role="tablist" aria-label="Development view" className="inline-flex rounded-md bg-layer-2 p-0.5">
          {VIEWS.map((option) => (
            <button
              key={option.value}
              type="button"
              role="tab"
              aria-selected={view === option.value}
              onClick={() => select(option.value)}
              className={cn(
                "rounded-sm px-3 py-1 text-body-xs-medium transition-colors pointer-coarse:py-1.5",
                view === option.value
                  ? "bg-surface-1 text-primary shadow-raised-100"
                  : "text-tertiary hover:text-secondary"
              )}
            >
              {option.label}
            </button>
          ))}
        </div>
      </div>
      {view === "agents" ? (
        <div className="mx-auto w-full max-w-5xl px-3 pt-3 pb-4 sm:px-6 sm:pb-6">
          <ProjectAgentQueueView workspaceSlug={workspaceSlug} projectId={projectId} />
        </div>
      ) : (
        <ProjectPullRequestsList workspaceSlug={workspaceSlug} projectId={projectId} />
      )}
    </>
  );
}
