# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""CE compatibility routes for the MCP `page` tool (project pages)."""

import base64
import uuid
from unittest.mock import MagicMock, patch

import pytest
import requests
from rest_framework.test import APIClient

from plane.db.models import (
    APIToken,
    Issue,
    Page,
    PageLog,
    Project,
    ProjectMember,
    ProjectPage,
    State,
    User,
    WorkspaceMember,
)


@pytest.fixture(autouse=True)
def _fresh_throttle(fresh_api_throttle):
    yield


@pytest.fixture(autouse=True)
def no_tasks():
    with patch("plane.integrations.compat.pages.page_transaction.delay") as delay:
        yield delay


@pytest.fixture(autouse=True)
def live(settings):
    """Stands in for the live server's page-edit endpoint: echoes the edit as the edited editor document."""
    settings.LIVE_URL = "http://live.test/live/"
    settings.LIVE_SERVER_SECRET_KEY = "secret"

    def apply(url, json, headers, timeout):
        assert headers == {"live-server-secret-key": "secret"}
        response = MagicMock(status_code=200)
        html = json.get("description_html", json["current_html"])
        response.json.return_value = {
            "live": False,
            "description_binary": base64.b64encode(f"doc:{html}|{json.get('name')}".encode()).decode(),
            "description_html": html,
            "description_json": {"type": "doc"},
        }
        return response

    with patch("plane.integrations.compat.pages.requests.post", side_effect=apply) as post:
        yield post


@pytest.fixture
def env(workspace, create_user):
    project = Project.objects.create(name="Docs", identifier="DOC", workspace=workspace, created_by=create_user)
    ProjectMember.objects.create(project=project, member=create_user, role=20)
    base = f"/api/v1/workspaces/{workspace.slug}/projects/{project.id}/pages/"
    return {"project": project, "base": base, "slug": workspace.slug}


def member_client(workspace, project, name, role=15):
    user = User.objects.create(email=f"{name}@example.test", username=name)
    WorkspaceMember.objects.create(workspace=workspace, member=user, role=role)
    ProjectMember.objects.create(project=project, member=user, role=role)
    token = APIToken.objects.create(user=user, workspace=workspace, label=name)
    client = APIClient()
    client.credentials(HTTP_X_API_KEY=token.token)
    return client, user


