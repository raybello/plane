# Plane GitHub Development MCP Tools

This module (`apps/api/plane/integrations/mcp/`) exposes Plane's GitHub development endpoints (F8.1) and the agent endpoints (`AGENT_PLAN.md` A/B) as Model Context Protocol (MCP) tools (F8.2). It's pure Python with no third-party dependencies. It runs two ways:

- **Remote (streamable HTTP)**: the API serves the tools at `https://<your-plane-url>/api/integrations/mcp/`. No checkout is needed.
- **Local (stdio)**: `python -m plane.integrations.mcp.server` from `apps/api`.

Both transports run the same JSON-RPC dispatcher and call the same `/api/v1/` REST endpoints, so permissions are the endpoints' permissions. Neither one modifies the upstream `plane-mcp-server`, and you can connect both.

## Available tools

Every work item tool takes **`work_item`**: an identifier such as `MCORE-61` (case-insensitive) or the work item's Plane URL. The older `project_id` + `work_item_id` (UUID) pair still works. `workspace_slug` is optional when the server has a default workspace (the `X-Workspace-Slug` header or `PLANE_WORKSPACE_SLUG`) or when `work_item` is a URL.

| Tool                     | Description                                                                                                                                                                                                   |
| ------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `start_work`             | Returns the branch name, moves the item to Started, assigns you if nobody is assigned, and (with a repository) creates the branch and optionally a draft PR. Idempotent.                                      |
| `get_work_context`       | One read with everything needed to start or resume: description (Markdown), acceptance criteria, state, people, labels, cycle, modules, relations, branch name, repositories, linked PRs, comments.           |
| `preview_links`          | Dry run of linking for a branch, PR title, PR body and commit messages: links, link types, closing or not, the automation that would fire, the agent the work is attributed to, and warnings. Writes nothing. |
| `list_development_items` | Linked GitHub pull requests (state, reviews, checks, diff stats, previews), branches, and commits for a work item.                                                                                            |
| `link_pr`                | Link a GitHub pull request (by `url`, or by `repository` + `number`) or a branch (`repository` + `branch`) to a work item.                                                                                    |
| `get_branch_name`        | The formatted git branch name and active template for a work item.                                                                                                                                            |

### Arguments

| Tool                     | Arguments (all optional unless noted)                                                                                                                                                            |
| ------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `start_work`             | `work_item`\*, `repository` (owner/repo), `base_branch`, `branch` (overrides the generated name), `create_branch`, `draft_pr`, `start` (true), `assign` (true)                                   |
| `get_work_context`       | `work_item`\*, `sections` (any of `description`, `acceptance_criteria`, `relations`, `development`, `comments`), `max_chars` (20000), `review_comments` (true)                                   |
| `preview_links`          | `branch`, `title`, `body`, `commits` (list of messages), `repository`, `number` (an existing PR), `base_branch`, `draft`, `author` (GitHub login opening the PR); at least one of the first four |
| `list_development_items` | `work_item`\*                                                                                                                                                                                    |
| `link_pr`                | `work_item`\*, `url`, or `repository` with `number` or `branch`, `link_type` (`closes`, `contributes`, `relates`)                                                                                |
| `get_branch_name`        | `work_item`\*                                                                                                                                                                                    |

\* or `project_id` + `work_item_id`.

### Errors

Tool errors come back as a result with `isError: true` and a message that says what to do next, for example:

- `No work item MCORE-999. Did you mean MCORE-99?`
- `No project with identifier MCOR in workspace 'acme'. Did you mean MCORE-61? Project keys: MCORE, WEB.`
- `'MCORE 61' isn't a work item identifier, URL or UUID. Did you mean MCORE-61? …`
- `You can view MCORE-61 but not change it: you need the Member role in the project.`

An unknown tool name or method is a JSON-RPC error (`-32602` / `-32601`).

## Remote: streamable HTTP

```
POST https://<your-plane-url>/api/integrations/mcp/
X-API-Key: plane_api_...                  (or Authorization: Bearer plane_api_...)
X-Workspace-Slug: <workspace-slug>        (or ?workspace=<slug>)
Content-Type: application/json
Accept: application/json, text/event-stream
```

- It speaks MCP protocol versions `2025-06-18`, `2025-03-26` and `2024-11-05`. `initialize` echoes a supported version and otherwise answers with the newest. A request with an unsupported `MCP-Protocol-Version` header gets 400.
- The server is stateless. Each POST carries one JSON-RPC message or a batch and gets an `application/json` reply. A POST that carries only notifications or responses gets `202 Accepted`. There is no server-sent stream (`GET` is 405) and no session (`DELETE` is 405).
- Missing or invalid key: 401 with `WWW-Authenticate: Bearer`. Missing workspace header: 400. Not a member of the workspace: 403. A browser `Origin` from another site: 403.
- Tool calls run in-process against the `/api/v1/` routes with your key, so they count towards the API key rate limit like direct REST calls.

