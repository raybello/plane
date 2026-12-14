# Plane and GitHub for AI coding agents: user guide

This guide covers the features from `AGENT_PLAN.md` that help AI coding agents (Claude Code, Codex, Cursor, GitHub Actions, Orca workers) work with Plane work items. Each track adds its own section.

## Agent conventions (E)

Plane renders a Markdown block called **Plane conventions for coding agents** from the workspace's live settings. It tells an agent how to name branches and how to word PR titles, descriptions and commit messages so that they link to the right work items. The GitHub App can keep this block in each repository's `AGENTS.md`.

### What the block contains

- **Projects and repositories**: each project key that is mapped to a repository (Issue sync / repository mappings), with its repositories. Names of secret projects are left out, because a repository may be public.
- **Branch names**: the workspace's `branch_name_format`, the placeholders, and a worked example such as `octocat/sbx-123-fix-login-redirect`.
- **Linking rules** for the workspace's reference style:
  - `linear` (magic words): an ID in the branch name or PR title closes the item. In descriptions and commit messages an ID needs a magic word: `Fixes`/`Closes`/`Resolves`/`Completes`/`Implements` (closes), `Refs`/`Part of`/`Contributes to`/`Towards` (contributes), `Relates to` (related).
  - `plane` (bracketed IDs): `[KEY-1]` closes, a bare `KEY-1` is only a reference, and commit messages still need a magic word.
  - In both modes `Skip KEY-1` / `Ignore KEY-1` keeps an item unlinked, and IDs in code and quoted lines are ignored.
- **Trailers**: `Plane: closes KEY-1` and `Plane-Refs: KEY-1, KEY-2` at the end of a PR description or commit message.
- **New work items**: `KEY-NEW` creates a work item when that setting is on. The block says so when it is off.
- **MCP server**: the endpoint `<your-plane-url>/api/integrations/mcp/` and the tools `start_work`, `get_work_context`, `get_branch_name`, `preview_links`, `link_pr` and `list_development_items`.

The URLs come from the instance's `WEB_URL` (or `APP_BASE_URL`). When neither is set, the block uses the placeholder `https://<your-plane-url>`. The block has no timestamps, so it changes only when the settings change.

### Getting the block

- **In Plane**: Workspace settings → Integrations → GitHub → **Agent conventions**. Preview it for the whole workspace or for one repository (which adds a "This repository belongs to" line), then click **Copy Markdown**.
- **REST (API token)**:
  ```
  GET /api/v1/workspaces/<slug>/agent-conventions/                         # JSON: markdown, hash, projects, mcp_url, …
  GET /api/v1/workspaces/<slug>/agent-conventions/?raw=1                   # text/markdown, ready to paste
  GET /api/v1/workspaces/<slug>/agent-conventions/?repository=owner/name   # adds the repository's projects
  ```
  Send the token in `X-API-Key`. Any workspace member can read it.
- **Web app (session)**: `GET /api/integrations/workspaces/<slug>/github/agent-conventions/` returns the same payload plus the repositories and their sync status.

### Keeping AGENTS.md in sync

On the same tab, a workspace admin turns on **Sync** for each repository that should carry the block. For each enabled repository the GitHub App:

1. reads `AGENTS.md` and `CLAUDE.md` on the default branch;
2. writes the block between `<!-- plane:conventions:start -->` and `<!-- plane:conventions:end -->`. Existing text outside the markers is kept. Without markers, the block is appended. `AGENTS.md` is created if it's missing, while `CLAUDE.md` is only updated when it already exists;
3. pushes a single commit to the branch `plane/agent-conventions`, on top of the current default branch;
4. opens one pull request, **Update Plane conventions for coding agents**, or updates the open one. It never opens a duplicate. If the default branch already has the current block, nothing is pushed and a leftover bot PR is closed.

The sync runs again, debounced (about 10 seconds after the last change), when:

- a repository is enabled;
- `branch_name_format`, `magic_word_mode` or `create_from_new_enabled` change;
- a repository ↔ project mapping is added or removed;
- a project is saved (its key or name may have changed).

**Sync now** forces a run. Each repository row shows the result (PR opened or updated, up to date, or the error).

Notes:

- `plane/agent-conventions` is managed by Plane, and every update replaces it with one fresh commit. Don't push your own changes to it. Change the settings in Plane, or edit `AGENTS.md` outside the markers.
- Turning **Sync** off stops future updates. An open PR stays open; close it on GitHub if you don't want it.
- The opt-in is stored in the workspace GitHub setting `agents_md_sync_repositories` (a list of repository ids). The last result per repository is stored in `agents_md_sync_status`. Both are `IntegrationSetting` rows, so no migration is needed.

### Permission: Contents read and write

The sync writes to repositories, so the GitHub App needs **Repository permissions → Contents: Read and write**. Pull requests: write is already part of the default permissions.

- **New Apps** created from God Mode get it when **Create branches, draft pull requests and AGENTS.md updates** is ticked. It is ticked by default.
- **Existing Apps** created without it: open the App on GitHub (Settings → Developer settings → GitHub Apps → _your app_ → Permissions & events), set **Contents** to **Read and write**, and save. GitHub then asks every installation owner to **accept the new permission** (Organization settings → GitHub Apps → _your app_ → Review request). Until they accept, the sync fails with a 403, and the repository row says that the permission is missing.

## Agent members and tokens (D)

### Agent members

A workspace admin registers each agent once. An agent has:

