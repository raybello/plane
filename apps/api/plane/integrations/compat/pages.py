# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Project pages for the MCP `page` tool, on CE's Page / ProjectPage with CE's page rules.

- `…/projects/<project_id>/pages/`: list (paginated, every page of the project the caller can see:
  public pages and their own private ones) and create.
- `…/pages/<page_id>/`: retrieve, update (name, description_html, access, color, is_locked; locked or
  archived pages are refused, only the owner changes access) and delete (archived pages only; owner or
  project admin).
- `…/pages/<page_id>/archive/`: POST archives the page and its descendants, DELETE restores it (owner or
  project admin).

A name or description update is made through the live server as an edit of the page's editor document (see
`_edit_editor_document`), never by replacing or clearing that document: every browser that opened the page keeps
a copy and merges it back, so a rebuilt document brings the old text back next to the new. When the live server
can't make the edit, the update is refused and nothing is saved.
Workspace-level pages (the wiki) and page collections are Plane Cloud features: those routes answer 400
saying to pass project_id. CE has no work item <-> page links, so `list_workitem_pages` lists the project's
pages that mention the work item, and attaching or detaching answers 400.
"""

import base64
import logging
from typing import Dict, Optional, Tuple

import requests
from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils.html import strip_tags
from rest_framework import status
from rest_framework.response import Response

from plane.api.views.base import BaseAPIView
from plane.app.permissions import ProjectEntityPermission, ProjectPagePermission
from plane.app.serializers import PageSerializer
from plane.app.views.page.base import unarchive_archive_page_and_descendants
from plane.bgtasks.page_transaction_task import page_transaction
from plane.db.models import Page, PageLog, ProjectMember, UserFavorite
from plane.integrations.compat.work_items import work_items
from plane.utils.content_validator import validate_html_content
from plane.utils.url import normalize_url_path

logger = logging.getLogger("plane.api")

ADMIN = 20
WORKSPACE_PAGES = (
    "Workspace pages (the wiki) and page collections aren't available on Plane Community Edition. "
    "Pages belong to projects here: pass project_id."
)
WORK_ITEM_LINKS = (
    "Plane Community Edition has no work item <-> page links. Mention the work item in the page instead "
    "(it then shows in list_workitem_pages)."
)
UPDATABLE = (
    "name",
    "description_html",
    "access",
    "color",
    "is_locked",
    "logo_props",
    "view_props",
    "external_id",
    "external_source",
)


def _error(message: str, code=status.HTTP_400_BAD_REQUEST) -> Response:
    return Response({"error": message}, status=code)


def _iso(value):
    return value.isoformat() if value else None


def serialize(page: Page) -> Dict:
    return {
        "id": str(page.id),
        "name": page.name,
        "description_stripped": page.description_stripped,
        "description_html": page.description_html,
        "description": page.description_json,
        "created_at": _iso(page.created_at),
        "updated_at": _iso(page.updated_at),
        "owned_by": str(page.owned_by_id),
        "anchor": None,
        "workspace": str(page.workspace_id),
        "projects": [str(project_id) for project_id in page.projects.values_list("id", flat=True)],
        "access": page.access,
        "is_locked": page.is_locked,
        "archived_at": _iso(page.archived_at),
        "parent_id": str(page.parent_id) if page.parent_id else None,
        "color": page.color,
        "logo_props": page.logo_props,
        "external_id": page.external_id,
        "external_source": page.external_source,
        "collection_id": None,
        "page_collection_id": None,
    }


def _visible(request, slug, project_id):
    return (
        Page.objects.filter(
            workspace__slug=slug,
            project_pages__project_id=project_id,
            project_pages__deleted_at__isnull=True,
            projects__archived_at__isnull=True,
        )
        .filter(Q(owned_by=request.user) | Q(access=Page.PUBLIC_ACCESS))
        .distinct()
    )


def _page(request, slug, project_id, page_id):
    return _visible(request, slug, project_id).filter(pk=page_id).first()


def _is_admin(request, project_id) -> bool:
    return ProjectMember.objects.filter(project_id=project_id, member=request.user, role=ADMIN, is_active=True).exists()


def _description_text(html: str):
    return strip_tags(html or "").strip() or None


EDITOR_UNAVAILABLE = (
    "The page wasn't updated: Plane's live editor server couldn't apply the edit. Nothing was saved; retry later."
)


def _edit_editor_document(page: Page, edit: Dict) -> Tuple[Optional[Dict], Optional[str]]:
    """Has the live server apply `edit` (description_html and/or name) to the page's editor document.

    The live server edits the copy open editors share when the page is open, else the stored one sent here, as
    a change on top of the document's history. Returns the resulting document formats, or an error message.
    """
    if not settings.LIVE_URL or not settings.LIVE_SERVER_SECRET_KEY:
        return None, EDITOR_UNAVAILABLE + " (LIVE_BASE_URL and LIVE_SERVER_SECRET_KEY must be set for the API.)"
    binary = bytes(page.description_binary) if page.description_binary else None
    try:
        response = requests.post(
            normalize_url_path(f"{settings.LIVE_URL}/documents/{page.id}/content/"),
            json={
                **edit,
                "description_binary": base64.b64encode(binary).decode() if binary else None,
                "current_html": page.description_html,
                "current_name": page.name,
            },
            headers={"live-server-secret-key": settings.LIVE_SERVER_SECRET_KEY},
            # A rare edit takes the live server well over 15s (one took 28s). Waiting less reported a failure
            # for an edit that was applied; the tunnel in front of the API allows 100s.
            timeout=(5, 60),
        )
    except requests.RequestException as exc:
        logger.warning("live server unreachable for page %s: %s", page.id, exc)
        return None, EDITOR_UNAVAILABLE
    if response.status_code != 200:
        logger.warning("live server refused the edit of page %s: %s %s", page.id, response.status_code, response.text)
        return None, EDITOR_UNAVAILABLE
    return response.json(), None


class ProjectPagesAPIEndpoint(BaseAPIView):
    """GET/POST /api/v1/workspaces/<slug>/projects/<project_id>/pages/"""

    permission_classes = [ProjectPagePermission]

    def get(self, request, slug, project_id):
        queryset = _visible(request, slug, project_id).order_by("-created_at", "id")
        return self.paginate(
            request=request,
            queryset=queryset,
            on_results=lambda pages: [serialize(page) for page in pages],
            default_per_page=100,
        )

    def post(self, request, slug, project_id):
        if request.data.get("collection_id"):
            return _error(WORKSPACE_PAGES)
        name = request.data.get("name")
        if not isinstance(name, str) or not name.strip():
            return _error("name is required.")
        description_html = request.data.get("description_html") or "<p></p>"
        if not isinstance(description_html, str):
            return _error("description_html must be HTML text.")
        parent_id = request.data.get("parent_id")
        if parent_id and _page(request, slug, project_id, parent_id) is None:
            return _error("parent_id isn't a page of this project.", status.HTTP_404_NOT_FOUND)
        access = request.data.get("access", Page.PUBLIC_ACCESS)
        if access not in (Page.PUBLIC_ACCESS, Page.PRIVATE_ACCESS):
            return _error("access must be 0 (public) or 1 (private).")
        data = {"name": name.strip(), "access": access}
        for key in ("color", "logo_props", "view_props"):
            if request.data.get(key) is not None:
                data[key] = request.data[key]
        if parent_id:
            data["parent"] = parent_id
        serializer = PageSerializer(
            data=data,
            context={
                "project_id": project_id,
                "owned_by_id": request.user.id,
                "description_json": {},
                "description_binary": None,
                "description_html": description_html,
            },
        )
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
        serializer.save()
        page = Page.objects.get(pk=serializer.data["id"])
        updates = []
        if page.description_stripped is None and description_html:
            page.description_stripped = _description_text(description_html)
            updates.append("description_stripped")
        if request.data.get("is_locked"):
            page.is_locked = True
            updates.append("is_locked")
        for key in ("external_id", "external_source"):
            if request.data.get(key) is not None:
                setattr(page, key, str(request.data[key])[:255])
                updates.append(key)
        if updates:
            page.save(update_fields=updates)
        page_transaction.delay(new_description_html=description_html, old_description_html=None, page_id=str(page.id))
        return Response(serialize(page), status=status.HTTP_201_CREATED)


class ProjectPageDetailAPIEndpoint(BaseAPIView):
    """GET/PATCH/DELETE …/projects/<project_id>/pages/<page_id>/"""

    permission_classes = [ProjectPagePermission]

    def get(self, request, slug, project_id, page_id):
        page = _page(request, slug, project_id, page_id)
        if page is None:
            return _error("Page not found.", status.HTTP_404_NOT_FOUND)
        return Response(serialize(page))

    def patch(self, request, slug, project_id, page_id):
        # Locked so concurrent API edits of a page each build on the previous one's editor document.
        with transaction.atomic():
            page = _page(request, slug, project_id, page_id)
            if page is not None:
                page = Page.objects.select_for_update().get(pk=page.pk)
            return self._update(request, page)

    def _update(self, request, page):
        if page is None:
            return _error("Page not found.", status.HTTP_404_NOT_FOUND)
        unlocking = request.data.get("is_locked") is False and len(set(request.data) & set(UPDATABLE)) == 1
        if page.is_locked and not unlocking:
            return _error("The page is locked. Unlock it first (is_locked: false).")
        if page.archived_at:
            return _error("The page is archived. Restore it first (archive: false).")
        if "access" in request.data and request.data["access"] != page.access:
            if page.owned_by_id != request.user.id:
                return _error("Only the page owner can change its access.")
            if request.data["access"] not in (Page.PUBLIC_ACCESS, Page.PRIVATE_ACCESS):
                return _error("access must be 0 (public) or 1 (private).")
        updates = {}
        for key in UPDATABLE:
            if key not in request.data or request.data[key] is None:
                continue
            value = request.data[key]
            if key == "name":
                if not isinstance(value, str) or not value.strip():
                    return _error("name can't be empty.")
                value = value.strip()
            if key == "description_html":
                if not isinstance(value, str):
                    return _error("description_html must be HTML text.")
                is_valid, problem, sanitized = validate_html_content(value)
                if not is_valid:
                    return _error(problem or "description_html isn't valid HTML.")
                if sanitized is not None:
                    value = sanitized
            updates[key] = value
        if not updates:
            return _error(f"Pass at least one of: {', '.join(UPDATABLE)}.")

        old_html = page.description_html
        editor_edit = {
            key: updates[key]
            for key in ("description_html", "name")
            if key in updates and updates[key] != getattr(page, key)
        }
        fields = [key for key in updates if key not in ("description_html", "name")]
        for key in fields:
            setattr(page, key, updates[key])
        if editor_edit:
            document, problem = _edit_editor_document(page, editor_edit)
            if problem:
                return _error(problem, status.HTTP_503_SERVICE_UNAVAILABLE)
            page.description_binary = base64.b64decode(document["description_binary"])
            page.description_html = document["description_html"]
            page.description_json = document["description_json"]
            page.description_stripped = _description_text(page.description_html)
            fields += ["description_binary", "description_html", "description_json", "description_stripped"]
            if "name" in editor_edit:
                page.name = editor_edit["name"]
                fields.append("name")
        if fields:
            page.save(update_fields=fields + ["updated_at"])
        if "description_html" in editor_edit:
            page_transaction.delay(
                new_description_html=page.description_html, old_description_html=old_html, page_id=str(page.id)
            )
        return Response(serialize(page))

    # The Plane SDK sends page updates as PUT with only the changed fields; treat it like PATCH.
    def put(self, request, slug, project_id, page_id):
        return self.patch(request, slug, project_id, page_id)

    def delete(self, request, slug, project_id, page_id):
        page = _page(request, slug, project_id, page_id)
        if page is None:
            return _error("Page not found.", status.HTTP_404_NOT_FOUND)
        if page.archived_at is None:
            return _error("Archive the page before deleting it.")
        if page.owned_by_id != request.user.id and not _is_admin(request, project_id):
            return _error("Only the page owner or a project admin can delete it.", status.HTTP_403_FORBIDDEN)
        Page.objects.filter(parent_id=page.id, workspace__slug=slug).update(parent=None)
        page.delete()
        UserFavorite.objects.filter(entity_type="page", entity_identifier=page_id, workspace__slug=slug).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class ProjectPageArchiveAPIEndpoint(BaseAPIView):
    """POST (archive) / DELETE (restore) …/projects/<project_id>/pages/<page_id>/archive/"""

    permission_classes = [ProjectPagePermission]

    def _allowed(self, request, slug, project_id, page_id):
        page = _page(request, slug, project_id, page_id)
        if page is None:
            return None, _error("Page not found.", status.HTTP_404_NOT_FOUND)
        if page.owned_by_id != request.user.id and not _is_admin(request, project_id):
            return None, _error("Only the page owner or a project admin can archive or restore it.", 403)
        return page, None

    def post(self, request, slug, project_id, page_id):
        page, error = self._allowed(request, slug, project_id, page_id)
        if error:
            return error
        UserFavorite.objects.filter(
            entity_type="page", entity_identifier=page_id, project_id=project_id, workspace__slug=slug
        ).delete()
        from django.utils import timezone

        archived_at = timezone.now()
        unarchive_archive_page_and_descendants(page_id, archived_at)
        return Response({"archived_at": archived_at.isoformat()})

    def delete(self, request, slug, project_id, page_id):
        page, error = self._allowed(request, slug, project_id, page_id)
        if error:
            return error
        if page.parent_id and page.parent.archived_at:
            page.parent = None  # restoring under an archived parent would break the tree
            page.save(update_fields=["parent"])
        unarchive_archive_page_and_descendants(page_id, None)
        return Response(status=status.HTTP_204_NO_CONTENT)


class WorkItemPagesAPIEndpoint(BaseAPIView):
    """GET …/work-items/<work_item_id>/pages/: project pages that mention the work item. POST answers 400."""

    permission_classes = [ProjectEntityPermission]

    def get(self, request, slug, project_id, work_item_id):
        if not work_items().filter(pk=work_item_id, project_id=project_id, workspace__slug=slug).exists():
            return _error("Work item not found.", status.HTTP_404_NOT_FOUND)
        page_ids = PageLog.objects.filter(entity_name="issue", entity_identifier=work_item_id).values_list(
            "page_id", flat=True
        )
        pages = _visible(request, slug, project_id).filter(pk__in=page_ids).order_by("-created_at", "id")

        def row(page):
            return {
                "id": str(page.id),  # no link row on CE: the page id stands in for it
                "page": {
                    "id": str(page.id),
                    "name": page.name,
                    "created_at": _iso(page.created_at),
                    "updated_at": _iso(page.updated_at),
                    "created_by": str(page.created_by_id) if page.created_by_id else None,
                    "is_global": page.is_global,
                    "logo_props": page.logo_props,
                },
                "issue": str(work_item_id),
                "project": str(project_id),
                "workspace": str(page.workspace_id),
                "created_at": _iso(page.created_at),
                "updated_at": _iso(page.updated_at),
                "created_by": str(page.created_by_id) if page.created_by_id else None,
            }

        return self.paginate(
            request=request,
            queryset=pages,
            on_results=lambda items: [row(page) for page in items],
            default_per_page=100,
        )

    def post(self, request, slug, project_id, work_item_id):
        return _error(WORK_ITEM_LINKS)


class WorkItemPageDetailAPIEndpoint(BaseAPIView):
    permission_classes = [ProjectEntityPermission]

    def delete(self, request, slug, project_id, work_item_id, work_item_page_id):
        return _error(WORK_ITEM_LINKS)


class WorkspacePagesAPIEndpoint(BaseAPIView):
    """Workspace-level page routes: Plane Cloud only. Every method answers 400 with what to do instead."""

    def _answer(self, request, *args, **kwargs):
        return _error(WORKSPACE_PAGES)

    get = post = patch = delete = _answer