Client configuration (Claude Code):

```
claude mcp add --transport http plane-dev https://<your-plane-url>/api/integrations/mcp/ \
  --header "X-API-Key: plane_api_..." --header "X-Workspace-Slug: <workspace-slug>"
```

Generic JSON configuration (Cursor, Claude Desktop with remote servers, and others):

```json
{
  "mcpServers": {
    "plane-development": {
      "type": "http",
      "url": "https://<your-plane-url>/api/integrations/mcp/",
      "headers": {
        "X-API-Key": "plane_api_your_token_here",
        "X-Workspace-Slug": "<workspace-slug>"
      }
    }
  }
}
```

## Local: stdio

### Environment variables

| Variable               | Example                    | Description                                                            |
| ---------------------- | -------------------------- | ---------------------------------------------------------------------- |
| `PLANE_API_HOST_URL`   | `https://<your-plane-url>` | Base URL of your self-hosted Plane instance.                           |
| `PLANE_API_KEY`        | `plane_api_...`            | Plane personal API token (created in Workspace Settings → API Tokens). |
| `PLANE_WORKSPACE_SLUG` | `acme`                     | Optional default workspace, so tools don't need `workspace_slug`.      |

```json
{
  "mcpServers": {
    "plane-development": {
      "command": "python3",
      "args": ["-m", "plane.integrations.mcp.server"],
      "cwd": "/path/to/plane/apps/api",
      "env": {
        "PLANE_API_HOST_URL": "https://<your-plane-url>",
        "PLANE_API_KEY": "plane_api_your_token_here",
        "PLANE_WORKSPACE_SLUG": "<workspace-slug>"
      }
    }
  }
}
```

## Optional FastMCP integration

If you run a custom Python FastMCP server (`mcp.server.fastmcp.FastMCP`), you can register all the tools directly:

```python
from mcp.server.fastmcp import FastMCP
from plane.integrations.mcp import PlaneDevelopmentClient, register_with_fastmcp

mcp = FastMCP("plane-development")
register_with_fastmcp(mcp, client=PlaneDevelopmentClient())
```

## Backing REST API endpoints

All requests authenticate with the standard `X-API-Key` header.

By identifier (A1). `<work_item>` is `KEY-123` or a work item UUID:

- `GET /api/v1/workspaces/<slug>/work-items/<work_item>/development/`
- `POST /api/v1/workspaces/<slug>/work-items/<work_item>/development/links/`
- `DELETE /api/v1/workspaces/<slug>/work-items/<work_item>/development/links/<link_id>/`
- `GET /api/v1/workspaces/<slug>/work-items/<work_item>/development/branch-name/`
- `POST /api/v1/workspaces/<slug>/work-items/<work_item>/development/start/` (B3)
- `GET /api/v1/workspaces/<slug>/work-items/<work_item>/context/?sections=…&max_chars=…&review_comments=…` (B1)
- `POST /api/v1/workspaces/<slug>/development/preview-links/` (B2)

An unknown identifier gets `404 {"error": "…", "suggestions": ["MCORE-99"]}`.

By UUID (F8.1, unchanged):

- `GET /api/v1/workspaces/<slug>/projects/<project_id>/work-items/<work_item_id>/development/`
- `POST /api/v1/workspaces/<slug>/projects/<project_id>/work-items/<work_item_id>/development/links/`
- `DELETE /api/v1/workspaces/<slug>/projects/<project_id>/work-items/<work_item_id>/development/links/<link_id>/`
- `GET /api/v1/workspaces/<slug>/projects/<project_id>/work-items/<work_item_id>/development/branch-name/`

Permissions are the same on both: you must be a member of the workspace and of the item's project (workspace admins count as project admins). Reading needs any project role, and changing links or starting work needs the Member role.

## Compatibility with the upstream `plane-mcp-server`

The upstream Plane MCP server (`plane-mcp-server` / `plane-sdk`) is written against Plane Cloud. One route it uses for a core feature was missing on CE and is now provided:

- `PATCH /api/v1/workspaces/<slug>/projects/<project_id>/intake-issues/<issue_id>/status/` handles triage decisions (`status`: -2 pending, -1 declined, 0 snoozed with `snoozed_till`, 1 accepted, 2 duplicate with `duplicate_to`). The MCP `intake update` action sends every status change here, so before this route existed CE answered 404 ("not found") to every accept. Only the triage fields are applied. `<issue_id>` may be the work item id (the `issue` field of an intake record) or the intake record's own id.

