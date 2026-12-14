# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""`start_work` (AGENT_PLAN B3): the agent version of "copy branch name", plus branch and draft PR creation.

Reuses the branch-copy start/assign step (F2.15) and the create-branch / draft-PR helpers (F2.16).
It is idempotent: calling it again returns the same branch name, the existing branch and the open PR.
"""

from typing import Any, Dict, List, Optional

from plane.db.models import Issue, IssueAssignee
from plane.integrations.agents.identity import get_agent_for_user
from plane.integrations.conf import is_github_integration_enabled
from plane.integrations.github.client import GitHubClient
from plane.integrations.github.errors import GitHubError, GitHubNotFound
from plane.integrations.github.git_workflow import (
    branch_name,
    create_branch,
    create_draft_pull_request,
    on_branch_copied,
    sanitize_ref,
)
from plane.integrations.github.oauth import user_client
from plane.integrations.github.pull_requests import PR_LINK_SOURCES, upsert_branch, upsert_pull_request
from plane.integrations.linking.service import parser_for, reconcile_links
from plane.integrations.models import (
    ExternalEntity,
    IntegrationRepoProjectMapping,
    IntegrationRepository,
    IntegrationUserAccount,
)
from plane.integrations.constants import EntityKind
from plane.integrations.workitems import work_item_key, work_item_url


class StartWorkError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


def _repositories(issue) -> List[IntegrationRepository]:
    if not is_github_integration_enabled():
        return []
    mapped = set(
        IntegrationRepoProjectMapping.objects.filter(project_id=issue.project_id).values_list(
            "repository_id", flat=True
        )
    )
    repos = list(
        IntegrationRepository.objects.filter(
            workspace_id=issue.workspace_id, removed_at__isnull=True, is_archived=False
        ).select_related("installation")
    )
    for repo in repos:
        repo.is_mapped = repo.id in mapped
    return sorted(repos, key=lambda repo: (not repo.is_mapped, repo.full_name.lower()))


def _pick_repository(issue, requested: Optional[str]) -> Optional[IntegrationRepository]:
    repos = _repositories(issue)
    if requested:
        for repo in repos:
            if repo.full_name.lower() == requested.strip().lower():
                return repo
        names = ", ".join(repo.full_name for repo in repos) or "none"
        raise StartWorkError(f"{requested} isn't connected to this workspace. Connected repositories: {names}.")
    mapped = [repo for repo in repos if repo.is_mapped]
    if len(mapped) == 1:
        return mapped[0]
    if len(repos) == 1:
        return repos[0]
    return None


def _client(user, repository) -> GitHubClient:
    account = IntegrationUserAccount.objects.filter(user=user, host=repository.installation.host).first()
    return user_client(account) if account else GitHubClient.for_installation(repository.installation)


def _branch_exists(client, repository, name: str) -> bool:
    try:
        client.get(f"/repos/{repository.full_name}/git/ref/heads/{name}")
        return True
    except GitHubNotFound:
        return False


def _open_pull_request(client, repository, name: str) -> Optional[Dict[str, Any]]:
    """The open PR for branch `name`, from what we've stored or, failing that, from GitHub."""
    entity = (
        ExternalEntity.objects.filter(
            repository=repository, kind=EntityKind.PULL_REQUEST, data__head_ref=name, state__in=("open", "draft")
        )
        .order_by("-updated_at")
        .first()
    )
    if entity is not None:
        return {"entity": entity}
    owner = repository.full_name.split("/", 1)[0]
    pulls = client.get(f"/repos/{repository.full_name}/pulls", params={"head": f"{owner}:{name}", "state": "open"})
    if pulls:
        return {"payload": pulls[0]}
    return None


def _link_text(entity, user, *, branch: str = "", title: str = "", body: str = "", sources=PR_LINK_SOURCES):
    """Link the entity from its text the way the webhook will, so the later webhook changes nothing."""
    result = parser_for(entity.workspace).parse_pull_request(branch=branch, title=title, body=body)
    reconcile_links(entity, result, sources=sources, actor=user)


def _pr_summary(entity, created: bool) -> Dict[str, Any]:
    return {
        "number": entity.number,
        "url": entity.url,
        "state": entity.state,
        "draft": bool((entity.data or {}).get("draft")),
        "created": created,
    }


