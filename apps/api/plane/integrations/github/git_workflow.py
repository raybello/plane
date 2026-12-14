# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Git workflow helpers: branch names, creating branches and draft PRs, and GitHub autolinks."""

import logging
import re
import unicodedata
from typing import Dict, Optional

from celery import shared_task
from django.conf import settings

from plane.db.models import Project, ProjectMember
from plane.integrations.constants import Provider
from plane.integrations.github.client import GitHubClient
from plane.integrations.github.errors import GitHubError, GitHubNotFound, GitHubRequestError
from plane.integrations.models import IntegrationInstallation, IntegrationSetting, IntegrationUserAccount
from plane.integrations.preferences import get_settings
from plane.integrations.workitems import assign_if_unassigned, first_state, set_state

logger = logging.getLogger("plane.integrations")

TITLE_MAX = 40
BRANCH_MAX = 120
BEFORE_STARTED = ("backlog", "unstarted", "triage")


def _slug(text: str, max_length: int = TITLE_MAX) -> str:
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    text = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    if len(text) > max_length:
        text = text[:max_length].rsplit("-", 1)[0] or text[:max_length]
    return text


def sanitize_ref(name: str) -> str:
    """Make a string a valid git branch name (git check-ref-format rules)."""
    name = re.sub(r"[\s~^:?*\[\\\x00-\x1f\x7f]+", "-", name)
    name = re.sub(r"\.{2,}", ".", name)
    name = re.sub(r"/{2,}", "/", name)
    name = re.sub(r"@\{", "-", name)
    parts = [part.strip(".").removesuffix(".lock") for part in name.split("/")]
    name = "/".join(part for part in parts if part)
    name = re.sub(r"-{2,}", "-", name).strip("-/.")
    return name[:BRANCH_MAX].rstrip("-/.") or "branch"


def user_key(user_id) -> str:
    return f"user:{user_id}:branch_name_format"


def personal_format(workspace_id, user_id) -> Optional[str]:
    row = IntegrationSetting.objects.filter(
        workspace_id=workspace_id, provider=Provider.GITHUB, key=user_key(user_id)
    ).first()
    value = (row.value or {}).get("value") if row else None
    return value or None


def branch_name(issue, user) -> str:
    template = personal_format(issue.workspace_id, user.id) or get_settings(issue.workspace_id)["branch_name_format"]
    account = IntegrationUserAccount.objects.filter(user=user).first()
    username = account.login if account else (user.display_name or user.username or "me")
    return render_branch_template(template, username, issue.project.identifier, issue.sequence_id, issue.name)


def render_branch_template(template: str, username: str, project_identifier: str, number, title: str) -> str:
    """Fill a branch name template; the work item ID is appended when the template leaves it out."""
    identifier = f"{project_identifier}-{number}"
    values = {
        "username": _slug(username, 39),
        "identifier": identifier.lower(),
        "IDENTIFIER": identifier,
        "project": project_identifier.lower(),
        "number": str(number),
        "title": _slug(title),
    }

    def replace(match):
        return values.get(match.group(1), match.group(0))

    name = re.sub(r"\{([A-Za-z_]+)\}", replace, template)
    name = sanitize_ref(name)
    # Linking relies on the ID being in the branch name.
    if identifier.lower() not in name.lower():
        name = sanitize_ref(f"{name}-{identifier.lower()}")
    return name


def on_branch_copied(issue, user, *, start: Optional[bool] = None, assign: Optional[bool] = None) -> Dict[str, bool]:
    """Optionally start the work item and assign the person who copied its branch name.

    `start` / `assign` override the workspace settings (start_work always passes them).
    """
    prefs = get_settings(issue.workspace_id)
    start = prefs["start_on_branch_copy"] if start is None else start
    assign = prefs["assign_on_branch_copy"] if assign is None else assign
    result = {"started": False, "assigned": False}
    if assign:
        result["assigned"] = assign_if_unassigned(issue, user, user)
    if start and (issue.state is None or issue.state.group in BEFORE_STARTED):
        result["started"] = set_state(issue, first_state(issue.project_id, "started"), user)
    return result