- **Work item relations** (`workitem_relation` tool), in `plane/integrations/compat/relations.py`, on CE's `IssueRelation` with CE's storage rules and permissions:
  - `…/projects/<project_id>/work-items/<id>/dependencies/` (GET grouped by direction, POST `{relation_type, work_item_ids}`) and `…/dependencies/<related_id>/` (DELETE). Types: `blocking`, `blocked_by`, `start_before`, `start_after`, `finish_before`, `finish_after`.
  - `…/work-items/<id>/work-item-relations/` (GET grouped by label, POST `{relation_definition_id, relation_definition_type, work_item_ids}`) and `…/work-item-relations/<related_id>/` (DELETE), for CE's other types.
  - `/workspaces/<slug>/work-item-relation-definitions/` lists CE's fixed types as definitions: `relates_to` (relates to), `duplicate` (duplicate of) and `implemented_by` (implemented by / implements). CE has no custom definitions, so creating, editing or deleting one answers 400 and names the built-in types to use.

- **Work logs** (`work_log` tool and `project worklog_summary`), in `plane/integrations/compat/worklogs.py`. CE has no worklog model, so they're stored in `integration_work_logs` (migration `0009_work_logs`). Durations are in minutes, as on Plane Cloud.
  - `…/work-items/<id>/worklogs/` handles GET (a plain list) and POST `{duration, description?}`. `…/worklogs/<log_id>/` handles PATCH and DELETE.
  - `…/projects/<project_id>/total-worklogs/` returns `[{issue_id, duration}]`, the total per work item.
  - Members and admins can log time, and guests can only read. Only the person who logged an entry, or a project admin, may change or delete it. One entry covers at most a week.
  - Logging works whatever the project's `is_time_tracking_enabled` flag says, because CE has no time-tracking UI to turn it on. Logged time is visible only through the API and MCP.

- **Project pages** (`page` tool), in `plane/integrations/compat/pages.py`, on CE's `Page` and `ProjectPage` with CE's page rules:
  - `…/projects/<project_id>/pages/`:
    - GET returns a paginated list of every page in the project that the caller can see: public pages plus their own private ones.
    - POST takes `{name, description_html, parent_id?, access?, color?, is_locked?}`. The HTML is sanitized like CE's own editor.
  - `…/pages/<page_id>/`:
    - GET.
    - PUT/PATCH updates the name, description, access, color or lock. Locked or archived pages are refused, and only the owner can change access. A name or description change is applied by the live server as an edit of the page's editor document, so open editors show it at once and browsers that opened the page earlier don't merge their old copy back in. If the live server can't apply it, the update answers 503 and nothing is saved. The API needs `LIVE_BASE_URL` (for example `http://plane-live:3000`) and `LIVE_SERVER_SECRET_KEY` for this.
    - DELETE needs the page to be archived first, by its owner or a project admin.
  - `…/pages/<page_id>/archive/`: POST archives the page and its sub-pages, and DELETE restores it (owner or project admin).
  - Workspace-level pages (the wiki) and collections are Plane Cloud features. Those routes answer 400 and say to pass `project_id`.
  - CE has no work item ↔ page links:
    - `list_workitem_pages` lists the project pages that mention the work item.
    - `attach_to_workitem` and `detach_from_workitem` answer 400 and explain why.

- **Estimates** (`project_estimate` tool), in `plane/integrations/compat/estimates.py`, on CE's `Estimate` and `EstimatePoint`. The SDK treats a project as having one estimate: on CE that's the linked one (`project.estimate`) or, before linking, the most recent.
  - `…/projects/<project_id>/estimates/`:
    - GET.
    - POST `{name, type?: points|categories, description?}`. A second estimate answers 400 with the existing one's id, and `time` is a Plane Cloud feature.
    - PATCH updates the name or description.
    - DELETE unlinks the project; work items lose their estimate point.
  - `…/estimates/<estimate_id>/estimate-points/`: GET (in key order) and POST, which takes a JSON array of `{value, key?, description?}`. Values are at most 20 characters, and must be numbers for a points estimate.
  - `…/estimate-points/<point_id>/`:
    - PATCH.
    - DELETE: work items using the point lose it, with an activity entry, and later keys shift down, as in CE's own view.
  - `link` and setting a work item's `estimate_point` already worked through CE's project and work item routes.
  - CE's cached workspace estimates list is refreshed after each change, so the web app sees it. Members and admins can write, and guests can only read.