def _draft_body(key: str, user) -> str:
    """The draft PR's description. An agent's draft carries its Plane-Agent trailer, since the GitHub App
    opens the PR on its behalf (D2 attribution)."""
    body = f"Plane: closes {key}"
    agent = get_agent_for_user(user)
    if agent is not None:
        body += f"\nPlane-Agent: {agent.slug}"
    return body


def start_work(
    issue,
    user,
    *,
    repository: Optional[str] = None,
    base_branch: Optional[str] = None,
    branch: Optional[str] = None,
    create_branch_on_github: Optional[bool] = None,
    draft_pr: bool = False,
    start: bool = True,
    assign: bool = True,
) -> Dict[str, Any]:
    """Start `issue` for `user`: branch name, Started state, assignment, and optionally branch + draft PR.

    create_branch_on_github defaults to True when a repository is known (given, the project's only mapped
    repository, or the workspace's only repository). Raises StartWorkError.
    """
    issue = Issue.issue_objects.select_related("project", "workspace", "state").get(pk=issue.pk)
    key = work_item_key(issue)
    if branch:
        name = sanitize_ref(branch)
        if key.lower() not in name.lower():  # linking needs the ID in the branch name
            name = sanitize_ref(f"{name}-{key.lower()}")
    else:
        name = branch_name(issue, user)

    repo = _pick_repository(issue, repository)
    wants_branch = create_branch_on_github if create_branch_on_github is not None else repo is not None
    if (wants_branch or draft_pr) and repo is None:
        names = ", ".join(r.full_name for r in _repositories(issue)) or "none connected"
        raise StartWorkError(f"Pass 'repository' to create the branch or draft PR. Choose one of: {names}.")

    moved = on_branch_copied(issue, user, start=start, assign=assign)

    response: Dict[str, Any] = {
        "branch_name": name,
        "started": moved["started"],
        "assigned": moved["assigned"],
        "repository": repo.full_name if repo else None,
        "base_branch": None,
        "branch": None,
        "pull_request": None,
    }
    if repo is not None and (wants_branch or draft_pr):
        base = (base_branch or repo.default_branch or "main").strip()
        response["base_branch"] = base
        try:
            client = _client(user, repo)
            existed = _branch_exists(client, repo, name)
            if not existed:
                create_branch(client, repo.full_name, name, base)
            branch_entity = upsert_branch(repo, name)
            _link_text(branch_entity, user, branch=name, sources=("branch",))
            response["branch"] = {"name": name, "url": branch_entity.url, "created": not existed}

            if draft_pr:
                found = _open_pull_request(client, repo, name)
                if found and "entity" in found:
                    response["pull_request"] = _pr_summary(found["entity"], created=False)
                else:
                    created = found is None
                    if created:
                        payload = create_draft_pull_request(
                            client,
                            repo.full_name,
                            name,
                            base,
                            title=f"{key} {issue.name}"[:250],
                            body=_draft_body(key, user),
                        )
                    else:
                        payload = found["payload"]
                    entity, _ = upsert_pull_request(repo, payload)
                    _link_text(
                        entity,
                        user,
                        branch=(payload.get("head") or {}).get("ref", name),
                        title=payload.get("title") or "",
                        body=payload.get("body") or "",
                    )
                    response["pull_request"] = _pr_summary(entity, created=created)
        except GitHubError as exc:
            hint = ""
            if exc.status in (403, 404):
                hint = " The GitHub App (or your connected GitHub account) needs write access to repository contents."
            raise StartWorkError(f"GitHub refused: {exc}.{hint}", status=502) from exc
    elif repo is None:
        response["repositories"] = [
            {"full_name": r.full_name, "default_branch": r.default_branch, "mapped": r.is_mapped}
            for r in _repositories(issue)
        ]

    issue = Issue.issue_objects.select_related("project", "workspace", "state").get(pk=issue.pk)
    response["work_item"] = {
        "identifier": key,
        "url": work_item_url(issue),
        "title": issue.name,
        "state": issue.state.name if issue.state_id else None,
        "state_group": issue.state.group if issue.state_id else None,
        "assignees": [
            row.assignee.display_name for row in IssueAssignee.objects.filter(issue=issue).select_related("assignee")
        ],
    }
    steps = []
    if response["branch"]:
        steps.append(f"git fetch origin && git switch {name}")
    else:
        steps.append(f"git switch -c {name}")
    steps.append("Call preview_links with your branch, PR title and body before opening or editing the PR.")
    if not response["pull_request"]:
        steps.append(f"Open the PR with 'Plane: closes {key}' in its description so merging completes {key}.")
    response["next_steps"] = steps
    return response
