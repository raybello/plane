# GitHub Integration for self-hosted Plane CE: feature list and phased plan

Status: draft, 2026-12-09
Fork: `raybello/plane`, based on `makeplane/plane@preview` (3ad2c27)
Target: feature parity with the GitHub integrations of Linear, Plane Pro/Business (Commercial) and Huly, built into this Community Edition fork.

---

## 1. Research summary

Sources: [Linear GitHub docs](https://linear.app/docs/github), [Plane GitHub docs](https://docs.plane.so/integrations/github), [Plane self-hosted GitHub App setup](https://developers.plane.so/self-hosting/govern/integrations/github), [Huly GitHub docs](https://docs.huly.io/integrations/github/).

| Area             | Linear                                                                                                                                                                         | Plane Pro/Business                                                                                                                                      | Huly                                                                         |
| ---------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------- |
| Install          | GitHub App, org or repo scope; optional separate "code access" app                                                                                                             | GitHub App (self-hosted: you create the app, env vars)                                                                                                  | GitHub App + personal authorization                                          |
| Personal account | Required for attribution, assignee sync, replying in synced threads                                                                                                            | Optional; comments posted as the user, else as the bot                                                                                                  | Required (per-user authorization)                                            |
| Linking          | Branch name, PR title, description magic words, URLs, commits, `TEAM-NEW`, skip/ignore, AI auto-link on merge                                                                  | `[ID]` = link + automation; `ID` = reference only; branch/commit appear in Development section                                                          | PRs listed in project tab                                                    |
| PR automation    | Per team: drafted, opened, review requested, ready for merge, merged; target-branch rules (regex); multi-PR waits for last; cancel issue closes PRs; `externally-merged` label | Per project: draft, opened, review requested, approved/ready, merged, closed-unmerged; "prevent moving backwards"                                       | none                                                                         |
| Issue sync       | One-way or two-way per repo; title, description, status, assignee, labels, sub-issues, comments, priority                                                                      | One-way or two-way per project; label triggered (`plane` / `github`); title, description, assignees, labels, state, comments, mentions, issue-ref links | Two-way by default; "create without GitHub"; repo picker on create; comments |
| PR display       | Reviewer avatars with review state; preview deploy links (Vercel/Netlify/Cloudflare/Amplify/custom)                                                                            | Development section: branches, PRs, commits                                                                                                             | Pull Requests tab per project                                                |
| Linkback         | Comment on GitHub with issue title/description (toggle; private teams hide title)                                                                                              | Comment on PR listing linked work items                                                                                                                 | Link in Activity                                                             |
| Other            | Commit linking via push webhook, Reviews inbox, GitHub Autolinks, GHE Cloud/GHES, multi-org, Automations PR triggers, AI issue-from-PR                                         | GHE Cloud/GHES, user map, mention sync                                                                                                                  | none                                                                         |

---

## 2. Feature list (parity target)

Every feature has an ID. Each PR in section 4 lists the IDs it delivers, and a feature is done only when its acceptance check passes against a real GitHub repo. Origin: L = Linear, P = Plane Commercial, H = Huly.

### F1. Install, auth and administration

| ID   | Feature                                                                                                                                                                                                                          | Origin                  |
| ---- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------- |
| F1.1 | Instance admin (God Mode) creates the GitHub App with the **manifest flow** (one click; App ID, private key, webhook secret and client secret stored encrypted in `InstanceConfiguration`). A manual entry form is the fallback. | P (better: no env vars) |
| F1.2 | Workspace admin installs the app on a GitHub org or personal account, for all or selected repos; the org name and avatar are shown; disconnect uninstalls the app                                                                | L P H                   |
| F1.3 | Multiple GitHub orgs per workspace; one org can be linked to only one workspace (enforced with a clear error)                                                                                                                    | L P                     |
| F1.4 | Each user connects a personal GitHub account (user OAuth, non-expiring tokens or refresh handled); a user map links GitHub logins to Plane users; disconnect                                                                     | L P H                   |
| F1.5 | Installation lifecycle webhooks: repos added or removed, suspend, unsuspend, uninstall, permission changes accepted                                                                                                              | L P                     |
| F1.6 | GitHub Enterprise Cloud (`*.ghe.com`) and GitHub Enterprise Server (custom base URL), using the same feature set on all hosts (we do not copy Linear's reduced GHES feature set)                                                 | L P                     |
| F1.7 | Optional code-access permission (contents:read) toggle, needed for diffs (F8.4)                                                                                                                                                  | L                       |
| F1.8 | Integration health page: webhook delivery log, last event, failures, rate-limit budget, re-deliver/replay, "resync repo", "reset integration"                                                                                    | L (reset), new          |

### F2. Linking (work item ↔ branch / PR / commit)

| ID    | Feature                                                                                                                                                                                                                                                           | Origin                            |
| ----- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------- |
| F2.1  | Detect work item IDs (`PROJ-123`, case-insensitive) in the **branch name**                                                                                                                                                                                        | L P                               |
| F2.2  | Detect IDs in the **PR title**                                                                                                                                                                                                                                    | L P                               |
| F2.3  | **Magic words** in the PR description and title. Closing: close(s/d/ing), fix(es/ed/ing), resolve(s/d/ing), complete(s/d/ing), implement(s/ed/ing). Non-closing: ref, refs, references, part of, contributes to, toward(s). Relation only: relates to, related to | L                                 |
| F2.4  | Plane-compatible syntax: `[PROJ-123]` = closing link plus automation; bare `PROJ-123` = reference only (setting picks Linear or Plane semantics per workspace)                                                                                                    | P                                 |
| F2.5  | Several IDs after one magic word (`Fixes A-1, B-2 and A-3`); work item URLs accepted as well as IDs                                                                                                                                                               | L                                 |
| F2.6  | `skip PROJ-123` / `ignore PROJ-123` removes the link and blocks it from coming back on later pushes                                                                                                                                                               | L                                 |
| F2.7  | `PROJ-NEW` in a PR description creates a work item (Started state, assigned to the PR author) and links it; combined with a magic word it becomes a closing link                                                                                                  | L                                 |
| F2.8  | AI issue-from-PR: the `PROJ-NEW` item gets an LLM-written title and description, labels, module and cycle, using the existing LLM provider config (`apps/api/plane/app/views/external/base.py`)                                                                   | L (Business)                      |
| F2.9  | Auto-link on merge: suggests matching work items for unlinked PRs (high confidence links automatically as "contributes"); optionally creates a closing item                                                                                                       | L                                 |
| F2.10 | **Commit linking**: magic words in commit messages (push events); In Progress on push, Done when the commit reaches the default branch                                                                                                                            | L P                               |
| F2.11 | Multiple PRs per work item and multiple work items per PR                                                                                                                                                                                                         | L P                               |
| F2.12 | If the work item has no assignee when a link is made, the PR author is assigned                                                                                                                                                                                   | L                                 |
| F2.13 | Manual link and unlink of a PR or branch from the work item UI, plus a command-palette action                                                                                                                                                                     | L                                 |
| F2.14 | **Copy git branch name** (`Cmd/Ctrl+Shift+.`) with a configurable format template (`{user}/{identifier}-{title-slug}` and so on) per workspace, overridable per user                                                                                              | L                                 |
| F2.15 | Copying the branch name optionally moves the work item to Started and assigns it to you                                                                                                                                                                           | L                                 |
| F2.16 | **Create branch / draft PR** from the work item (choose repo and base branch)                                                                                                                                                                                     | new (Huly-style "create in repo") |
| F2.17 | Linkback comment on GitHub (PR, commit or issue) with the work item title, description and link, updated in place (no duplicates); per-workspace toggle; title hidden for private projects                                                                        | L P                               |
| F2.18 | GitHub **Autolinks** configured automatically on connected repos (`PROJ-<num>` → Plane URL), kept in sync when project identifiers change                                                                                                                         | L (manual there; automated here)  |

### F3. PR workflow automation

| ID   | Feature                                                                                                                                                                                                                                                   | Origin      |
| ---- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------- |
| F3.1 | Per-project rules mapping PR events to states: draft opened, opened, ready for review (draft → open), review requested, changes requested, approved, ready to merge (mergeable + checks green + required reviews), merged, closed without merge, reopened | L P (union) |
| F3.2 | Target-branch rules: exact or regex match on the base branch (`staging` → In QA, `main` → Deployed), with a per-branch "no action" override                                                                                                               | L           |
| F3.3 | "Prevent moving backwards" option, ordered by state group, then sequence                                                                                                                                                                                  | P           |
| F3.4 | Multi-PR aggregation: move the item only when **all** its closing-linked PRs reach the state                                                                                                                                                              | L           |
| F3.5 | Reference-only and relation links never trigger automation                                                                                                                                                                                                | L P         |
| F3.6 | Cancelling or duplicate-marking a work item closes its open PRs that have a closing or contributes link and no other open linked item                                                                                                                     | L           |
| F3.7 | Merge-queue support: GitHub `merge_group` events, plus a configurable `externally-merged` label that counts as merged                                                                                                                                     | L           |
| F3.8 | Activity entries on the work item for every automation ("moved to In Review by PR #42 review requested"), attributed to the GitHub bot user                                                                                                               | L P         |
| F3.9 | Defaults on first setup: opened → first Started state; merged → first Completed state                                                                                                                                                                     | L           |

### F4. Development panel (PR, branch and commit display)

| ID   | Feature                                                                                                                                                                                                                                                            | Origin               |
| ---- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | -------------------- |
| F4.1 | "Development" section in the work item sidebar listing branches, PRs and commits with their link type (closes, contributes, relates)                                                                                                                               | P                    |
| F4.2 | PR card: number, title, repo, state (draft, open, merged, closed), author, base ← head, +/- lines, updated time                                                                                                                                                    | L P                  |
| F4.3 | Reviewers with their review state (approved, changes requested, commented, pending), including team review requests                                                                                                                                                | L                    |
| F4.4 | Combined CI status (check runs plus commit statuses), expandable list of checks with links                                                                                                                                                                         | L (stability signal) |
| F4.5 | **Preview deployments**: Vercel, Netlify, Cloudflare Pages and AWS Amplify detected from deployment and status events and bot comments; custom Markdown links whose label ends in "Preview"; several previews in a dropdown; expire after 30 days of PR inactivity | L                    |
| F4.6 | Work item list and board property: PR status badge (display property, filterable: "has open PR", "PR merged")                                                                                                                                                      | L                    |
| F4.7 | Real-time updates of the panel (Plane's live websocket server or SWR revalidation on event)                                                                                                                                                                        | L                    |

### F5. GitHub Issues sync

| ID    | Feature                                                                                                                                                                                                                                                                                                                                          | Origin              |
| ----- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ------------------- |
| F5.1  | Repo ↔ project mappings; several repos per project and one repo per project; direction per mapping: GitHub→Plane, Plane→GitHub, or two-way                                                                                                                                                                                                       | L P H               |
| F5.2  | Trigger mode per mapping: all new issues, or label-gated (`plane` label on GitHub, `github` label in Plane), with the labels created automatically                                                                                                                                                                                               | P (label) L H (all) |
| F5.3  | State mapping: open → state X, closed(completed) → Y, closed(not_planned) → Z, duplicate → W; reverse direction uses state groups                                                                                                                                                                                                                | P (+ state_reason)  |
| F5.4  | Field sync: title, description (GitHub Markdown ↔ Plane HTML, with images and attachments re-hosted), labels (create missing), assignees (via user map), priority (label convention or GitHub issue field), sub-issues (GitHub sub-issues API ↔ parent), milestone ↔ module or cycle (configurable), issue type ↔ work item type where available | L P (union)         |
| F5.5  | Comments both ways with author attribution (posted as the user if their personal account is connected, else as the bot with "by @user"); edits and deletes sync; comments outside the synced thread can stay private                                                                                                                             | L P H               |
| F5.6  | Mentions sync: mapped users become mentions, unmapped users become profile links                                                                                                                                                                                                                                                                 | P                   |
| F5.7  | Issue references (`#12`, `org/repo#12`) shown as links in Plane                                                                                                                                                                                                                                                                                  | P                   |
| F5.8  | On create in Plane: repo picker when the project maps to several repos, and a "Create without GitHub" option                                                                                                                                                                                                                                     | H                   |
| F5.9  | Loop prevention (echo suppression by delivery ID plus our own write markers) and conflict policy (field-level last-writer-wins on timestamps, logged)                                                                                                                                                                                            | required for 2-way  |
| F5.10 | Sync banner on synced items: linked issue, direction, last sync, error with retry                                                                                                                                                                                                                                                                | L                   |
| F5.11 | Unlink a single item (stop syncing) without deleting either side                                                                                                                                                                                                                                                                                 | L                   |
| F5.12 | Issue transferred between mapped repos keeps the link and moves the work item between projects                                                                                                                                                                                                                                                   | L                   |
| F5.13 | Historical import: backfill existing GitHub issues (filters: state, labels, since), resumable and rate-limit-aware, with a progress UI                                                                                                                                                                                                           | L (importer) P      |
| F5.14 | Moving a work item to another project keeps the sync if the target project maps a repo. **Not applicable on CE:** Plane Community Edition has no "move to project" action; GitHub-side transfers (F5.12) are handled.                                                                                                                            | L                   |

### F6. Notifications, inbox and views

| ID   | Feature                                                                                                                                               | Origin |
| ---- | ----------------------------------------------------------------------------------------------------------------------------------------------------- | ------ |
| F6.1 | Plane inbox notifications: review requested from you, your PR approved or changes requested, checks failing on your PR, PR linked to your item merged | L      |
| F6.2 | "Reviews" view: per user, PRs waiting for your review, your open PRs, recently merged (Linear Reviews)                                                | L      |
| F6.3 | Project "Pull requests" tab listing all PRs in mapped repos, with filters                                                                             | H      |
| F6.4 | Workspace-level outgoing Plane webhooks carry the new events (`work_item.pr_linked` and so on) for downstream tools                                   | new    |

### F7. Automations

| ID   | Feature                                                                                                                                                                                                          | Origin                      |
| ---- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------- |
| F7.1 | Rule engine: trigger = PR event, PR label added or removed, check status, review state; conditions on repo, base branch, labels, author; actions = set state, add label, assign, comment, add to cycle or module | L (Automations PR triggers) |
| F7.2 | Rules are scoped to a project, with admin-only management and an execution log                                                                                                                                   | L                           |

### F8. Developer experience extras

| ID   | Feature                                                                                                      | Origin            |
| ---- | ------------------------------------------------------------------------------------------------------------ | ----------------- |
| F8.1 | REST API endpoints (`apps/api/plane/api`) for links and PR data, so the MCP server and scripts can read them | new               |
| F8.2 | `plane-mcp` tools: link PR, list development items, get branch name                                          | new               |
| F8.3 | Command palette actions: copy branch name, open PR, link PR                                                  | L                 |
| F8.4 | Read-only diff viewer for linked PRs (needs F1.7)                                                            | L (Reviews diffs) |

### Out of scope (and why)

- **Linear Copilot/coding-agent sessions.** These are agent orchestration, not GitHub integration. If you want them, they belong in a separate plan.
- **Jira.** Next plan, built on the same framework (Phase 1 is provider-agnostic).

---

## 3. Architecture decisions

1. **Build it inside the Django API, not as a separate service.** Plane Commercial uses a Node "silo" service. Inside the API we can use the ORM, permissions, `issue_activity`, notifications, Celery and the existing proxy route directly, and we don't need a new container or a second auth system. The webhook ingress is `POST /api/integrations/github/webhook/`, reachable through the existing proxy and Cloudflare Tunnel at `<your-plane-url>`.
2. **Keep the fork easy to rebase.** All backend code goes in a new Django app, `apps/api/plane/integrations/`, with its own models and migrations. Frontend code goes in `apps/web/components/integrations/`, `apps/web/services/integrations/` (replacing the dead code there) and `apps/web/store/integrations/`. Changes to upstream files stay small and are listed per PR: route registration, settings nav, the work item sidebar slot, the admin nav and `INSTALLED_APPS`.
3. **New tables, not the legacy ones.** `github_repositories`, `github_issue_syncs` and the other legacy tables are unused, too narrow, and owned by upstream migrations. Our app uses its own tables (prefix `integration_`) and never touches theirs.
4. **Reliable event handling.** The webhook view checks the HMAC (`X-Hub-Signature-256`), stores the raw delivery (`integration_webhook_deliveries`, unique on `X-GitHub-Delivery`) and returns 202 within milliseconds. A Celery task on the existing worker's default queue processes it idempotently (no compose changes; a dedicated queue can be split out later if volume calls for it), retrying with backoff. Replay works from the stored row.
5. **GitHub client.** App JWT signing, installation tokens cached in Redis until 60 s before expiry, user-token refresh, ETag/conditional requests, primary and secondary rate-limit backoff, and a pluggable base URL for GHES and GHE.com.
6. **Secrets.** The App private key, client secret, webhook secret and user tokens are encrypted with the existing instance encryption helper used by `InstanceConfiguration` (`is_encrypted=True`). Nothing is stored in plaintext or in env vars.
7. **Bot identity.** Each workspace gets one "GitHub" bot user (Plane already supports `is_bot` users), and every automated change is attributed to it.
8. **Feature flag.** The instance config `ENABLE_GITHUB_INTEGRATION` hides all UI and rejects webhooks while off.

### Core data model (Phase 1)

```
IntegrationProvider            (github, github_enterprise; host, api_base_url)
IntegrationInstallation        (workspace, provider, external_installation_id, account_login, account_type, suspended_at, config)
IntegrationRepository          (installation, external_repo_id, full_name, default_branch, private, archived)
IntegrationUserAccount         (user, provider, external_user_id, login, encrypted tokens, expires_at)
IntegrationRepoProjectMapping  (repository, project, issue_sync_direction, trigger_mode, state_map, field_map)
PRAutomationRule               (project, repository|null, base_branch_pattern, event, target_state|null(no-action), order)
ExternalEntity                 (provider, kind=pr|branch|commit|issue|deployment, external_id, repo, data JSON, state, updated_at)
WorkItemExternalLink           (issue, entity, link_type=closes|contributes|relates|synced, source=branch|title|body|commit|manual|auto, skipped)
SyncRecord                     (issue|comment, entity, last_synced_hash, last_synced_at, origin) — echo suppression
WebhookDelivery                (delivery_id unique, event, action, payload, status, attempts, error, processed_at)
IntegrationSetting             (workspace, key, value) — branch format, magic-word mode, linkback toggle…
```

---

## 4. Phased plan (one PR per phase)

### How the work runs

- **Sequential foundation:** PR-0 → PR-1 → PR-2 → PR-3. Each needs the previous one merged.
- **Parallel tracks:** after PR-3 merges, tracks A–H can run at the same time in separate worktrees and branches. Each track touches its own files, and the dependency edges are listed below.
- **Branching:** `main` in the fork is our trunk; `upstream/preview` is merged into `main` regularly (see PR-0). Branch names follow the repo's `branch-name` skill: `feat/GH-<phase>-<slug>`. PR titles start with the phase ID, e.g. `[GH-A1] feat: PR state automation`.
- **Definition of done for every PR:** unit tests, recorded-webhook fixture tests, migrations checked (`migration-check.yml`), lint, the acceptance checks listed for that PR run against the sandbox repo, and docs updated in `docs/integrations/`.

```
PR-0 fork+CI ─► PR-1 framework ─► PR-2 app+install+accounts ─► PR-3 linking core + Development panel
                                         │                              │
                                         ├─► D1 issue sync (core) ──► D2 comments/mentions ─► D3 backfill
                                         │                              ├─► A1 PR automation ─► A2 branch rules/merge queue/cancel
                                         │                              ├─► B1 commit linking
                                         │                              ├─► C1 rich PR card (reviews, checks) ─► C2 previews
                                         │                              ├─► E1 branch name / create branch / autolinks
                                         │                              ├─► F1 notifications + Reviews view + PR tab
                                         │                              ├─► G1 automations engine
                                         │                              └─► H1 AI PROJ-NEW + auto-link on merge
                                         └─► I1 Enterprise (GHES/GHE.com) — after PR-2 only
                                             J1 health/replay/reset UI — after PR-1 only
                                             K1 API + MCP + diff viewer — after C1
```

### PR-0: Fork and repo setup (sequential, no product code)

- Fork `makeplane/plane` to `raybello/plane`: rename the current `origin` remote to `upstream`, then run `gh repo fork makeplane/plane --remote --remote-name origin` so `origin` points at the fork.
- Create `main` from `preview` as the fork's default branch. Protect it: PRs required, CI required.
- Keep the local deployment files (`docker-compose.override.yml`, `.local-caddy/`, `.local-plane-mcp/`) **out of the repo**: they name the public domains, the LAN address and the Cloudflare tunnel. They stay at the repo root on disk (Docker Compose loads the override from there) and are listed in `.git/info/exclude`, so git never picks them up. A copy is kept in `~/.plane-local-backup/`. `.env` and `~/.cloudflared` are untracked as well.
- Add `.github/workflows/upstream-sync.yml`: a weekly job (also runnable by hand) that opens or refreshes one PR merging `upstream/preview` into `main`.
- Add `"main"` to the `pull_request.branches` of the lint/build (api, web), migration and copyright checks, so they run on fork PRs. Upstream workflows that need makeplane secrets (`build-branch.yml`, `feature-deployment.yml`) run only when started by hand, so they're left unchanged.
- Deployment is unchanged: the stack keeps building from this checkout (`docker compose build && up -d`). Building images on GHCR is deferred until a phase needs it.
- Create the private sandbox repo `raybello/plane-integration-sandbox` with a `main` branch, used by every acceptance test.
- Commit this plan.
- **Acceptance:** fork exists with `main` as its default branch, CI runs on PRs to `main`, the sync workflow runs, no host names, IPs or tunnel IDs are in the repo, and the public Plane URL, the LAN address and the MCP URL behave exactly as before.

### Deployment safety (applies to every phase)

- Before and after each deploy, run the smoke checks: site and `/api/instances/` return 200, the MCP endpoint answers (401 without a key, tools listed with one), the LAN address returns 200, and the existing workspaces, projects and work items are readable through the API.
- Back up the database before any phase that adds migrations: `docker exec plane-db pg_dump -U <user> -Fc <db> > backups/<date>-pre-<phase>.dump`. Integration migrations only **add** tables and never alter upstream tables.
- Rebuild and restart only the services a phase touches (normally `api`, `worker`, `beat-worker`, `web`, `admin`), with `docker compose up -d --no-deps --build <svc>`. `plane-db`, `plane-redis`, `plane-mq`, `plane-minio`, `cloudflared` and `plane-mcp` are never recreated by integration work.
- Everything new stays behind `ENABLE_GITHUB_INTEGRATION` (off by default), so deploying code doesn't change behaviour until you turn it on.

### PR-1: Integration framework (sequential)

- New Django app `plane.integrations` (registered in `INSTALLED_APPS`) with the data model above and its migrations.
- Webhook ingress view: HMAC check, delivery persistence and dedupe, 202 response; processing task on the existing Celery worker.
- Event router (`event` + `action` → handler registry), idempotent handler base class, retry with backoff, dead-letter status.
- GitHub client (JWT, installation token cache, user-token refresh, rate-limit handling, pagination, base URL abstraction).
- Encryption helpers for tokens and keys, using the instance encryption.
- `ENABLE_GITHUB_INTEGRATION` flag; the bot-user factory.
- Activity helper: `record_integration_activity(issue, verb, entity, actor=bot)` going through the existing `issue_activity` task.
- **Acceptance:** a fixture-driven test suite posts signed sample payloads (installation, pull_request, push, issues) and checks that each is stored, deduped, routed and retried. A bad signature returns 401.
- Delivers: groundwork for F1.8 and F5.9.

### PR-2: GitHub App, install flow and personal accounts (sequential)

- Admin app (`apps/admin`): a "GitHub App" page under Integrations. It runs the manifest flow (posts the manifest with webhook URL, callback URLs, permissions and events, then exchanges the `code`) and stores the credentials encrypted. A manual form is the fallback.
  - Permissions: issues RW, pull requests RW, checks R, statuses R, deployments R, metadata R, contents R (optional, F1.7), administration RW (needed only for autolinks, F2.18; optional), members R, email R.
  - Events: installation, installation_repositories, issues, issue_comment, label, milestone, sub_issues, pull_request, pull_request_review, pull_request_review_comment, pull_request_review_thread, push, create, delete, check_run, check_suite, status, deployment, deployment_status, merge_group, repository, meta.
- Web app: resurrect the workspace Integrations settings page (route in `app/routes/core.ts`, nav entry in `packages/constants/src/settings/workspace.ts`), with an install button, a list of connected orgs, repos and disconnect.
- Install callback plus `installation*` handlers keep `IntegrationInstallation` and `IntegrationRepository` up to date.
- Profile settings: "Connected accounts → GitHub" (user OAuth), plus an admin user-map editor for unlinked GitHub logins.
- **Acceptance:** create the app from God Mode, install it on the sandbox, see the repos listed, add and remove a repo on GitHub and see the list update, connect and disconnect a personal account, uninstall cleanly.
- Delivers: F1.1, F1.2, F1.3, F1.4, F1.5, F1.7.

### PR-3: Linking core and Development panel (sequential)

- Reference parser module (pure functions, heavily unit-tested): IDs, URLs, magic-word classes, bracket mode, skip/ignore, `PROJ-NEW` tokens, multi-ID lists. The workspace setting picks Linear or Plane semantics.
- `pull_request` (opened, edited, synchronize, closed, reopened, ready_for_review, converted_to_draft), `create`/`delete` (branches) handlers upsert `ExternalEntity` and reconcile `WorkItemExternalLink`. Re-parsing on every edit removes stale links, and skip flags persist.
- Auto-assign the PR author on link (F2.12). Activity entries for link and unlink.
- Linkback comment: one per PR, updated in place.
- API: `GET/POST/DELETE /api/workspaces/{slug}/projects/{pid}/issues/{id}/development/`.
- Web: Development section in the work item sidebar (basic PR, branch and commit rows with state); manual link and unlink modal.
- **Acceptance:** branch `feat/SBX-1-x` links SBX-1; `Fixes SBX-2, SBX-3` links both as closing; `ref SBX-4` links as contributes; `skip SBX-1` removes the link and it stays removed after a push; editing the description removes dropped IDs; the linkback comment exists exactly once and updates.
- Delivers: F2.1–F2.6, F2.11–F2.13, F2.17, F4.1, F4.2.

### Parallel tracks (each a PR, or a short PR series)

**A1: PR state automation.** Rules UI in project settings → Integrations; rule evaluation for all F3.1 events; "ready to merge" computed from mergeable state, combined checks and required reviews; prevent-backwards; multi-PR aggregation; reference links excluded; activity entries; defaults. _Delivers F3.1, F3.3–F3.5, F3.8, F3.9._

- Acceptance: a scripted `gh` scenario takes a PR from draft → ready → review requested → changes requested → approved → merged and checks the state after each step; with two closing PRs, the item moves only after the second merge.

**A2: Merge queue and cancellation.** `merge_group` events and the `externally-merged` label; cancelling an item closes its PRs (with the "linked elsewhere" guard). _Delivers F3.6, F3.7._ Depends on A1. (Base-branch and repository rules with the no-action override, F3.2, shipped in A1.)

**B1: Commit linking.** `push` handler: parses commit messages, creates commit entities and links, In Progress on push, Done when the commit lands on the default branch (squash-merge safe: detect by commit SHA on the default-branch push). _Delivers F2.10._

**C1: Rich PR card.** Reviews, review requests (users and teams), check runs, check suites and statuses rolled into a combined status; diff stats; real-time refresh through the live server; list/board PR badge display property and filters. _Delivers F4.2–F4.4, F4.6, F4.7._

**C2: Preview deployments.** `deployment_status` handling, bot-comment parsers (Vercel, Netlify, Cloudflare, Amplify), custom `…Preview` Markdown links, dropdown UI, 30-day expiry via Celery beat. _Delivers F4.5._ Depends on C1.

**D1: Issue sync core.** Mapping UI (direction, trigger mode, state map including state*reason, field map); create and update in both directions for title, description, state, labels, assignees, priority, sub-issues, milestone ↔ module/cycle; Markdown ↔ HTML conversion with image re-hosting; echo suppression and conflict policy; sync banner; unlink; repo picker and "Create without GitHub" on create. \_Delivers F5.1–F5.4, F5.8–F5.11.* Depends on PR-2 only (can start alongside PR-3).

**D2: Comments, mentions and references.** Comment create, edit and delete both ways with attribution; mentions; `#12` references as links; issue transfer. _Delivers F5.5–F5.7, F5.12 (F5.14 not applicable on CE)._ Depends on D1.

**D3: Historical import.** Resumable backfill job with filters, progress UI and rate-limit pacing. _Delivers F5.13._ Depends on D1.

**E1: Git workflow helpers.** Copy branch name (shortcut, workspace template, per-user override, auto-start/assign on copy); create branch or draft PR from the work item; Autolinks provisioning and re-sync when identifiers change; command palette actions. _Delivers F2.14–F2.16, F2.18, F8.3._

**F1: Notifications and views.** Inbox notifications through the existing notification task; Reviews view at `/{slug}/reviews`; project Pull requests tab; outgoing Plane webhook events. _Delivers F6.1–F6.4._ Depends on C1 for review and check data.

**G1: Automations engine.** Trigger, condition and action rule model; evaluator hooked into the event router; project settings UI; execution log. _Delivers F7.1, F7.2._

**H1: AI and smart linking.** `PROJ-NEW` creation (non-AI path), then the LLM-assisted title, description, labels, cycle and module using the configured provider; auto-link suggestions on merge (title/branch/description similarity plus author's recent items) with an accept/dismiss UI. _Delivers F2.7–F2.9._

**I1: Enterprise hosts.** GHES and GHE.com provider records, a per-installation base URL, the manifest flow against the enterprise host, and the full test matrix (rerun the PR-3/A1/D1 scenarios on a GHES trial or `ghe.com` org). _Delivers F1.6._ Depends on PR-2 only.

**J1: Operations.** Health page (deliveries, failures, replay, rate-limit budget), resync repo, reset integration, structured logs and metrics. _Delivers F1.8._ Depends on PR-1 only.

**K1: API, MCP and diff viewer.** Public REST endpoints for development items; new tools in `.local-plane-mcp`; read-only diff viewer that uses contents permission. _Delivers F8.1, F8.2, F8.4._ Depends on C1.

### Feature → PR coverage check

F1.1–1.5, 1.7 → PR-2 · F1.6 → I1 · F1.8 → J1 · F2.1–2.6, 2.11–2.13, 2.17 → PR-3 · F2.7–2.9 → H1 · F2.10 → B1 · F2.14–2.16, 2.18 → E1 · F3.1–3.5, 3.8, 3.9 → A1 · F3.6, 3.7 → A2 · F4.1, 4.2 → PR-3 · F4.2–4.4, 4.6, 4.7 → C1 · F4.5 → C2 · F5.1–5.4, 5.8–5.11 → D1 · F5.5–5.7, 5.12, 5.14 → D2 · F5.13 → D3 · F6.x → F1 · F7.x → G1 · F8.1, 8.2, 8.4 → K1 · F8.3 → E1. Every feature ID is assigned to a PR.

---

## 5. Testing strategy

- **Unit:** parser, rule evaluator, state-ordering, Markdown↔HTML, conflict resolution.
- **Fixture:** recorded GitHub webhook payloads (`apps/api/plane/integrations/tests/fixtures/github/*.json`) replayed through the ingress with valid signatures.
- **Contract:** the GitHub client tested against recorded HTTP (VCR-style cassettes).
- **End-to-end:** `scripts/integrations/e2e/*.sh` drive the sandbox repo with `gh` (create branch, PR, review, merge), then poll the Plane API for the expected state. These run locally against `<your-plane-url>`, because GitHub webhooks need a public URL and the Cloudflare Tunnel already provides one.
- **Per-track acceptance scripts** live with each PR and are rerun before every upstream-sync merge.

## 6. Risks

- **Upstream drift.** Mitigated by keeping our code in its own Django app and frontend directories, touching few upstream files, and merging upstream weekly.
- **Two-way sync loops and conflicts.** Mitigated by echo suppression and field-level timestamps; D1 ships behind per-mapping toggles.
- **GitHub rate limits during backfill.** Mitigated by pacing, ETags and resumable jobs.
- **AGPL.** The fork stays AGPL-3.0. Because the instance is network-accessible, the modified source must stay available, which the public fork satisfies.
- **Exposed webhook endpoint.** Mitigated by HMAC verification, a per-IP rate limit and payload size caps. The meta event handles a deleted app.