- **Work item types and epics** (`workitem_type` tool, and the Epic recipe), in `plane/integrations/compat/work_item_types.py`, on CE's `IssueType` (workspace rows) and `ProjectIssueType` (links to projects). This fork keeps types per project: workspace features report `work_item_types: false`, so `resolve` lists the project's types, reads both feature sets and creates the type in the project.
  - `…/projects/<project_id>/work-item-types/`: GET returns a plain list (as the SDK expects; `cursor`/`per_page` are ignored) of the types linked to the project. POST `{name, description?, is_epic?, is_active?, level?, logo_props?, project_ids?, external_source?, external_id?}` creates the type in the workspace and links it to this project and any `project_ids`.
  - `…/work-item-types/<type_id>/`: GET, PATCH (only the fields sent; `project_ids` replaces the set of linked projects and must include this one) and DELETE, which unlinks the type from this project and deletes it once no project links it.
  - `…/projects/<project_id>/import-work-item-types/`: POST `{"work_item_types": [ids]}` links workspace types to the project.
  - `/workspaces/<slug>/work-item-types/` (GET plain list, POST) and `…/work-item-types/<type_id>/` (GET, PATCH, DELETE): the workspace catalogue. Workspace members write, guests read.
  - A type named "Epic" (any case) is created with `is_epic: true` unless the request sets `is_epic`. Types never become defaults (`is_default` stays false), so creating a work item without `type_id` leaves it untyped. Names are unique per project, case-insensitively: a duplicate answers 400 with `existing_id`.
  - A type is never deleted or unlinked while work items still use it: that answers 400 with the count. Change or clear those work items' `type_id` first.
  - Work item create/update (`type_id`) now refuses a type that isn't linked to the work item's project.
  - Project members write, guests read. Error bodies are `{"error": ...}` only, because the MCP reads a 400 with a `work_item_types` key as "the workspace owns types".

- **Feature flags**, in `plane/integrations/compat/features.py`:
  - `…/projects/<project_id>/features/`: GET maps CE's project toggles (`modules`→`module_view`, `cycles`→`cycle_view`, `views`→`issue_views_view`, `pages`→`page_view`, `intakes`→`intake_view`) and reports `work_item_types` and `epics` as always on, and `workflows`, `parallel_cycles` and `project_updates` (not in CE) as off. PATCH (project admins) changes CE's toggles. Turning types or epics off, or a missing feature on, answers 400.
  - `/workspaces/<slug>/features/`: GET reports every workspace feature off. PATCH (workspace admins) accepts `false` and answers 400 to turning anything on.

- **Milestones** (`milestone` tool), in `plane/integrations/compat/milestones.py`. CE has no milestones, so they're stored in `integration_milestones` and `integration_milestone_work_items` (migration `0010_milestones`).
  - `…/projects/<project_id>/milestones/`: GET (paginated, by target date) and POST `{title, target_date?, external_source?, external_id?}`.
  - `…/milestones/<milestone_id>/`: GET, PATCH (only the fields sent; `target_date: null` clears it) and DELETE (the work items stay and just leave the milestone).
  - `…/milestones/<milestone_id>/work-items/`: GET (paginated `{id, issue, milestone}`), POST `{"issues": [ids]}` and DELETE with the same body. A work item is in at most one milestone, so adding it to another moves it. Every id must be a work item of the project (triage items count), or the request answers 400 listing the unknown ids.
  - Project members write, guests read.