@pytest.mark.django_db
class TestProjectPages:
    def test_lifecycle(self, api_key_client, env, no_tasks):
        base = env["base"]
        created = api_key_client.post(
            base, {"name": "Spec", "description_html": "<p>Hello <b>world</b></p>"}, format="json"
        )
        assert created.status_code == 201, created.data
        page = created.data
        assert page["name"] == "Spec" and page["projects"] == [str(env["project"].id)]
        assert page["description_stripped"] == "Hello world"
        assert ProjectPage.objects.filter(page_id=page["id"], project=env["project"]).exists()

        child = api_key_client.post(
            base, {"name": "Child", "description_html": "<p>x</p>", "parent_id": page["id"]}, format="json"
        )
        assert child.status_code == 201 and child.data["parent_id"] == page["id"]

        listed = api_key_client.get(base)
        assert listed.status_code == 200
        assert {row["name"] for row in listed.data["results"]} == {"Spec", "Child"}
        assert listed.data["total_results"] == 2 and "next_cursor" in listed.data

        assert api_key_client.get(f"{base}{page['id']}/").data["name"] == "Spec"

        updated = api_key_client.put(f"{base}{page['id']}/", {"description_html": "<p>New</p>"}, format="json")
        assert updated.status_code == 200 and updated.data["description_html"] == "<p>New</p>"
        assert bytes(Page.objects.get(pk=page["id"]).description_binary) == b"doc:<p>New</p>|None"
        assert no_tasks.call_count == 3

        # Delete needs an archived page; archiving covers descendants.
        assert api_key_client.delete(f"{base}{page['id']}/").status_code == 400
        assert api_key_client.post(f"{base}{page['id']}/archive/").status_code == 200
        assert Page.objects.get(pk=child.data["id"]).archived_at is not None
        assert api_key_client.patch(f"{base}{page['id']}/", {"name": "x"}, format="json").status_code == 400
        assert api_key_client.delete(f"{base}{page['id']}/archive/").status_code == 204
        assert Page.objects.get(pk=page["id"]).archived_at is None
        api_key_client.post(f"{base}{page['id']}/archive/")
        assert api_key_client.delete(f"{base}{page['id']}/").status_code == 204
        assert not Page.objects.filter(pk=page["id"]).exists()

    def test_edits_build_on_the_stored_editor_document(self, api_key_client, env, live):
        """Clearing or rebuilding the editor document makes browsers that opened the page merge their old copy
        back next to the new text, so every name/description edit goes through the live server's edit."""
        base = env["base"]
        page = api_key_client.post(base, {"name": "Index", "description_html": "<p>Old</p>"}, format="json").data
        Page.objects.filter(pk=page["id"]).update(description_binary=b"history")
        url = f"{base}{page['id']}/"

        assert api_key_client.patch(url, {"description_html": "<p>New</p>"}, format="json").status_code == 200
        sent = live.call_args.kwargs
        assert live.call_args.args[0] == f"http://live.test/live/documents/{page['id']}/content/"
        assert sent["json"]["description_binary"] == base64.b64encode(b"history").decode()
        assert sent["json"]["description_html"] == "<p>New</p>" and "name" not in sent["json"]
        stored = Page.objects.get(pk=page["id"])
        assert bytes(stored.description_binary) == b"doc:<p>New</p>|None"
        assert stored.description_json == {"type": "doc"} and stored.description_stripped == "New"

        assert api_key_client.patch(url, {"name": "Renamed"}, format="json").status_code == 200
        assert live.call_args.kwargs["json"]["name"] == "Renamed"
        assert live.call_args.kwargs["json"]["description_binary"] == base64.b64encode(b"doc:<p>New</p>|None").decode()
        assert Page.objects.get(pk=page["id"]).name == "Renamed"

        calls = live.call_count
        assert api_key_client.patch(url, {"color": "#fff", "name": "Renamed"}, format="json").status_code == 200
        assert live.call_count == calls  # nothing in the editor document changed

    @pytest.mark.parametrize("failure", ["unreachable", "error", "unconfigured"])
    def test_edit_is_refused_when_the_live_server_cannot_apply_it(self, api_key_client, env, live, settings, failure):
        base = env["base"]
        page = api_key_client.post(base, {"name": "Index", "description_html": "<p>Old</p>"}, format="json").data
        Page.objects.filter(pk=page["id"]).update(description_binary=b"history")
        if failure == "unreachable":
            live.side_effect = requests.ConnectionError("down")
        elif failure == "error":
            live.side_effect = lambda *a, **k: MagicMock(status_code=500, text="boom")
        else:
            settings.LIVE_URL = None

        response = api_key_client.patch(
            f"{base}{page['id']}/", {"description_html": "<p>New</p>", "color": "#fff"}, format="json"
        )
        assert response.status_code == 503 and "Nothing was saved" in response.data["error"]
        stored = Page.objects.get(pk=page["id"])
        assert stored.description_html == "<p>Old</p>" and bytes(stored.description_binary) == b"history"
        assert stored.color != "#fff"

    def test_html_is_sanitised_and_locked_pages_refuse_edits(self, api_key_client, env):
        base = env["base"]
        page = api_key_client.post(
            base, {"name": "P", "description_html": "<p>a</p>", "is_locked": True}, format="json"
        ).data
        assert page["is_locked"] is True
        assert api_key_client.patch(f"{base}{page['id']}/", {"name": "Q"}, format="json").status_code == 400
        assert api_key_client.patch(f"{base}{page['id']}/", {"is_locked": False}, format="json").status_code == 200
        response = api_key_client.patch(
            f"{base}{page['id']}/", {"description_html": "<p>ok</p><script>alert(1)</script>"}, format="json"
        )
        assert "<script" not in (response.data.get("description_html") or "") or response.status_code == 400

    def test_private_pages_and_permissions(self, api_key_client, env, workspace):
        base = env["base"]
        member, _ = member_client(workspace, env["project"], "member")
        private = api_key_client.post(
            base, {"name": "Mine", "description_html": "<p>x</p>", "access": 1}, format="json"
        ).data
        public = api_key_client.post(base, {"name": "Ours", "description_html": "<p>x</p>"}, format="json").data
        assert {row["name"] for row in member.get(base).data["results"]} == {"Ours"}
        assert member.get(f"{base}{private['id']}/").status_code in (403, 404)
        assert member.patch(f"{base}{public['id']}/", {"access": 1}, format="json").status_code == 400
        assert member.post(f"{base}{public['id']}/archive/").status_code == 403

    def test_workspace_pages_and_work_item_links(self, api_key_client, env):
        response = api_key_client.get(f"/api/v1/workspaces/{env['slug']}/pages/")
        assert response.status_code == 400 and "project_id" in response.data["error"]
        assert (
            api_key_client.post(f"/api/v1/workspaces/{env['slug']}/pages/", {"name": "x"}, format="json").status_code
            == 400
        )

        issue = Issue.objects.create(name="Linked", project=env["project"])
        page = api_key_client.post(
            env["base"], {"name": "Mentions", "description_html": "<p>x</p>"}, format="json"
        ).data
        PageLog.objects.create(
            page_id=page["id"],
            entity_name="issue",
            entity_identifier=issue.id,
            transaction=uuid.uuid4(),
            workspace_id=env["project"].workspace_id,
        )
        url = f"/api/v1/workspaces/{env['slug']}/projects/{env['project'].id}/work-items/{issue.id}/pages/"
        listed = api_key_client.get(url)
        assert listed.status_code == 200 and [row["page"]["id"] for row in listed.data["results"]] == [page["id"]]
        assert api_key_client.post(url, {"page_id": page["id"]}, format="json").status_code == 400

        # Items still in triage (intake) are looked up too.
        triage = State.all_state_objects.create(name="Triage", project=env["project"], group="triage", is_triage=True)
        intake = Issue.objects.create(name="Intake item", project=env["project"], state=triage)
        PageLog.objects.create(
            page_id=page["id"],
            entity_name="issue",
            entity_identifier=intake.id,
            transaction=uuid.uuid4(),
            workspace_id=env["project"].workspace_id,
        )
        intake_url = f"/api/v1/workspaces/{env['slug']}/projects/{env['project'].id}/work-items/{intake.id}/pages/"
        listed = api_key_client.get(intake_url)
        assert listed.status_code == 200 and [row["page"]["id"] for row in listed.data["results"]] == [page["id"]]
