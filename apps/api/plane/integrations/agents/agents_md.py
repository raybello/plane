# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""E2: keep the conventions block in a repository's AGENTS.md (and CLAUDE.md).

Per repository opt-in, stored in the `agents_md_sync_repositories` workspace
setting (a list of IntegrationRepository ids, see preferences.py). For each
opted-in repository the GitHub App keeps ONE pull request open from the
stable branch `plane/agent-conventions` that writes the block between the
`<!-- plane:conventions:start -->` / `<!-- plane:conventions:end -->`
markers:

- AGENTS.md is created when missing; CLAUDE.md is only updated when it exists.
- The branch holds one commit on top of the default branch (rewritten on every
  change, built with the git data API so the update is atomic). Plane owns it.
- If the default branch is already up to date, nothing is pushed and a stale
  bot PR is closed.
- An open PR from the branch is reused, so there are never duplicates.

Runs in Celery, debounced per workspace (schedule_sync), when a repository is
opted in and when a relevant setting, mapping or project key changes.
Needs the App's `contents: write` permission (pull_requests: write is already
part of the default manifest).
"""

import base64
import logging
from typing import Dict, Iterable, List, Optional

from celery import shared_task
from django.db import transaction
from django.utils import timezone

from plane.integrations.agents.conventions import (
    MARKER_END,
    MARKER_START,
    conventions_hash,
    render_conventions,
)
from plane.integrations.constants import Provider
from plane.integrations.github.client import GitHubClient
from plane.integrations.github.errors import GitHubError, GitHubNotFound, GitHubRequestError
from plane.integrations.models import IntegrationRepository, IntegrationSetting
from plane.integrations.preferences import get_settings, update_settings

logger = logging.getLogger("plane.integrations")

SETTING_KEY = "agents_md_sync_repositories"
STATUS_KEY = "agents_md_sync_status"
BRANCH = "plane/agent-conventions"
AGENTS_FILE = "AGENTS.md"
OPTIONAL_FILES = ("CLAUDE.md",)  # only updated when they already exist
COMMIT_MESSAGE = "docs: update Plane conventions for coding agents"
PR_TITLE = "Update Plane conventions for coding agents"
PR_BODY = (
    "Plane keeps a generated section in `AGENTS.md` (and `CLAUDE.md` when the repository has one) so coding "
    "agents know how branches, pull requests and commits link to Plane work items.\n\n"
    "Only the text between the `plane:conventions` markers is touched. Plane updates this pull request when "
    "the workspace's GitHub settings, repository mappings or project keys change; edit those in Plane "
    "rather than here. The `plane/agent-conventions` branch is managed by Plane and is rewritten on each update.\n\n"
    "Turn this off in Plane: Workspace settings → Integrations → GitHub → Agent conventions."
)
NEW_FILE_HEADER = "# AGENTS.md\n\nInstructions for AI coding agents working in this repository.\n\n"
DEBOUNCE_SECONDS = 10
LOCK_SECONDS = 120


def _redis():
    from plane.settings.redis import redis_instance

    return redis_instance()


# --- opt-in and status --------------------------------------------------------------------------


def enabled_repository_ids(workspace_id) -> List[str]:
    return list(get_settings(workspace_id)[SETTING_KEY])


def set_repository_enabled(workspace_id, repository_id, enabled: bool) -> List[str]:
    ids = set(enabled_repository_ids(workspace_id))
    if enabled:
        ids.add(str(repository_id))
    else:
        ids.discard(str(repository_id))
    return update_settings(workspace_id, {SETTING_KEY: sorted(ids)})[SETTING_KEY]


def get_status(workspace_id) -> Dict[str, Dict]:
    row = IntegrationSetting.objects.filter(workspace_id=workspace_id, provider=Provider.GITHUB, key=STATUS_KEY).first()
    value = (row.value or {}).get("value") if row else None
    return value if isinstance(value, dict) else {}


def _save_status(workspace_id, repository_id, status: Dict) -> None:
    with transaction.atomic():
        row, _ = IntegrationSetting.objects.select_for_update().get_or_create(
            workspace_id=workspace_id, provider=Provider.GITHUB, key=STATUS_KEY, defaults={"value": {"value": {}}}
        )
        current = (row.value or {}).get("value")
        current = current if isinstance(current, dict) else {}
        current[str(repository_id)] = status
        row.value = {"value": current}
        row.save(update_fields=["value", "updated_at"])


# --- file contents ------------------------------------------------------------------------------


def upsert_block(existing: Optional[str], block: str) -> str:
    """Put the block between the markers, appending it (or creating the file) when there are none."""
    block = block.rstrip("\n")
    if existing is None:
        return f"{NEW_FILE_HEADER}{block}\n"
    start = existing.find(MARKER_START)
    end = existing.find(MARKER_END, start + 1) if start != -1 else -1
    if start != -1 and end != -1:
        return existing[:start] + block + existing[end + len(MARKER_END) :]
    if not existing.strip():
        return f"{block}\n"
    return f"{existing.rstrip()}\n\n{block}\n"


def read_file(client: GitHubClient, repo: str, path: str, ref: str) -> Optional[str]:
    try:
        data = client.get(f"/repos/{repo}/contents/{path}", params={"ref": ref})
    except GitHubNotFound:
        return None
    if not isinstance(data, dict) or data.get("type") != "file":
        return None
    if data.get("encoding") != "base64":
        raise GitHubRequestError(f"{path} is too large to update through the GitHub API", status=413)
    return base64.b64decode(data.get("content") or "").decode("utf-8")


def _open_pull_request(client: GitHubClient, repo: str) -> Optional[Dict]:
    owner = repo.split("/", 1)[0]
    pulls = client.get(f"/repos/{repo}/pulls", params={"head": f"{owner}:{BRANCH}", "state": "open"}) or []
    return pulls[0] if pulls else None


def _branch_head(client: GitHubClient, repo: str) -> Optional[str]:
    try:
        return client.get(f"/repos/{repo}/git/ref/heads/{BRANCH}")["object"]["sha"]
    except GitHubNotFound:
        return None


# --- one repository -----------------------------------------------------------------------------


def sync_repository(repository: IntegrationRepository, client: Optional[GitHubClient] = None) -> Dict:
    """Open or refresh the conventions PR for one repository. Idempotent."""
    client = client or GitHubClient.for_installation(repository.installation)
    repo = repository.full_name
    block = render_conventions(repository.workspace, repository)
    base = repository.default_branch or client.get(f"/repos/{repo}").get("default_branch") or "main"
    base_sha = client.get(f"/repos/{repo}/git/ref/heads/{base}")["object"]["sha"]

    changes = {}
    for path in (AGENTS_FILE, *OPTIONAL_FILES):
        existing = read_file(client, repo, path, base)
        if existing is None and path != AGENTS_FILE:
            continue
        updated = upsert_block(existing, block)
        if updated != existing:
            changes[path] = updated

    result = {"hash": conventions_hash(block), "files": sorted(changes), "base": base}
    open_pr = _open_pull_request(client, repo)
    if not changes:
        if open_pr:  # the default branch already has this exact block: the bot PR is stale
            client.patch(f"/repos/{repo}/pulls/{open_pr['number']}", json={"state": "closed"})
        return {**result, "state": "up_to_date", "pull_request": None}

    base_tree = client.get(f"/repos/{repo}/git/commits/{base_sha}")["tree"]["sha"]
    tree = client.post(
        f"/repos/{repo}/git/trees",
        json={
            "base_tree": base_tree,
            "tree": [
                {"path": path, "mode": "100644", "type": "blob", "content": content}
                for path, content in sorted(changes.items())
            ],
        },
    )["sha"]

    head = _branch_head(client, repo)
    pushed = True
    if head is not None:
        commit = client.get(f"/repos/{repo}/git/commits/{head}")
        parents = [parent.get("sha") for parent in commit.get("parents") or []]
        pushed = not (commit["tree"]["sha"] == tree and parents == [base_sha])
    if pushed:
        new_commit = client.post(
            f"/repos/{repo}/git/commits", json={"message": COMMIT_MESSAGE, "tree": tree, "parents": [base_sha]}
        )["sha"]
        if head is None:
            client.post(f"/repos/{repo}/git/refs", json={"ref": f"refs/heads/{BRANCH}", "sha": new_commit})
        else:  # Plane owns this branch: replace whatever is there with one commit on the current base
            client.patch(f"/repos/{repo}/git/refs/heads/{BRANCH}", json={"sha": new_commit, "force": True})

    if open_pr:
        state = "updated" if pushed else "unchanged"
        pr = open_pr
    else:
        state = "opened"
        try:
            pr = client.post(
                f"/repos/{repo}/pulls", json={"title": PR_TITLE, "head": BRANCH, "base": base, "body": PR_BODY}
            )
        except GitHubRequestError as exc:
            pr = _open_pull_request(client, repo) if exc.status == 422 else None
            if pr is None:  # 422 means one already exists (a concurrent run); anything else is a real error
                raise
            state = "updated"
    return {
        **result,
        "state": state,
        "pull_request": {"number": pr.get("number"), "url": pr.get("html_url")},
    }


# --- scheduling ---------------------------------------------------------------------------------


def _repositories(workspace_id, repository_ids: Optional[Iterable[str]] = None):
    ids = set(enabled_repository_ids(workspace_id))
    if repository_ids is not None:
        ids &= {str(item) for item in repository_ids}
    return IntegrationRepository.objects.filter(
        workspace_id=workspace_id,
        pk__in=list(ids),
        removed_at__isnull=True,
        is_archived=False,
        installation__suspended_at__isnull=True,
    ).select_related("installation", "workspace")


def has_enabled_repositories(workspace_id) -> bool:
    row = IntegrationSetting.objects.filter(
        workspace_id=workspace_id, provider=Provider.GITHUB, key=SETTING_KEY
    ).first()
    value = (row.value or {}).get("value") if row else None
    return bool(value)


def schedule_sync(workspace_id, *, repository_ids: Optional[List[str]] = None, force: bool = False) -> bool:
    """Queue a sync after the current transaction; bursts of changes collapse into one run per workspace.

    The debounce key lives slightly shorter than the countdown, so a change made after a run was queued
    is never lost: the queued run reads the latest settings, a later change queues another run.
    """
    if repository_ids is None and not has_enabled_repositories(workspace_id):
        return False

    def enqueue():
        if repository_ids is None and not force:
            if not _redis().set(f"integrations:agents-md:{workspace_id}", "1", nx=True, ex=DEBOUNCE_SECONDS - 1):
                return
        sync_agents_md_task.apply_async(
            args=[str(workspace_id)],
            kwargs={"repository_ids": repository_ids, "force": force},
            countdown=DEBOUNCE_SECONDS,
        )

    transaction.on_commit(enqueue)
    return True


@shared_task(bind=True, max_retries=3)
def sync_agents_md_task(self, workspace_id, repository_ids=None, force=False):
    results = {}
    status = get_status(workspace_id)
    for repository in _repositories(workspace_id, repository_ids):
        key = str(repository.id)
        previous = status.get(key) or {}
        block_hash = conventions_hash(render_conventions(repository.workspace, repository))
        if not force and previous.get("hash") == block_hash and not previous.get("error"):
            results[repository.full_name] = "skipped"
            continue
        lock = f"integrations:agents-md:lock:{key}"
        if not _redis().set(lock, "1", nx=True, ex=LOCK_SECONDS):
            results[repository.full_name] = "locked"
            continue
        try:
            outcome = sync_repository(repository)
            _save_status(
                workspace_id,
                key,
                {
                    "state": outcome["state"],
                    "hash": outcome["hash"],
                    "pull_request": outcome["pull_request"],
                    "files": outcome["files"],
                    "error": "",
                    "synced_at": timezone.now().isoformat(),
                },
            )
            results[repository.full_name] = outcome["state"]
        except GitHubError as exc:
            if exc.retryable and self.request.retries < self.max_retries:
                raise self.retry(exc=exc, countdown=60)
            message = str(exc)
            if exc.status in (403, 404):
                message += (
                    " The GitHub App needs “Contents: Read and write” on this repository; accept the updated "
                    "permissions on the installation (GitHub → Settings → Applications)."
                )
            logger.warning("AGENTS.md sync failed for %s: %s", repository.full_name, exc)
            _save_status(
                workspace_id,
                key,
                {**previous, "state": "error", "error": message[:500], "synced_at": timezone.now().isoformat()},
            )
            results[repository.full_name] = "error"
        finally:
            _redis().delete(lock)
    return results