- **PQL work item filtering** (`workitem list` / `workitem count` with `pql`), parser and compiler in `plane/integrations/compat/pql.py`, workspace routes in `plane/integrations/compat/work_item_query.py`:
  - `GET …/projects/<project_id>/work-items/?pql=…` (CE's project list, with its paging, `order_by`, `fields` and `expand`).
  - `GET /api/v1/workspaces/<slug>/work-items/?pql=&order_by=&per_page=&cursor=&fields=&expand=` is new: `workitem list` without `project_id`. It covers every project the caller is an active member of, with CE's guest rules (a guest sees only their own items unless the project enables `guest_view_all_features`). Other projects' items never appear.
  - `GET /api/v1/workspaces/<slug>/work-items/count/?pql=&group_by=&sub_group_by=` is new: `workitem count`, same work item set. It answers `{grouped_by, sub_grouped_by, total_count, grouped_counts}`. With `group_by`, each `grouped_counts` entry is `{"count": N}`, plus `sub_grouped_counts: {key: {"count": N}}` with `sub_group_by`. Keys are UUID strings, `priority` or state group strings, or ISO dates, and `"None"` collects items with no value. A many-valued key (`labels__id`, `assignees__id`, `issue_module__module_id`) counts an item once under each of its values. Supported keys: `state_id`, `state__group`, `priority`, `project_id`, `type_id`, `labels__id`, `assignees__id`, `issue_module__module_id`, `cycle_id`, `created_by`, `target_date`, `start_date`, `milestone_id` (the fork's milestones). `release_work_items__release_id` answers 400 (no releases on CE).
  - Supported PQL: every field, operator and function in the MCP server's PQL reference that CE has data for:
    - Fields: `priority`, `stateGroup`, `isDraft`, `isArchived`, `title`, `text`, `id` (`=` "KEY-N" or UUID, `~` prefix), `dueDate`, `startDate`, `createdAt`, `updatedAt`, `assignee`, `state`, `label`, `cycle`, `module`, `project`, `createdBy`, `type`, `milestone`, `mention`, `subscriber`.
    - Operators: `= != > >= < <= ~ IN NOT IN`, `IS [NOT] NULL` and `IS [NOT] EMPTY` (the same thing), `[NOT] BETWEEN … AND …`. Logic is `AND OR NOT` (precedence NOT > AND > OR) with parentheses. Keywords and names are case-insensitive.
    - Date functions: `today now startOfDay endOfDay startOfWeek endOfWeek startOfMonth endOfMonth startOfYear endOfYear daysAgo(n) daysFromNow(n) weeksAgo(n) weeksFromNow(n) monthsAgo(n) monthsFromNow(n)`.
    - User functions: `currentUser()`, `membersOf("project:<uuid>")`, `workspaceMembers()`. Cycle functions: `activeCycle() completedCycles() upcomingCycles()`. State group functions: `openStates() closedStates() activeStates()`.
    - Predicates: `isOverdue hasNoAssignee hasNoLabel isTopLevel isSubWorkItem isEpic hasChildren hasStartAndDueDates isDraft isArchived isIntake`.
    - Relations, taking "KEY-N" or a UUID: `childOf parentOf linkedTo blockedBy blocks duplicateOf`.
  - Semantics:
    - `title =` is case-insensitive.
    - On many-valued fields, `!=` / `NOT IN` mean "has none of these", so unassigned items match `assignee != currentUser()`.
    - `isEpic()` matches a type with `is_epic` or a type named "Epic".
    - `isIntake()` means still in triage.
    - `linkedTo` is CE's `relates_to` and `duplicateOf` is `duplicate`, both in either direction. `blockedBy("X")` lists the items X blocks, and `blocks("X")` lists X's blockers.
    - The relation target must be a work item the caller can see.
  - Work item set: a query runs over the same items as the list without `pql`: no drafts, archived items, items in triage or items of archived projects. Mentioning `isDraft`, `isArchived` or `isIntake()` anywhere in the query lifts that one exclusion. For example, `isDraft()` lists drafts and `isIntake()` lists triage items.
  - Time: dates are evaluated in the caller's timezone (`user_timezone`, UTC by default), and weeks start on the caller's profile `start_of_the_week`. A day compared with `createdAt` / `updatedAt` means that whole day, so `createdAt = today()` is "created today".
  - Errors: any invalid query answers 400 `{"error": "Invalid PQL: <message>", "pql": "<message>", "code": "pql_syntax" | "pql_invalid" | "pql_unsupported", "position": N}`. The message names the 1-based character position and what was expected. The MCP server returns `pql` to the agent together with the PQL reference. Not available on CE (400, `pql_unsupported`): `teamspaceProject`, `membersOf("teamspace:…")`, `cf["…"]` custom properties. History functions (`wasEver`, `changedFrom`, …) are rejected too.
  - Structured `filters=` is still refused with 400 on all three routes; use `pql`. `workitem list_archived` uses `…/archived-work-items/`, which CE doesn't have, so it still answers 404.

- **Images in work item descriptions** (`workitem read_description_image`) and **attachment uploads** need no API change, but they do depend on how the MCP server reaches the API. Plane builds storage links from the host of the request, so if the MCP server calls the API directly (for example `PLANE_INTERNAL_BASE_URL=http://api:8000`), it gets `http://api:8000/uploads/…` links, which only the proxy serves, and the image read fails with 404. Point `PLANE_INTERNAL_BASE_URL` at the proxy service instead (`http://proxy` in the standard docker compose setup). The proxy serves both `/api/*` and the uploads bucket. Attachment `download_url` links are meant for the caller, so they still name that internal host.

Tools for Plane Cloud/commercial features (customers, initiatives, releases, workflows, work item properties and others) have no CE backend and still return 404.
