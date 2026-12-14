# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Parse the ways an agent may name a work item. Pure Python (no Django), so the stdio MCP server can use it.

Accepted forms:
    MCORE-61, mcore-61                                   an identifier (case-insensitive)
    https://<host>/<slug>/browse/MCORE-61/               a work item URL
    https://<host>/<slug>/projects/<uuid>/issues/<uuid>  a project work item URL (also /work-items/)
    3f2c...-...                                          a work item UUID
"""

import re
import urllib.parse
from dataclasses import dataclass
from typing import Optional

IDENTIFIER_RE = re.compile(r"^(?P<key>[A-Za-z][A-Za-z0-9]{0,11})-(?P<number>\d{1,9})$")
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{12}$")
_BROWSE_RE = re.compile(r"^/(?P<slug>[^/]+)/browse/(?P<ident>[^/]+)/?$")
_PROJECT_ITEM_RE = re.compile(
    r"^/(?P<slug>[^/]+)/projects/(?P<project>[0-9a-fA-F-]{32,36})/(?:issues|work-items)/(?P<item>[0-9a-fA-F-]{32,36})/?$"
)


@dataclass(frozen=True)
class WorkItemRef:
    raw: str
    identifier: Optional[str] = None  # "MCORE-61", upper case
    work_item_id: Optional[str] = None  # UUID
    project_id: Optional[str] = None  # UUID, from a project URL
    workspace_slug: Optional[str] = None  # from a URL

    @property
    def key(self) -> Optional[str]:
        return self.identifier

    @property
    def path_segment(self) -> str:
        """How to address the item in /work-items/<…>/ REST routes."""
        return self.identifier or self.work_item_id or self.raw


def normalize_identifier(value: str) -> Optional[str]:
    match = IDENTIFIER_RE.match((value or "").strip())
    if not match:
        return None
    return f"{match.group('key').upper()}-{int(match.group('number'))}"


def parse_work_item_ref(value: str) -> Optional[WorkItemRef]:
    """A WorkItemRef for an identifier, URL or UUID, or None when `value` is none of those."""
    raw = (value or "").strip()
    if not raw:
        return None
    identifier = normalize_identifier(raw)
    if identifier:
        return WorkItemRef(raw=raw, identifier=identifier)
    if UUID_RE.match(raw):
        return WorkItemRef(raw=raw, work_item_id=raw.lower())
    if raw.lower().startswith(("http://", "https://")):
        path = urllib.parse.unquote(urllib.parse.urlsplit(raw).path or "")
        match = _BROWSE_RE.match(path)
        if match:
            identifier = normalize_identifier(match.group("ident"))
            if identifier:
                return WorkItemRef(raw=raw, identifier=identifier, workspace_slug=match.group("slug"))
            return None
        match = _PROJECT_ITEM_RE.match(path)
        if match and UUID_RE.match(match.group("item")) and UUID_RE.match(match.group("project")):
            return WorkItemRef(
                raw=raw,
                work_item_id=match.group("item").lower(),
                project_id=match.group("project").lower(),
                workspace_slug=match.group("slug"),
            )
    return None
