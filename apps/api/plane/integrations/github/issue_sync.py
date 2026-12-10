# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Two-way GitHub Issues <-> Plane work item sync.

Each synced pair keeps a snapshot of the last values both sides agreed on,
in GitHub terms (body as markdown plus a hash of the Plane HTML). A side's
own changes are the fields that differ from the snapshot. Inbound applies
GitHub's changes to Plane and outbound applies Plane's to GitHub; both
then store the new agreed values, so the echo of our own write is a no-op.
When both sides changed a field since the last sync, the later edit wins.

Synced fields: title, description, state (with GitHub's state_reason),
labels, assignees, priority (as "priority: <level>" labels), milestone
(<-> module or cycle, per mapping) and parent (GitHub sub-issues).
"""

import logging
from typing import Any, Dict, List, Optional, Tuple

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from plane.db.models import (
    Cycle,
    CycleIssue,
    Issue,
    IssueAssignee,
    IssueLabel,
    Label,
    Module,
    ModuleIssue,
    State,
    User,
)
from plane.integrations.bot import ensure_bot_project_member
from plane.integrations.constants import EntityKind, LinkSource, LinkType, SyncDirection, SyncOrigin, SyncTrigger
from plane.integrations.github.client import GitHubClient
from plane.integrations.github.hosts import issue_url_for
from plane.integrations.github.markup import html_hash, html_to_markdown, markdown_to_html
from plane.integrations.models import (
    ExternalEntity,
    ExternalUserMapping,
    IntegrationRepoProjectMapping,
    IntegrationUserAccount,
    SyncRecord,
    WorkItemExternalLink,
)
from plane.integrations.users import find_plane_user

logger = logging.getLogger("plane.integrations")

INBOUND = (SyncDirection.INBOUND, SyncDirection.BIDIRECTIONAL)
OUTBOUND = (SyncDirection.OUTBOUND, SyncDirection.BIDIRECTIONAL)
PLANE_TRIGGER_LABEL = "plane"  # on GitHub: label an issue to bring it into Plane
GITHUB_TRIGGER_LABEL = "github"  # in Plane: label a work item to send it to GitHub
PRIORITIES = ("urgent", "high", "medium", "low")
PRIORITY_PREFIX = "priority: "
FIELDS = ("title", "body", "state", "labels", "assignees", "priority", "milestone", "parent")

DEFAULT_FIELD_MAP = {
    "labels": True,
    "assignees": True,
    "priority": True,
    "milestone": "module",
    "parent": True,
    "comments": True,
}


def field_map(mapping: IntegrationRepoProjectMapping) -> Dict[str, Any]:
    return {**DEFAULT_FIELD_MAP, **(mapping.field_map or {})}


def _excluded_label(name: str) -> bool:
    lowered = name.lower()
    return lowered in (PLANE_TRIGGER_LABEL, GITHUB_TRIGGER_LABEL) or lowered.startswith(PRIORITY_PREFIX)


# --- snapshots -----------------------------------------------------------------------


def github_snapshot(issue: Dict[str, Any]) -> Dict[str, Any]:
    labels = [label["name"] if isinstance(label, dict) else label for label in issue.get("labels") or []]
    priority = None
    for name in labels:
        if name.lower().startswith(PRIORITY_PREFIX) and name.lower()[len(PRIORITY_PREFIX) :] in PRIORITIES:
            priority = name.lower()[len(PRIORITY_PREFIX) :]
    state_reason = issue.get("state_reason") if issue.get("state") == "closed" else None
    return {
        "title": issue.get("title") or "",
        "body": {"md": (issue.get("body") or "").replace("\r\n", "\n")},
        "state": f"closed:{state_reason or 'completed'}" if issue.get("state") == "closed" else "open",
        "labels": sorted({name for name in labels if not _excluded_label(name)}, key=str.lower),
        "assignees": sorted(a["login"] for a in issue.get("assignees") or [] if a.get("login")),
        "priority": priority,
        "milestone": (issue.get("milestone") or {}).get("title"),
        "parent": None,  # filled from sub-issue events / the parent link
    }


def _github_login_for(workspace_id, host: str, user_id) -> Optional[str]:
    mapping = ExternalUserMapping.objects.filter(workspace_id=workspace_id, host=host, user_id=user_id).first()
    if mapping:
        return mapping.login
    account = IntegrationUserAccount.objects.filter(user_id=user_id, host=host).first()
    return account.login if account else None


def login_resolver(workspace_id, installation):
    """GitHub login -> Plane user id (for turning @mentions into Plane mentions)."""

    def resolve(login: str):
        user = find_plane_user(workspace_id, provider=installation.provider, host=installation.host, login=login)
        return user.id if user else None

    return resolve


def user_resolver(workspace_id, host: str):
    """Plane user id -> how the mention reads on GitHub: @login when known, else their name."""

    def resolve(user_id: str):
        login = _github_login_for(workspace_id, host, user_id)
        if login:
            return f"@{login}"
        user = User.objects.filter(pk=user_id).first() if user_id else None
        return f"**{user.display_name}**" if user else None

    return resolve


def _plane_state_value(issue: Issue, mapping: IntegrationRepoProjectMapping) -> str:
    state_map = mapping.state_map or {}
    for reason in ("duplicate", "not_planned", "completed"):
        if state_map.get(reason) and str(issue.state_id) == str(state_map[reason]):
            return f"closed:{reason}"
    group = issue.state.group if issue.state_id else "unstarted"
    if group == "completed":
        return "closed:completed"
    if group == "cancelled":
        return "closed:not_planned"
    return "open"


def plane_snapshot(issue: Issue, mapping: IntegrationRepoProjectMapping, host: str) -> Dict[str, Any]:
    fmap = field_map(mapping)
    labels = sorted(
        {
            label.name
            for label in Label.objects.filter(label_issue__issue=issue, label_issue__deleted_at__isnull=True)
            if not _excluded_label(label.name)
        },
        key=str.lower,
    )
    assignee_ids = IssueAssignee.objects.filter(issue=issue).values_list("assignee_id", flat=True)
    assignees = sorted(
        login for login in (_github_login_for(issue.workspace_id, host, uid) for uid in assignee_ids) if login
    )
    milestone = None
    if fmap["milestone"] == "module":
        module_issue = ModuleIssue.objects.filter(issue=issue).select_related("module").order_by("created_at").first()
        milestone = module_issue.module.name if module_issue else None
    elif fmap["milestone"] == "cycle":
        cycle_issue = CycleIssue.objects.filter(issue=issue).select_related("cycle").first()
        milestone = cycle_issue.cycle.name if cycle_issue else None
    return {
        "title": issue.name,
        "body": {"html_hash": html_hash(issue.description_html)},
        "state": _plane_state_value(issue, mapping),
        "labels": labels,
        "assignees": assignees,
        "priority": issue.priority if issue.priority in PRIORITIES else None,
        "milestone": milestone,
        "parent": str(issue.parent_id) if issue.parent_id else None,
    }


# --- helpers -----------------------------------------------------------------------------


def sync_link(issue) -> Optional[WorkItemExternalLink]:
    return (
        WorkItemExternalLink.objects.filter(issue=issue, link_type=LinkType.SYNCED, entity__kind=EntityKind.ISSUE)
        .select_related("entity__repository__installation")
        .first()
    )


def record_for(entity: ExternalEntity, issue: Issue) -> SyncRecord:
    record, _ = SyncRecord.objects.get_or_create(
        entity=entity, issue=issue, comment=None, defaults={"workspace_id": issue.workspace_id}
    )
    return record


def mapping_for(repository, project_id=None, directions=INBOUND) -> Optional[IntegrationRepoProjectMapping]:
    mappings = IntegrationRepoProjectMapping.objects.filter(
        repository=repository, issue_sync_direction__in=directions
    ).select_related("project", "repository__installation")
    if project_id:
        mappings = mappings.filter(project_id=project_id)
    return mappings.order_by("created_at").first()


def _client_for(repository) -> GitHubClient:
    return GitHubClient.for_installation(repository.installation)


def upsert_issue_entity(repository, gh_issue: Dict[str, Any]) -> ExternalEntity:
    state = "closed" if gh_issue.get("state") == "closed" else "open"
    entity, _ = ExternalEntity.objects.update_or_create(
        provider=repository.installation.provider,
        repository=repository,
        kind=EntityKind.ISSUE,
        external_id=str(gh_issue.get("node_id") or gh_issue["id"]),
        defaults={
            "workspace_id": repository.workspace_id,
            "number": gh_issue["number"],
            "title": gh_issue.get("title") or "",
            "url": gh_issue.get("html_url")
            or issue_url_for(
                repository.installation.host,
                repository.full_name,
                gh_issue["number"],
                web_base_url=repository.installation.resolved_web_base_url,
            ),
            "state": state,
            "author_login": (gh_issue.get("user") or {}).get("login", ""),
            "external_updated_at": parse_datetime(gh_issue["updated_at"]) if gh_issue.get("updated_at") else None,
            "data": {
                "id": gh_issue["id"],
                "state_reason": gh_issue.get("state_reason"),
                "labels": [label.get("name") for label in gh_issue.get("labels") or [] if isinstance(label, dict)],
            },
        },
    )
    return entity


# --- applying GitHub values to Plane --------------------------------------------------------


def _state_for(mapping, value: str) -> Optional[State]:
    project = mapping.project
    state_map = mapping.state_map or {}
    if value == "open":
        state_id = state_map.get("open")
        return (
            State.objects.filter(pk=state_id, project=project).first() if state_id else project_default_state(project)
        )
    reason = value.split(":", 1)[1] if ":" in value else "completed"
    state_id = state_map.get(reason) or (state_map.get("completed") if reason == "completed" else None)
    if state_id:
        return State.objects.filter(pk=state_id, project=project).first()
    group = "cancelled" if reason in ("not_planned", "duplicate") else "completed"
    return State.objects.filter(project=project, group=group).order_by("sequence").first()


def project_default_state(project) -> Optional[State]:
    return (
        State.objects.filter(project=project, default=True).first()
        or State.objects.filter(project=project, group__in=["unstarted", "backlog"]).order_by("sequence").first()
    )


def _ensure_labels(project, names: List[str], colors: Dict[str, str]) -> List[Label]:
    labels = []
    for name in names:
        label = Label.objects.filter(project=project, name__iexact=name).first()
        if label is None:
            label = Label.objects.create(
                project=project,
                workspace_id=project.workspace_id,
                name=name,
                color=f"#{colors.get(name, '858e96')}",
                external_source="github",
            )
        labels.append(label)
    return labels


def _set_labels(issue: Issue, labels: List[Label]) -> None:
    keep = {label.id for label in labels}
    existing = IssueLabel.objects.filter(issue=issue).select_related("label")
    for issue_label in existing:
        if issue_label.label_id not in keep and not _excluded_label(issue_label.label.name):
            issue_label.delete(soft=False)
    present = {issue_label.label_id for issue_label in existing}
    for label in labels:
        if label.id not in present:
            IssueLabel.objects.create(
                issue=issue, label=label, project_id=issue.project_id, workspace_id=issue.workspace_id
            )


def _set_assignees(issue: Issue, users: List[User]) -> None:
    keep = {user.id for user in users}
    for row in IssueAssignee.objects.filter(issue=issue):
        if row.assignee_id not in keep:
            row.delete(soft=False)
    present = set(IssueAssignee.objects.filter(issue=issue).values_list("assignee_id", flat=True))
    for user in users:
        if user.id not in present:
            IssueAssignee.objects.create(
                issue=issue, assignee=user, project_id=issue.project_id, workspace_id=issue.workspace_id
            )


def _set_milestone(issue: Issue, mapping, title: Optional[str]) -> None:
    mode = field_map(mapping)["milestone"]
    if mode == "module":
        ModuleIssue.objects.filter(issue=issue).delete(soft=False)
        if title:
            module = Module.objects.filter(project=issue.project, name__iexact=title).first()
            if module is None:
                module = Module.objects.create(project=issue.project, workspace_id=issue.workspace_id, name=title)
            ModuleIssue.objects.create(
                module=module, issue=issue, project_id=issue.project_id, workspace_id=issue.workspace_id
            )
    elif mode == "cycle":
        cycle = Cycle.objects.filter(project=issue.project, name__iexact=title).first() if title else None
        CycleIssue.objects.filter(issue=issue).delete(soft=False)
        if cycle is not None:
            CycleIssue.objects.create(
                cycle=cycle, issue=issue, project_id=issue.project_id, workspace_id=issue.workspace_id
            )


def apply_to_plane(issue: Issue, mapping, fields: Dict[str, Any], gh_issue: Dict[str, Any], client) -> None:
    fmap = field_map(mapping)
    installation = mapping.repository.installation
    update_fields = []
    if "title" in fields:
        issue.name = fields["title"][:255] or issue.name
        update_fields.append("name")
    if "body" in fields:
        issue.description_html = markdown_to_html(
            client,
            fields["body"]["md"],
            mapping.repository.full_name,
            resolve_login=login_resolver(issue.workspace_id, installation),
        )
        update_fields += ["description_html", "description_stripped"]
    if "state" in fields:
        state = _state_for(mapping, fields["state"])
        if state is not None:
            issue.state = state
            update_fields.append("state")
    if "priority" in fields and fmap["priority"]:
        issue.priority = fields["priority"] or "none"
        update_fields.append("priority")
    if update_fields:
        issue.save(update_fields=[*set(update_fields), "updated_at"])
    if "labels" in fields and fmap["labels"]:
        colors = {
            label["name"]: label.get("color", "858e96")
            for label in gh_issue.get("labels") or []
            if isinstance(label, dict)
        }
        _set_labels(issue, _ensure_labels(issue.project, fields["labels"], colors))
    if "assignees" in fields and fmap["assignees"]:
        users = []
        for assignee in gh_issue.get("assignees") or []:
            user = find_plane_user(
                issue.workspace_id,
                provider=installation.provider,
                host=installation.host,
                external_user_id=assignee.get("id"),
                login=assignee.get("login"),
            )
            if user is not None:
                users.append(user)
        _set_assignees(issue, users)
    if "milestone" in fields and fmap["milestone"] in ("module", "cycle"):
        _set_milestone(issue, mapping, fields["milestone"])


# --- inbound ------------------------------------------------------------------------------------


def should_import(mapping, gh_issue: Dict[str, Any]) -> bool:
    if mapping.issue_sync_trigger == SyncTrigger.ALL:
        return True
    names = {label.get("name", "").lower() for label in gh_issue.get("labels") or [] if isinstance(label, dict)}
    return PLANE_TRIGGER_LABEL in names


def create_from_github(mapping, entity: ExternalEntity, gh_issue: Dict[str, Any], client) -> Issue:
    installation = mapping.repository.installation
    project = mapping.project
    ensure_bot_project_member(project, installation.bot_user)
    snapshot = github_snapshot(gh_issue)
    with transaction.atomic():
        issue = Issue(
            name=snapshot["title"][:255] or f"GitHub issue #{gh_issue['number']}",
            project=project,
            workspace_id=project.workspace_id,
            state=_state_for(mapping, snapshot["state"]),
            external_source="github",
            external_id=str(gh_issue["id"]),
        )
        issue.save(created_by_id=installation.bot_user_id)
        WorkItemExternalLink.objects.create(
            issue=issue, entity=entity, link_type=LinkType.SYNCED, source=LinkSource.SYNC
        )
        fields = {key: snapshot[key] for key in FIELDS if key != "parent"}
        apply_to_plane(issue, mapping, fields, gh_issue, client)
        issue.refresh_from_db()
        record = record_for(entity, issue)
        _store_snapshot(record, issue, mapping, snapshot, SyncOrigin.EXTERNAL)
    return issue


def _store_snapshot(
    record: SyncRecord, issue: Issue, mapping, github_values: Dict[str, Any], origin: str, body_synced: bool = True
) -> None:
    """Save the agreed state: GitHub's values plus the hash of Plane's HTML.

    body_synced=False keeps the previously agreed body, so a Plane-side description edit that hasn't been
    sent yet is still seen as a change by the next outbound sync."""
    plane_values = plane_snapshot(issue, mapping, mapping.repository.installation.host)
    agreed = {**github_values}
    if body_synced or not (record.snapshot or {}).get("body"):
        agreed["body"] = {"md": github_values["body"].get("md", ""), "html_hash": plane_values["body"]["html_hash"]}
    else:
        agreed["body"] = record.snapshot["body"]
    agreed["parent"] = plane_values["parent"]
    record.snapshot = agreed
    record.last_synced_at = timezone.now()
    record.last_origin = origin
    record.last_error = ""
    record.save(update_fields=["snapshot", "last_synced_at", "last_origin", "last_error", "updated_at"])


def changed_fields(current: Dict[str, Any], agreed: Dict[str, Any], side: str) -> Dict[str, Any]:
    changes = {}
    for key in FIELDS:
        if key == "body":
            mine = current["body"].get("md" if side == "github" else "html_hash")
            theirs = (agreed.get("body") or {}).get("md" if side == "github" else "html_hash")
            if mine != theirs:
                changes[key] = current[key]
        elif key == "parent":
            continue  # handled by sub-issue sync
        elif current.get(key) != agreed.get(key):
            changes[key] = current[key]
    return changes


def sync_inbound(mapping, entity: ExternalEntity, gh_issue: Dict[str, Any], client) -> Tuple[Optional[Issue], Dict]:
    """GitHub -> Plane for one issue. Creates the work item when the mapping says so."""
    link = (
        WorkItemExternalLink.objects.filter(entity=entity, link_type=LinkType.SYNCED)
        .select_related("issue__project", "issue__state")
        .first()
    )
    if link is None:
        if not should_import(mapping, gh_issue):
            return None, {}
        return create_from_github(mapping, entity, gh_issue, client), {"created": True}
    if link.is_skipped or link.issue.deleted_at is not None:
        return None, {}

    issue = link.issue
    record = record_for(entity, issue)
    github_now = github_snapshot(gh_issue)
    agreed = record.snapshot or {}
    github_changes = changed_fields(github_now, agreed, "github")
    if not github_changes:
        return issue, {}
    plane_now = plane_snapshot(issue, mapping, mapping.repository.installation.host)
    plane_changes = changed_fields(plane_now, agreed, "plane")
    gh_updated = parse_datetime(gh_issue["updated_at"]) if gh_issue.get("updated_at") else timezone.now()
    for key in list(github_changes):
        # Both sides changed it: the later edit wins; Plane's newer edit goes out with the next outbound sync.
        if key in plane_changes and issue.updated_at and issue.updated_at > gh_updated:
            github_changes.pop(key)
    with transaction.atomic():
        if github_changes:
            apply_to_plane(issue, mapping, github_changes, gh_issue, client)
            issue.refresh_from_db()
        merged = {**agreed, **{key: github_now[key] for key in github_changes}}
        for key in FIELDS:
            merged.setdefault(key, github_now[key])
        merged["body"] = github_now["body"]
        _store_snapshot(record, issue, mapping, merged, SyncOrigin.EXTERNAL, body_synced="body" in github_changes)
    return issue, github_changes


# --- outbound ----------------------------------------------------------------------------------


def _ensure_github_labels(client, repo: str, names: List[str], project) -> None:
    existing = {label["name"].lower() for label in client.paginate(f"/repos/{repo}/labels")}
    for name in names:
        if name.lower() in existing:
            continue
        plane_label = Label.objects.filter(project=project, name__iexact=name).first()
        color = (plane_label.color if plane_label and plane_label.color else "#858e96").lstrip("#")[:6] or "858e96"
        client.post(f"/repos/{repo}/labels", json={"name": name, "color": color})


def _milestone_number(client, repo: str, title: Optional[str]) -> Optional[int]:
    if not title:
        return None
    for milestone in client.paginate(f"/repos/{repo}/milestones", params={"state": "all"}):
        if milestone["title"].lower() == title.lower():
            return milestone["number"]
    return client.post(f"/repos/{repo}/milestones", json={"title": title})["number"]


def github_payload(changes: Dict[str, Any], issue: Issue, mapping, client, current_github: Dict[str, Any]) -> Dict:
    fmap = field_map(mapping)
    repo = mapping.repository.full_name
    payload: Dict[str, Any] = {}
    if "title" in changes:
        payload["title"] = changes["title"]
    if "body" in changes:
        payload["body"] = html_to_markdown(
            issue.description_html, user_resolver(issue.workspace_id, mapping.repository.installation.host)
        )
    if "state" in changes:
        value = changes["state"]
        if value == "open":
            payload["state"] = "open"
        else:
            payload["state"] = "closed"
            payload["state_reason"] = value.split(":", 1)[1]
    label_change = ("labels" in changes and fmap["labels"]) or ("priority" in changes and fmap["priority"])
    if label_change:
        current_labels = current_github.get("labels_raw", [])
        keep = [name for name in current_labels if name.lower() in (PLANE_TRIGGER_LABEL, GITHUB_TRIGGER_LABEL)]
        labels = (
            changes.get("labels", current_github.get("labels", []))
            if fmap["labels"]
            else [name for name in current_labels if not name.lower().startswith(PRIORITY_PREFIX) and name not in keep]
        )
        priority = changes["priority"] if "priority" in changes else current_github.get("priority")
        wanted = list(
            dict.fromkeys(
                [*labels, *keep, *([f"{PRIORITY_PREFIX}{priority}"] if priority and fmap["priority"] else [])]
            )
        )
        _ensure_github_labels(client, repo, wanted, issue.project)
        payload["labels"] = wanted
    if "assignees" in changes and fmap["assignees"]:
        # People Plane can't represent (no mapping) stay assigned on GitHub.
        installation = mapping.repository.installation
        unmapped = [
            login
            for login in current_github.get("assignees", [])
            if find_plane_user(issue.workspace_id, provider=installation.provider, host=installation.host, login=login)
            is None
        ]
        payload["assignees"] = sorted(set(changes["assignees"]) | set(unmapped))
    if "milestone" in changes and fmap["milestone"] in ("module", "cycle"):
        payload["milestone"] = _milestone_number(client, repo, changes["milestone"])
    return payload


def create_on_github(issue: Issue, mapping, client=None) -> ExternalEntity:
    client = client or _client_for(mapping.repository)
    repo = mapping.repository.full_name
    plane_now = plane_snapshot(issue, mapping, mapping.repository.installation.host)
    changes = {key: plane_now[key] for key in FIELDS if key != "parent"}
    payload = github_payload(changes, issue, mapping, client, {"labels": [], "labels_raw": [], "assignees": []})
    state = payload.pop("state", "open")
    state_reason = payload.pop("state_reason", None)
    gh_issue = client.post(f"/repos/{repo}/issues", json={"title": issue.name, **payload})
    if state == "closed":
        gh_issue = client.patch(
            f"/repos/{repo}/issues/{gh_issue['number']}", json={"state": "closed", "state_reason": state_reason}
        )
    entity = upsert_issue_entity(mapping.repository, gh_issue)
    with transaction.atomic():
        WorkItemExternalLink.objects.get_or_create(
            issue=issue, entity=entity, defaults={"link_type": LinkType.SYNCED, "source": LinkSource.SYNC}
        )
        _store_snapshot(record_for(entity, issue), issue, mapping, github_snapshot(gh_issue), SyncOrigin.PLANE)
    return entity


def sync_outbound(issue: Issue, client=None) -> Dict[str, Any]:
    """Plane -> GitHub for one work item (create or update)."""
    link = sync_link(issue)
    if link is not None and link.is_skipped:
        return {}
    if link is None:
        mapping = (
            IntegrationRepoProjectMapping.objects.filter(project_id=issue.project_id, issue_sync_direction__in=OUTBOUND)
            .select_related("repository__installation", "project")
            .order_by("created_at")
            .first()
        )
        if mapping is None or mapping.repository.removed_at is not None:
            return {}
        if (
            mapping.issue_sync_trigger == SyncTrigger.LABEL
            and not Label.objects.filter(
                label_issue__issue=issue, label_issue__deleted_at__isnull=True, name__iexact=GITHUB_TRIGGER_LABEL
            ).exists()
        ):
            return {}
        if (issue.external_source or "") == "github":
            return {}  # came from GitHub but its link was removed: don't push it back as a new issue
        create_on_github(issue, mapping, client)
        return {"created": True}

    entity = link.entity
    mapping = mapping_for(entity.repository, issue.project_id, directions=OUTBOUND)
    if mapping is None:
        return {}
    record = record_for(entity, issue)
    agreed = record.snapshot or {}
    plane_now = plane_snapshot(issue, mapping, entity.repository.installation.host)
    changes = changed_fields(plane_now, agreed, "plane")
    parent_changed = field_map(mapping)["parent"] and plane_now["parent"] != agreed.get("parent")
    if not changes and not parent_changed:
        return {}
    client = client or _client_for(entity.repository)
    if parent_changed:
        sync_parent_outbound(client, issue, entity, agreed.get("parent"))
        record.snapshot = {**agreed, "parent": plane_now["parent"]}
        record.save(update_fields=["snapshot", "updated_at"])
        agreed = record.snapshot
        if not changes:
            return {"parent": plane_now["parent"]}
    repo = entity.repository.full_name
    current = {
        "labels": agreed.get("labels", []),
        "labels_raw": entity.data.get("labels", []),
        "assignees": agreed.get("assignees", []),
        "priority": agreed.get("priority"),
    }
    payload = github_payload(changes, issue, mapping, client, current)
    if not payload:
        return {}
    gh_issue = client.patch(f"/repos/{repo}/issues/{entity.number}", json=payload)
    upsert_issue_entity(entity.repository, gh_issue)
    github_now = github_snapshot(gh_issue)
    _store_snapshot(record, issue, mapping, github_now, SyncOrigin.PLANE)
    return changes


def _synced_entity(issue_id) -> Optional[ExternalEntity]:
    link = (
        WorkItemExternalLink.objects.filter(
            issue_id=issue_id, link_type=LinkType.SYNCED, is_skipped=False, entity__kind=EntityKind.ISSUE
        )
        .select_related("entity__repository")
        .first()
    )
    return link.entity if link else None


def sync_parent_outbound(client, issue: Issue, entity: ExternalEntity, old_parent_id: Optional[str]) -> None:
    """Mirror a Plane parent change as GitHub sub-issues (both items must be synced issues)."""
    child_id = entity.data.get("id")
    if not child_id:
        return
    if old_parent_id:
        old_parent = _synced_entity(old_parent_id)
        if old_parent is not None:
            client.request(
                "DELETE",
                f"/repos/{old_parent.repository.full_name}/issues/{old_parent.number}/sub_issue",
                json={"sub_issue_id": child_id},
            )
    if issue.parent_id:
        new_parent = _synced_entity(issue.parent_id)
        if new_parent is not None:
            client.post(
                f"/repos/{new_parent.repository.full_name}/issues/{new_parent.number}/sub_issues",
                json={"sub_issue_id": child_id},
            )


def record_error(issue_id, error: str) -> None:
    SyncRecord.objects.filter(issue_id=issue_id, comment__isnull=True).update(last_error=error[:2000])
