# GitHub ↔ Plane for AI coding agents: plan

Status: draft, 2026-12-13
Builds on: `GITHUB_INTEGRATION_PLAN.md` (F1–F8, all merged), `MCP_TOOLS.md`

## Goal

An AI coding agent (Claude Code, Codex, a GitHub Action, an Orca worker) should be able to go from "work on MCORE-61" to a merged, correctly linked PR without needing UUIDs, without guessing conventions and without a human fixing the links. It should also hear back when CI fails or a reviewer asks for changes. Everything stays on self-hosted CE and reuses the linking, automation and webhook machinery that already exists.

## Where agents struggle today

| #   | Friction                                                                                                                                                                                                         | Evidence                                                    |
| --- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------- |
| 1   | Every development endpoint and MCP tool needs `project_id` and the work item **UUID**. Agents know `MCORE-61`, so they need an extra lookup round-trip first.                                                    | `api/public.py`, `mcp/tools.py` (`work_item_id: UUID`)      |
| 2   | The three development MCP tools run as a separate **stdio** server that needs a repo checkout. The remote `plane-mcp` server that agents actually connect to doesn't have them.                                  | `MCP_TOOLS.md`                                              |
| 3   | Linking depends on free-text conventions (branch name, `[PROJ-1]` in the title, magic words). An agent can't check how a PR _will_ be linked before opening it, so mistakes surface only after the webhook runs. | `linking/parser.py`                                         |
| 4   | There's no single "what do I need to know" call. Starting or resuming a task means piecing together the work item, acceptance criteria, linked PRs, failing checks and review comments from several APIs.        | F4 data is split across `development/`, `diff/`, `reviews/` |
| 5   | Feedback doesn't reach the agent. Failing checks and change requests go to Plane's inbox and outgoing webhooks, and nothing can wake an agent to act on them.                                                    | `outgoing.py` (F6.4), `notifications.py`                    |
| 6   | PRs written by agents look like ordinary user PRs: they carry no agent identity and no audit trail. Auto-assigning to the PR author (F2.12) can pick the wrong person when a bot or shared account opens the PR. | `pull_requests.py`, `users.py`                              |
| 7   | Repo conventions (branch format, magic words, `PROJ-NEW`) live only in Plane settings. A repo's `AGENTS.md` / `CLAUDE.md` doesn't know them.                                                                     | `preferences.py` (branch template)                          |

## Phases

Each phase is one PR, merged the same way as the earlier phases. Phases A and B unblock most of the value. C–F are independent of each other and can run as parallel tracks.

### Phase A: Address work items by identifier (fixes 1, 2)

