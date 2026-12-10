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
from typing import Iterable, List, Optional, Set

from django.db import transaction

from plane.integrations.activity import record_integration_activity
from plane.integrations.constants import EntityKind, LinkSource, LinkType
from plane.integrations.linking.parser import ParseResult, ReferenceParser
from plane.integrations.models import ExternalEntity, WorkItemExternalLink
from plane.integrations.outgoing import PR_LINKED, PR_UNLINKED, emit_pull_request_event
from plane.integrations.preferences import get_settings
from plane.integrations.workitems import assign_if_unassigned, resolve_work_items, work_item_key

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


def reconcile_links(
    entity: ExternalEntity,
    result: ParseResult,
    *,
    sources: Iterable[str],
    actor,
    author=None,
) -> LinkChanges:
    """Make `entity`'s text-derived links match `result`."""
    sources: Set[str] = set(sources)
    workspace_id = entity.workspace_id
    desired = result.by_key()
    issues = resolve_work_items(workspace_id, set(desired) | result.skipped)
    changes = LinkChanges()
    auto_assign = get_settings(workspace_id)["auto_assign_author"]

    with transaction.atomic():
        existing = {
            work_item_key(link.issue): link
            for link in WorkItemExternalLink.objects.select_for_update()
            .filter(entity=entity)
            .select_related("issue__project", "issue__workspace")
        }

        # Skipped in the text: switch the link off (and keep it off).
        for key in result.skipped:
            issue = issues.get(key)
            if issue is None:
                continue
            link = existing.get(key)
            if link is None:
                WorkItemExternalLink.objects.create(
                    issue=issue,
                    entity=entity,
                    link_type=LinkType.RELATES,
                    source=LinkSource.BODY,
                    is_skipped=True,
                    metadata={"skip_reason": SKIP_TEXT},
                )
            elif not link.is_skipped:
                link.is_skipped = True
                link.metadata = {**link.metadata, "skip_reason": SKIP_TEXT}
                link.save(update_fields=["is_skipped", "metadata", "updated_at"])
                changes.removed.append(link)

        for key, ref in desired.items():
            issue = issues.get(key)
            if issue is None:
                continue
            link = existing.get(key)
            if link is None:
                link = WorkItemExternalLink.objects.create(
                    issue=issue, entity=entity, link_type=ref.link_type, source=ref.source
                )
                changes.created.append(link)
                continue
            if link.is_skipped:
                # A text skip ends when the text stops saying skip; a manual unlink stays.
                if link.metadata.get("skip_reason") != SKIP_TEXT:
                    continue
                link.is_skipped = False
                link.metadata = {key_: v for key_, v in link.metadata.items() if key_ != "skip_reason"}
                link.link_type, link.source = ref.link_type, ref.source
                link.save(update_fields=["is_skipped", "metadata", "link_type", "source", "updated_at"])
                changes.created.append(link)
                continue
            if link.source == LinkSource.MANUAL:
                continue
            if (link.link_type, link.source) != (ref.link_type, ref.source):
                link.link_type, link.source = ref.link_type, ref.source
                link.save(update_fields=["link_type", "source", "updated_at"])
                changes.updated.append(link)

        # Text no longer mentions it: unlink (text-derived links only).
        for key, link in existing.items():
            if key in desired or key in result.skipped or link.is_skipped:
                continue
            if link.source not in sources:
                continue
            link.delete()
            changes.removed.append(link)

    for link in changes.created:
        _activity(link.issue, "linked", entity, actor, link.link_type, link=link)
        if auto_assign and author is not None:
            assign_if_unassigned(link.issue, author, actor)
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