- a **name** ("Claude") and a **slug** (`claude`, generated from the name unless you choose one; `me`, `queue` and `tokens` are reserved),
- the **GitHub logins** it uses (`claude[bot]`, `my-org-agent`). Matching ignores case, a leading `@` and the `[bot]` suffix. A login can belong to only one active agent per workspace.
- an **owner**, the person responsible for it (defaults to whoever registers it),
- a **bot user**: a workspace member named after the agent. Plane creates it the same way as the GitHub bot. It can't sign in, has the plain member role (never admin) and joins the projects you choose, so work items in those projects can be assigned to it.

Whatever the agent does with its token (comments, links, state changes) is recorded as the agent, so activity reads "Claude commented" rather than showing the person who started it.

Deactivating an agent turns off its bot user and revokes all its tokens. Work items stay assigned and history keeps its name. Reactivating restores the bot user but not the tokens: create new ones.

Admin endpoints (session auth, workspace admins only):

| Method and path (under `/api/integrations/workspaces/<slug>/`) | Body / result |
| --- | --- |
| `GET agents/` | All agents, with `project_ids` and `active_token_count`. |
| `POST agents/` | `{name, slug?, github_logins?, owner_id?, project_ids?}` |
| `GET/PATCH agents/<id>/` | PATCH any of `name`, `github_logins`, `owner_id`, `project_ids` (the full list; the bot leaves other projects), `is_active`. The slug never changes. |
| `DELETE agents/<id>/` | Deactivates (nothing is deleted). |

Any workspace member can list active agents with an API key: `GET /api/v1/workspaces/<slug>/agents/`.

### Scoped agent tokens

Agent tokens are Plane API keys (`X-API-Key`) that belong to the agent's bot user and are limited to:

- **projects**: at least one; the bot joins them when the token is created,
- **endpoint groups** (all three by default):

  | Scope | Allows |
  | --- | --- |
  | `development` | Every integration endpoint under `/api/v1/` (development links, branch names, agent list and queue, and the agent endpoints of the other tracks) |
  | `work_items_read` | `GET` work items (by id or `PROJ-12`), their activity, links and relations |
  | `comments` | `GET`, `POST`, `PATCH` work item comments (no delete) |

  `GET /api/v1/users/me/` is always allowed. Everything else (project lists, search, states, members, editing or deleting work items, other workspaces) answers `403` with a message saying what's missing.
- **expiry**: `expires_in_days`, 30 by default, at most 365.

| Method and path (under `/api/integrations/workspaces/<slug>/agents/<id>/`) | Body / result |
| --- | --- |
| `GET tokens/` | Tokens with `label`, `token_hint` (last 4 characters), `project_ids`, `scopes`, `expired_at`, `last_used` and `status` (`active`, `expired` or `revoked`). |
| `POST tokens/` | `{project_ids, scopes?, expires_in_days?, label?}`. The response includes `token` **once**; store it in the agent's secret store. |
| `DELETE tokens/<token_id>/` | Revokes the token. |

An agent token never acts as a workspace admin. If someone promotes the bot user to admin, its tokens stop working until it is a member again.

Ordinary API keys (anything not created here) are not affected in any way.

How it is enforced: `plane.integrations.agents.tokens.AgentTokenScopeMiddleware` is the one line this adds to `settings.MIDDLEWARE`. For requests with an `X-API-Key` that has a scope row (`integration_agent_token_scopes`), it checks the route's endpoint group, the workspace slug and any project in the URL (`project_id`, or the `PROJ` of `PROJ-12`) before the view runs. Integration views that find the project some other way call `project_scope_denial(request, project_id)`; the development endpoints in `api/public.py` do this.

### Agent queue

A work item is **queued for an agent** when:

- it is assigned to the agent's bot user, or
- it has the label `agent:ready` (workspace setting `agent_ready_label`; turn it off with `agent_ready_label_enabled: false` in `PATCH /api/integrations/workspaces/<slug>/github/settings/`). With no agent assigned, the item is queued for any agent.

Each new assignment emits `work_item.assigned_to_agent` once. Saving the item again doesn't repeat it. Unassigning (or removing the label) ends the assignment, and assigning again later emits a new event. Moving a label entry to an agent by assigning one emits the event for that agent. Detection runs a few seconds after the change, on the worker, and only in workspaces that have at least one active agent.

Read the queue (open items, newest first, each with its state and linked pull requests: state, draft, checks, reviews):

- `GET /api/v1/workspaces/<slug>/agents/<agent>/queue/`, where `<agent>` is a slug, an id or `me` (the agent whose token is calling). Add `include_unassigned=true` for label entries without an agent and `include_closed=true` for completed or cancelled items.
- `GET /api/integrations/workspaces/<slug>/agents/queue/?project_id=&agent_id=&include_closed=` (session auth, for the upcoming "Agents" tab). It returns the active agents and every entry.

Both only show projects the caller belongs to (all projects for workspace admins), and an agent token's projects.

### Events

`plane.integrations.agents.events` is an in-process bus. `subscribe(event, handler)` registers a handler (`"*"` for all events), and `emit(event, *, workspace_id, issue=None, link=None, agent=None, data=None)` queues an `AgentEvent`. Handlers run after the database transaction commits, and errors are logged, never raised. Until delivery targets arrive (plan C1), events are only logged (`plane.integrations.agents` logger).

### Not yet

- Picking an agent in the web assignee dropdown: Plane's web app hides bot users from member pickers. Until the "Agents" UI ships, assign through the API or MCP, or use the `agent:ready` label.
- Attributing PRs and commits from an agent's GitHub login to the agent (plan D2) uses `get_agent_for_login()` and comes in a later wave.