- **A1. Identifier routes.** Add `GET/POST /api/v1/workspaces/<slug>/work-items/<IDENT-123>/development/…` mirroring the UUID routes, resolving the project from the identifier prefix. Same `X-API-Key` auth and permissions. Keep the UUID routes.
- **A2. MCP tools accept `work_item`.** Each tool takes either `work_item: "MCORE-61"` or the UUID triple. Error messages say what to do next, for example "No work item MCORE-999. Did you mean MCORE-99?"
- **A3. Serve the tools over HTTP.** Add a streamable-HTTP transport to `plane/integrations/mcp/server.py` and route it through the API container (`/api/integrations/mcp/`, API-key auth, a workspace header like `plane-mcp`'s). That way one remote URL serves both the upstream tools and the development tools, with no checkout needed. The stdio mode stays.
- Tests: route parity with the UUID endpoints, cross-workspace denial, unknown identifier.

### Phase B: Context bundle and link dry-run (fixes 3, 4)

- **B1. `get_work_context(work_item)`.** One read that returns what an agent needs to start or resume:
  - title and description as Markdown
  - acceptance criteria (a description checklist or `## Acceptance` section, parsed out)
  - state, assignees, parent and sub-items, labels, cycle and module
  - the suggested branch name and the repositories the item can be built in (with default branches)
  - linked PRs with state, failing check names and URLs, unresolved review comments (file, line, body) and preview URLs
  - recent comments

  Output is size-bounded with a `truncated` flag. REST endpoint plus MCP tool.

- **B2. `preview_links(branch?, title?, body?, commits?)`.** A dry run of `linking/parser.py` and `service.py`. It returns the links that _would_ be created (item, link type, whether it closes, which automation would fire) plus warnings: unknown identifier, `PROJ-NEW` without a magic word, closing link to an already completed item. Agents call it before `gh pr create`. No writes.
- **B3. `start_work(work_item, repository?)`.** Takes the branch name, moves the item to Started, assigns the caller, and can create the branch or a draft PR (reusing F2.15 and F2.16). It's idempotent: calling it again returns the existing branch and PR. This is the agent version of "copy branch name".
- **B4. A structured linking trailer.** Also accept git-style trailers in PR bodies and commit messages, for example `Plane: closes MCORE-61` and `Plane-Refs: MCORE-12, MCORE-13`. They're unambiguous for agents to produce, and existing magic words keep working.

### Phase C: Feedback to agents (fixes 5)

- **C1. Agent subscriptions.** A per-project table of `(event, filter, target)` where:
  - events: `checks.failed`, `review.changes_requested`, `review.comment`, `pr.merge_conflict`, `work_item.assigned_to_agent`, `work_item.commented`
  - targets: a signed HTTPS webhook, or a GitHub `repository_dispatch` / `workflow_dispatch` so a Claude Code / Codex GitHub Action re-runs on the same branch
- **C2. Payloads include the context.** Each event embeds the B1 bundle, trimmed to what changed (the failing check log tail or the new review comments), so the agent can act without calling back.
- **C3. Loop guards.** Per-PR attempt counter, a cooldown, and a maximum of N automatic retries. After that the work item gets a "needs human" label and a comment. Deliveries reuse the existing outgoing-webhook queue (retries, dead-letter, replay in Operations).

### Phase D: Agent identity and assignment (fixes 6)

- **D1. Agent members.** Register an agent (name, GitHub bot login or app slug, owning user) as a workspace bot user, like the existing GitHub bot user, so items can be assigned to "Claude" and activity reads "moved to In Review by Claude via PR #22".
- **D2. Author resolution.** Commits and PRs from a registered agent login, or carrying a `Co-authored-by` / `Plane-Agent:` trailer, are attributed to the agent, and the human who dispatched it is assigned. This stops F2.12 from assigning the bot.
- **D3. Scoped agent tokens.** API keys limited to one project and the development and comment endpoints, with an expiry. They're listed with their last use under workspace settings.
- **D4. Agent queue view.** Assigning an item to an agent, or adding an `agent:ready` label, fires `work_item.assigned_to_agent` (C1). A "Agents" tab in the project pull requests view shows the items each agent is working on and the state of their PRs.

### Phase E: Conventions where agents read them (fixes 7)

- **E1. Generated conventions block.** The integration renders a Markdown block (branch format, trailer syntax, magic words, `PROJ-NEW`, the project key ↔ repo map, the MCP endpoint) from the live settings.
- **E2. Keep it in the repo.** An opt-in per repository mapping opens and refreshes a PR that writes the block between markers in `AGENTS.md` (and `CLAUDE.md` if present). The bot updates it when settings change, the same way GitHub Autolinks are kept in sync (F2.18).
- **E3. `llms.txt` and OpenAPI.** Publish an OpenAPI document for the integration endpoints and a short `llms.txt` at `/api/integrations/` describing the agent workflow.

### Phase F: Agent-aware review and completion (optional)

- **F1. PR summary → work item.** When an agent's PR merges, post its "Summary" and "Test plan" sections as a work item comment and tick the matching acceptance criteria. Off by default.
- **F2. Sub-tasks from the PR checklist.** Unchecked `- [ ]` items in an agent PR body can become sub-work-items on request (a `/plane split` comment).
- **F3. Development panel badges.** Show "by Claude" on agent PR cards, the retry count from C3, and a "Re-run agent" button that sends the C1 dispatch by hand.

## End-to-end flow after A–C

1. A human assigns MCORE-61 to Claude in Plane. This fires `work_item.assigned_to_agent`, which starts a `workflow_dispatch` run.
2. The agent calls `start_work("MCORE-61")` and gets the branch, the Started state and a draft PR. It then calls `get_work_context` for the description and acceptance criteria.
3. Before opening or editing the PR, the agent calls `preview_links` to confirm the PR will close MCORE-61 and link no other items.
4. CI fails. `checks.failed` arrives with the log tail, and the agent pushes a fix. A reviewer requests changes, and `review.changes_requested` arrives with the comments.
5. The PR merges. Existing automation (F3) moves MCORE-61 to Done, and F1 posts the summary.

## Testing

- Unit tests for the identifier resolver, the trailer parser, `preview_links` parity with the real linker (the same fixtures run through both), and the loop guards.
- Contract tests for the MCP tools over stdio and HTTP.
- Acceptance run in `raybello/plane-integration-sandbox` with a scripted "agent" (a shell script driving `gh` and the MCP tools) going through the end-to-end flow above.

## Risks

- **Runaway loops** (C): bounded by C3 and the per-token rate limits. Dispatch targets are off until an admin enables them per project.
- **Prompt injection through context** (B1, C2): PR comments and descriptions are untrusted. Bundles label them as data, and documentation tells agent runners not to treat them as instructions.
- **Token scope** (D3): agent tokens must not grant workspace admin. Rotation and expiry are enforced.
- **Upstream drift** (A3): serve the HTTP MCP from our own route rather than patching `plane-mcp-server`.