def create_branch(client: GitHubClient, repo: str, name: str, base: str) -> Dict:
    base_ref = client.get(f"/repos/{repo}/git/ref/heads/{base}")
    sha = base_ref["object"]["sha"]
    try:
        client.post(f"/repos/{repo}/git/refs", json={"ref": f"refs/heads/{name}", "sha": sha})
    except GitHubRequestError as exc:
        if exc.status != 422:  # 422: the branch already exists, which is fine
            raise
    return {"sha": sha, "name": name}


def create_draft_pull_request(client: GitHubClient, repo: str, branch: str, base: str, title: str, body: str):
    """A PR needs at least one commit; an empty commit on the new branch makes the draft possible."""
    head = client.get(f"/repos/{repo}/git/ref/heads/{branch}")["object"]["sha"]
    if head == client.get(f"/repos/{repo}/git/ref/heads/{base}")["object"]["sha"]:
        tree = client.get(f"/repos/{repo}/git/commits/{head}")["tree"]["sha"]
        commit = client.post(
            f"/repos/{repo}/git/commits",
            json={"message": f"Start {title}", "tree": tree, "parents": [head]},
        )
        client.patch(f"/repos/{repo}/git/refs/heads/{branch}", json={"sha": commit["sha"], "force": False})
    return client.post(
        f"/repos/{repo}/pulls",
        json={"title": title, "head": branch, "base": base, "body": body, "draft": True},
    )


# --- autolinks -------------------------------------------------------------------------------------


def autolink_template(workspace_slug: str, identifier: str) -> str:
    base = (settings.WEB_URL or settings.APP_BASE_URL or "").rstrip("/")
    return f"{base}/{workspace_slug}/browse/{identifier}-<num>/"


def sync_autolinks(installation: IntegrationInstallation, client: Optional[GitHubClient] = None) -> Dict[str, int]:
    """Make every connected repo autolink each project key (KEY-123) to Plane, and drop our stale ones."""
    client = client or GitHubClient.for_installation(installation)
    workspace = installation.workspace
    identifiers = set(
        Project.objects.filter(workspace=workspace, archived_at__isnull=True).values_list("identifier", flat=True)
    )
    ours = autolink_template(workspace.slug, "")[: -len("-<num>/")]  # prefix of our URL templates
    created = removed = 0
    for repository in installation.repositories.filter(removed_at__isnull=True, is_archived=False):
        repo = repository.full_name
        try:
            existing = client.get(f"/repos/{repo}/autolinks") or []
        except GitHubNotFound:
            continue
        have = {}
        for link in existing:
            if link.get("url_template", "").startswith(ours):
                have[link["key_prefix"]] = link
        for identifier in identifiers:
            prefix = f"{identifier}-"
            wanted = autolink_template(workspace.slug, identifier)
            link = have.pop(prefix, None)
            if link and link.get("url_template") == wanted:
                continue
            if link:
                client.delete(f"/repos/{repo}/autolinks/{link['id']}")
            try:
                client.post(
                    f"/repos/{repo}/autolinks",
                    json={"key_prefix": prefix, "url_template": wanted, "is_alphanumeric": False},
                )
                created += 1
            except GitHubRequestError as exc:
                logger.warning("Could not create autolink %s on %s: %s", prefix, repo, exc)
        for link in have.values():  # projects that no longer exist or were renamed
            client.delete(f"/repos/{repo}/autolinks/{link['id']}")
            removed += 1
    return {"created": created, "removed": removed}


@shared_task(bind=True, max_retries=3)
def sync_autolinks_task(self, workspace_id):
    if not get_settings(workspace_id)["autolinks_enabled"]:
        return "disabled"
    results = {}
    for installation in IntegrationInstallation.objects.filter(workspace_id=workspace_id, suspended_at__isnull=True):
        try:
            results[installation.account_login] = sync_autolinks(installation)
        except GitHubError as exc:
            if exc.retryable and self.request.retries < self.max_retries:
                raise self.retry(exc=exc, countdown=60)
            results[installation.account_login] = {"error": str(exc)}
    return results


def can_create(user, issue) -> bool:
    return ProjectMember.objects.filter(project_id=issue.project_id, member=user, is_active=True, role__gte=15).exists()
