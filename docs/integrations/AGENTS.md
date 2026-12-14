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
