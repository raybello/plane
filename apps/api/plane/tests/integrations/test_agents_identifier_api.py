# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""AGENT_PLAN A1: /api/v1/workspaces/<slug>/work-items/<KEY-123>/development/… mirrors the UUID routes."""

import pytest

from plane.db.models import APIToken, Issue, Project, ProjectMember, State, User, Workspace, WorkspaceMember
from plane.integrations.models import WorkItemExternalLink

from .test_api_mcp_diff import _v1_base, k1_env  # noqa: F401 - fixture


def _ident_base(env, ident=None):
    ident = ident or f"SBX-{env['issue'].sequence_id}"
    return f"/api/v1/workspaces/{env['workspace'].slug}/work-items/{ident}/development"


def _key(env):
    return {"HTTP_X_API_KEY": env["token"].token}


@pytest.mark.django_db
class TestIdentifierRoutes:
    def test_development_matches_uuid_route(self, client, k1_env):  # noqa: F811
        by_uuid = client.get(f"{_v1_base(k1_env)}/", **_key(k1_env))
        by_ident = client.get(f"{_ident_base(k1_env)}/", **_key(k1_env))
        lower = client.get(f"{_ident_base(k1_env, 'sbx-1')}/", **_key(k1_env))
        by_uuid_on_ident_route = client.get(f"{_ident_base(k1_env, str(k1_env['issue'].id))}/", **_key(k1_env))
        assert by_uuid.status_code == by_ident.status_code == lower.status_code == 200
        assert by_ident.json() == by_uuid.json() == lower.json() == by_uuid_on_ident_route.json()

    def test_branch_name_matches(self, client, k1_env):  # noqa: F811
        by_uuid = client.get(f"{_v1_base(k1_env)}/branch-name/", **_key(k1_env)).json()
        by_ident = client.get(f"{_ident_base(k1_env)}/branch-name/", **_key(k1_env)).json()
        assert by_ident == by_uuid
        assert by_ident["identifier"] == "SBX-1"

    def test_link_and_unlink_branch(self, client, k1_env):  # noqa: F811
        response = client.post(
            f"{_ident_base(k1_env)}/links/",
            {"repository": "acme/web", "branch": "octo/sbx-1-more", "link_type": "contributes"},
            content_type="application/json",
            **_key(k1_env),
        )
        assert response.status_code == 201, response.content
        link = WorkItemExternalLink.objects.get(entity__external_id="octo/sbx-1-more")
        assert (link.link_type, link.source, link.issue_id) == ("contributes", "manual", k1_env["issue"].id)

        response = client.delete(f"{_ident_base(k1_env)}/links/{link.id}/", **_key(k1_env))
        assert response.status_code == 204
        link.refresh_from_db()
        assert link.is_skipped

    def test_link_errors_are_actionable(self, client, k1_env):  # noqa: F811
        response = client.post(
            f"{_ident_base(k1_env)}/links/",
            {"repository": "acme/unknown", "branch": "x"},
            content_type="application/json",
            **_key(k1_env),
        )
        assert response.status_code == 400
        assert "isn't connected" in response.json()["error"]

    def test_unknown_identifier_404_with_suggestions(self, client, k1_env):  # noqa: F811
        response = client.get(f"{_ident_base(k1_env, 'SBX-11')}/", **_key(k1_env))
        assert response.status_code == 404
        body = response.json()
        assert body["suggestions"] == ["SBX-1"]
        assert "Did you mean SBX-1" in body["error"]

        response = client.get(f"{_ident_base(k1_env, 'NOPE-1')}/", **_key(k1_env))
        assert response.status_code == 404 and "No project with identifier NOPE" in response.json()["error"]

    def test_requires_api_key(self, client, k1_env):  # noqa: F811
        assert client.get(f"{_ident_base(k1_env)}/").status_code == 401

    def test_cross_workspace_denied(self, client, k1_env):  # noqa: F811
        outsider = User.objects.create(username="outsider", email="outsider@plane.example.test")
        other = Workspace.objects.create(name="Other", owner=outsider, slug="other-ws")
        WorkspaceMember.objects.create(workspace=other, member=outsider, role=20)
        token = APIToken.objects.create(user=outsider, label="outsider")
        response = client.get(f"{_ident_base(k1_env)}/", HTTP_X_API_KEY=token.token)
        assert response.status_code == 403
        # Their own workspace doesn't expose k1's items either.
        response = client.get("/api/v1/workspaces/other-ws/work-items/SBX-1/development/", HTTP_X_API_KEY=token.token)
        assert response.status_code == 404

        # Same-workspace member outside the project: 403 on read, as on the UUID route.
        member = User.objects.create(username="member", email="member@plane.example.test")
        WorkspaceMember.objects.create(workspace=k1_env["workspace"], member=member, role=15)
        token = APIToken.objects.create(user=member, label="member")
        assert client.get(f"{_ident_base(k1_env)}/", HTTP_X_API_KEY=token.token).status_code == 403
        assert client.get(f"{_v1_base(k1_env)}/", HTTP_X_API_KEY=token.token).status_code == 403

    def test_guest_can_read_but_not_write(self, client, k1_env):  # noqa: F811
        guest = User.objects.create(username="guest", email="guest@plane.example.test")
        WorkspaceMember.objects.create(workspace=k1_env["workspace"], member=guest, role=5)
        ProjectMember.objects.create(project=k1_env["project"], member=guest, role=5)
        token = APIToken.objects.create(user=guest, label="guest")
        assert client.get(f"{_ident_base(k1_env)}/", HTTP_X_API_KEY=token.token).status_code == 200
        response = client.post(
            f"{_ident_base(k1_env)}/links/",
            {"repository": "acme/web", "branch": "x"},
            content_type="application/json",
            HTTP_X_API_KEY=token.token,
        )
        assert response.status_code == 403 and "Member role" in response.json()["error"]

    def test_workspace_admin_without_project_membership(self, client, k1_env):  # noqa: F811
        admin = User.objects.create(username="wsadmin", email="wsadmin@plane.example.test")
        WorkspaceMember.objects.create(workspace=k1_env["workspace"], member=admin, role=20)
        token = APIToken.objects.create(user=admin, label="admin")
        assert client.get(f"{_ident_base(k1_env)}/", HTTP_X_API_KEY=token.token).status_code == 200

    def test_second_project_items_resolve(self, client, k1_env):  # noqa: F811
        project = Project.objects.create(
            name="Web", identifier="WEB", workspace=k1_env["workspace"], created_by=k1_env["user"]
        )
        ProjectMember.objects.create(project=project, member=k1_env["user"], role=20)
        state = State.objects.create(name="Todo", project=project, group="unstarted")
        Issue.objects.create(name="Web item", project=project, state=state)
        response = client.get(f"{_ident_base(k1_env, 'WEB-1')}/", **_key(k1_env))
        assert response.status_code == 200
        assert response.json()["identifier"] == "WEB-1"
        assert response.json()["pull_requests"] == []
