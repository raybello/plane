# Integrations: developer guide

Backend code lives in `apps/api/plane/integrations/` (Django app label `integrations`). See `GITHUB_INTEGRATION_PLAN.md` for the feature list and phases.

## Layout

| Path                                           | What it does                                                                                       |
| ---------------------------------------------- | -------------------------------------------------------------------------------------------------- |
| `models.py`                                    | All integration tables (`integration_*`). Hard deletes, no changes to upstream tables.             |
| `constants.py`                                 | Enums: providers, link types, PR events, delivery states.                                          |
| `conf.py`                                      | Feature flag and GitHub App credentials (InstanceConfiguration first, then env).                   |
| `crypto.py`                                    | Strict encrypt/decrypt for tokens and keys (raises instead of returning "").                       |
| `bot.py`                                       | Per-workspace "GitHub" bot user and its project membership.                                        |
| `activity.py`                                  | Writes work item activity rows (`field="github"`).                                                 |
| `github/client.py`                             | REST client: app JWT, cached installation tokens, rate limits, pagination, GHES/GHE.com base URLs. |
| `github/signature.py`                          | `X-Hub-Signature-256` signing and verification.                                                    |
| `github/handlers.py`                           | Built-in handlers (`ping`, `meta`); feature modules are imported from here.                        |
| `events/registry.py`                           | `@on(provider, event, action=None)` handler registry and `dispatch()`.                             |
| `webhooks/views.py`                            | `POST /api/integrations/github/webhook/`: verify, store, enqueue, 202.                             |
| `agents/conventions.py`, `agents/agents_md.py` | Agent conventions block (E1) and the AGENTS.md sync PR (E2); see `AGENTS.md`.                      |
| `tasks.py`                                     | `process_webhook_delivery`: claim, dispatch, retry with backoff, dead-letter, replay.              |
| `agents/events.py` | In-process agent event bus: `subscribe()`, `emit()`; handlers run after commit. |
| `agents/identity.py` | `get_agent_for_login()`, `get_agent_for_user()`, `is_agent_user()`. |
| `agents/members.py` | Agent members: create/update/deactivate an `IntegrationAgent` and its bot user. |
| `agents/tokens.py` | Scoped agent tokens and `AgentTokenScopeMiddleware` (the only upstream hook, in `settings.MIDDLEWARE`). |
| `agents/queue.py` | Agent queue: assignment / `agent:ready` detection, `work_item.assigned_to_agent`, `build_queue()`. |

## Event flow

1. GitHub posts to `/api/integrations/github/webhook/`.
2. The view checks the flag and the HMAC signature, then stores a `WebhookDelivery`. Duplicate `X-GitHub-Delivery` ids return 200 and are not processed twice.
3. After the transaction commits, `process_webhook_delivery` runs on the normal Celery worker.
4. The task claims the row (`select_for_update(skip_locked)`), resolves the `IntegrationInstallation`, and runs every handler registered for the event and action.
5. Outcome: `processed`, `ignored` (no handler), `failed` (retried with exponential backoff, honouring GitHub's `Retry-After` and rate-limit reset), or `dead` (non-retryable error, or 8 attempts). A row stuck in `processing` for 15 minutes, for example after a worker crash, is claimed again.

## Writing a handler

```python
from plane.integrations.constants import Provider
from plane.integrations.events.registry import EventContext, on

@on(Provider.GITHUB, "pull_request", "opened")
def link_pull_request(ctx: EventContext):
    ...  # must be idempotent: deliveries can run more than once
```

Put feature handlers in their own module, for example `github/pull_requests.py`, and import it in `github/handlers.py`. Raise a `GitHubRetryableError` subclass for transient failures; any other exception is also retried, up to the attempt limit.

## Configuration

| Key                                                                                    | Notes                                                                              |
| -------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------- |
| `ENABLE_GITHUB_INTEGRATION`                                                            | `1` to turn the integration on. Off by default; the webhook returns 404 while off. |
| `GITHUB_APP_ID`, `GITHUB_APP_SLUG`, `GITHUB_APP_CLIENT_ID`, `GITHUB_APP_CLIENT_SECRET` | From the GitHub App settings.                                                      |
| `GITHUB_APP_PRIVATE_KEY`                                                               | PEM, or base64 of the PEM.                                                         |
| `GITHUB_APP_WEBHOOK_SECRET`                                                            | Must match the App's webhook secret.                                               |
| `GITHUB_APP_HOST`                                                                      | `github.com` (default), `<name>.ghe.com`, or a GHES host.                          |

Each key is read from Instance Configuration (God Mode, PR-2) when present, otherwise from the environment. The `GITHUB_APP_` prefix keeps these separate from the GitHub _login_ keys (`GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET`).

## Tests

```bash
# from the repo root; -p keeps the test stack separate from the running one
docker compose -p plane-test -f docker-compose-test.yml run --rm --build api-tests pytest plane/tests/integrations
docker compose -p plane-test -f docker-compose-test.yml down -v
```

## Migrations

Generate them with the repo's `makemigrations` (it also updates `apps/api/migrations_lockfile.txt`). Integration migrations only create `integration_*` tables. Back up the database before applying them to a live instance.
