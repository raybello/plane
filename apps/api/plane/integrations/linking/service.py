# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Keep work item links in step with what a PR, branch or commit says.

Links found from text (branch/title/body/commit) are recomputed on every
event: new references are linked, dropped ones unlinked, and `skip KEY-1`
keeps a row with is_skipped=True so the link stays off. Manual links and
manual unlinks (made in Plane) are never overridden by text.
"""

from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple

from django.db import transaction

from plane.integrations.activity import record_integration_activity
from plane.integrations.agents.attribution import actor_for, assign_on_link
from plane.integrations.constants import EntityKind, LinkSource, LinkType
from plane.integrations.linking.parser import ParseResult, Reference, ReferenceParser
from plane.integrations.models import ExternalEntity, WorkItemExternalLink
from plane.integrations.outgoing import PR_LINKED, PR_UNLINKED, emit_pull_request_event
from plane.integrations.preferences import get_settings
from plane.integrations.workitems import resolve_work_items, work_item_key

SKIP_TEXT = "text"
SKIP_MANUAL = "manual"

KIND_LABEL = {
    EntityKind.PULL_REQUEST: "pull request",
    EntityKind.BRANCH: "branch",
    EntityKind.COMMIT: "commit",
    EntityKind.ISSUE: "GitHub issue",
}


@dataclass
class LinkChanges:
    created: List[WorkItemExternalLink] = field(default_factory=list)
    removed: List[WorkItemExternalLink] = field(default_factory=list)
    updated: List[WorkItemExternalLink] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.created or self.removed or self.updated)


def parser_for(workspace) -> ReferenceParser:
    from plane.db.models import Project

    identifiers = Project.objects.filter(workspace=workspace).values_list("identifier", flat=True)
    return ReferenceParser(identifiers, mode=get_settings(workspace.id)["magic_word_mode"])


def entity_label(entity: ExternalEntity) -> str:
    kind = KIND_LABEL.get(entity.kind, entity.kind)
    if entity.kind in (EntityKind.PULL_REQUEST, EntityKind.ISSUE) and entity.number:
        return f"{kind} #{entity.number}"
    if entity.kind == EntityKind.COMMIT:
        return f"{kind} {entity.external_id[:7]}"
    return f"{kind} {entity.external_id}"


def _activity(issue, verb: str, entity: ExternalEntity, actor, link_type: Optional[str] = None, link=None):
    text = f"{verb} {entity_label(entity)}"
    if entity.repository_id:
        text += f" in {entity.repository.full_name}"
    if link_type and verb == "linked" and link_type != LinkType.CONTRIBUTES:
        text += f" ({link_type})"
    record_integration_activity(
        issue,
        verb=verb,
        comment=text,
        actor=actor,
        new_value=entity.url if verb == "linked" else None,
        old_value=entity.url if verb != "linked" else None,
        new_identifier=entity.id,
    )
    emit_pull_request_event(
        PR_LINKED if verb == "linked" else PR_UNLINKED,
        entity,
        issue,
        actor=actor,
        link=link,
        new_value=entity.url if verb == "linked" else None,
        old_value=entity.url if verb != "linked" else None,
    )


@dataclass
class LinkPlan:
    """What reconciling a parse result against an entity's current links would do (no writes).

    `reconcile_links` applies a plan; `agents.preview` reports one, so both share these rules.
    """

    create: List[Tuple[object, Reference]] = field(default_factory=list)  # (issue, ref): new link
    enable: List[Tuple[WorkItemExternalLink, Reference]] = field(default_factory=list)  # text skip lifted
    update: List[Tuple[WorkItemExternalLink, Reference]] = field(default_factory=list)  # type/source changed
    keep: List[Tuple[WorkItemExternalLink, Reference]] = field(default_factory=list)  # already as desired
    manual: List[Tuple[WorkItemExternalLink, Reference]] = field(default_factory=list)  # manual link wins
    blocked: List[Tuple[WorkItemExternalLink, Reference]] = field(default_factory=list)  # manually unlinked
    skip_new: List[object] = field(default_factory=list)  # issue: new skipped row
    skip_existing: List[WorkItemExternalLink] = field(default_factory=list)  # active link switched off
    remove: List[WorkItemExternalLink] = field(default_factory=list)  # text stopped mentioning it
    missing: List[Reference] = field(default_factory=list)  # referenced, but no such live work item
    missing_skips: List[str] = field(default_factory=list)


def plan_links(
    result: ParseResult,
    *,
    issues: Dict[str, object],
    existing: Dict[str, WorkItemExternalLink],
    sources: Iterable[str],
) -> LinkPlan:
    """Decide how `existing` links (by "KEY-1") must change to match `result`. Pure: no queries, no writes."""
    sources = set(sources)
    desired = result.by_key()
    plan = LinkPlan()

    for key in sorted(result.skipped):
        issue = issues.get(key)
        if issue is None:
            plan.missing_skips.append(key)
            continue
        link = existing.get(key)
        if link is None:
            plan.skip_new.append(issue)
        elif not link.is_skipped:
            plan.skip_existing.append(link)

    for key, ref in desired.items():
        issue = issues.get(key)
        if issue is None:
            plan.missing.append(ref)
            continue
        link = existing.get(key)
        if link is None:
            plan.create.append((issue, ref))
        elif link.is_skipped:
            # A text skip ends when the text stops saying skip; a manual unlink stays.
            if (link.metadata or {}).get("skip_reason") == SKIP_TEXT:
                plan.enable.append((link, ref))
            else:
                plan.blocked.append((link, ref))
        elif link.source == LinkSource.MANUAL:
            plan.manual.append((link, ref))
        elif (link.link_type, link.source) != (ref.link_type, ref.source):
            plan.update.append((link, ref))
        else:
            plan.keep.append((link, ref))

    # Text no longer mentions it: unlink (text-derived links only).
    for key, link in existing.items():
        if key in desired or key in result.skipped or link.is_skipped:
            continue
        if link.source not in sources:
            continue
        plan.remove.append(link)
    return plan


def existing_links(entity: Optional[ExternalEntity], *, lock: bool = False) -> Dict[str, WorkItemExternalLink]:
    if entity is None or entity.pk is None:
        return {}
    queryset = WorkItemExternalLink.objects.filter(entity=entity).select_related("issue__project", "issue__workspace")
    if lock:
        queryset = queryset.select_for_update()
    return {work_item_key(link.issue): link for link in queryset}


def reconcile_links(
    entity: ExternalEntity,
    result: ParseResult,
    *,
    sources: Iterable[str],
    actor,
    author=None,
) -> LinkChanges:
    """Make `entity`'s text-derived links match `result`.

    For an entity attributed to an agent (agents/attribution.py) the changes are recorded as the agent's
    bot user, and auto-assign picks the person who dispatched the agent instead of the author."""
    workspace_id = entity.workspace_id
    actor = actor_for(entity, actor)
    issues = resolve_work_items(workspace_id, set(result.by_key()) | result.skipped)
    changes = LinkChanges()
    auto_assign = get_settings(workspace_id)["auto_assign_author"]

    with transaction.atomic():
        plan = plan_links(result, issues=issues, existing=existing_links(entity, lock=True), sources=sources)

        # Skipped in the text: switch the link off (and keep it off).
        for issue in plan.skip_new:
            WorkItemExternalLink.objects.create(
                issue=issue,
                entity=entity,
                link_type=LinkType.RELATES,
                source=LinkSource.BODY,
                is_skipped=True,
                metadata={"skip_reason": SKIP_TEXT},
            )
        for link in plan.skip_existing:
            link.is_skipped = True
            link.metadata = {**link.metadata, "skip_reason": SKIP_TEXT}
            link.save(update_fields=["is_skipped", "metadata", "updated_at"])
            changes.removed.append(link)

        for issue, ref in plan.create:
            link = WorkItemExternalLink.objects.create(
                issue=issue, entity=entity, link_type=ref.link_type, source=ref.source
            )
            changes.created.append(link)
        for link, ref in plan.enable:
            link.is_skipped = False
            link.metadata = {key_: v for key_, v in link.metadata.items() if key_ != "skip_reason"}
            link.link_type, link.source = ref.link_type, ref.source
            link.save(update_fields=["is_skipped", "metadata", "link_type", "source", "updated_at"])
            changes.created.append(link)
        for link, ref in plan.update:
            link.link_type, link.source = ref.link_type, ref.source
            link.save(update_fields=["link_type", "source", "updated_at"])
            changes.updated.append(link)

        for link in plan.remove:
            link.delete()
            changes.removed.append(link)

    for link in changes.created:
        _activity(link.issue, "linked", entity, actor, link.link_type, link=link)
        assign_on_link(link.issue, entity, author, actor, enabled=auto_assign)
    for link in changes.removed:
        _activity(link.issue, "unlinked", entity, actor, link=link)
    return changes


def link_manually(entity: ExternalEntity, issue, link_type: str, actor) -> WorkItemExternalLink:
    with transaction.atomic():
        link, created = WorkItemExternalLink.objects.get_or_create(
            issue=issue, entity=entity, defaults={"link_type": link_type, "source": LinkSource.MANUAL}
        )
        if not created:
            link.link_type = link_type
            link.source = LinkSource.MANUAL
            link.is_skipped = False
            link.metadata = {key: v for key, v in link.metadata.items() if key != "skip_reason"}
            link.save()
    _activity(issue, "linked", entity, actor, link_type, link=link)
    return link


def unlink_manually(link: WorkItemExternalLink, actor) -> None:
    link.is_skipped = True
    link.metadata = {**link.metadata, "skip_reason": SKIP_MANUAL}
    link.save(update_fields=["is_skipped", "metadata", "updated_at"])
    _activity(link.issue, "unlinked", link.entity, actor, link=link)


def active_links(entity: ExternalEntity):
    return (
        WorkItemExternalLink.objects.filter(entity=entity, is_skipped=False, issue__deleted_at__isnull=True)
        .select_related("issue__project", "issue__workspace", "issue__state")
        .order_by("created_at")
    )
