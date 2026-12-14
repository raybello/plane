# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""CE compatibility routes for the MCP `work_log` tool and `project worklog_summary`."""

import pytest
from rest_framework.test import APIClient

from plane.db.models import APIToken, Issue, Project, ProjectMember, State, User, WorkspaceMember
from plane.integrations.models import IntegrationWorkLog


@pytest.fixture(autouse=True)
def _fresh_throttle(fresh_api_throttle):
    yield


@pytest.fixture
def env(workspace, create_user):
    project = Project.objects.create(name="Time", identifier="TIM", workspace=workspace, created_by=create_user)
    ProjectMember.objects.create(project=project, member=create_user, role=20)
    todo = State.objects.create(name="Todo", project=project, group="unstarted")
    items = [Issue.objects.create(name=f"Item {n}", project=project, state=todo) for n in (1, 2)]
    return {"project": project, "items": items, "slug": workspace.slug}


def base(env, item):
    return f"/api/v1/workspaces/{env['slug']}/projects/{env['project'].id}/work-items/{item.id}/worklogs/"


def client_for(workspace, project, name, role):
    user = User.objects.create(email=f"{name}@example.test", username=name)
    WorkspaceMember.objects.create(workspace=workspace, member=user, role=role)
    ProjectMember.objects.create(project=project, member=user, role=role)
    token = APIToken.objects.create(user=user, workspace=workspace, label=name)
    client = APIClient()
    client.credentials(HTTP_X_API_KEY=token.token)
    return client, user


@pytest.mark.django_db
class TestWorkLogs:
    def test_create_list_update_delete(self, api_key_client, env, create_user):
        item = env["items"][0]
        created = api_key_client.post(base(env, item), {"duration": 90, "description": "Debugging"}, format="json")
        assert created.status_code == 201, created.data
        log = created.data
        assert (log["duration"], log["description"], log["logged_by"]) == (90, "Debugging", str(create_user.id))

        listed = api_key_client.get(base(env, item))
        assert listed.status_code == 200 and [row["id"] for row in listed.data] == [log["id"]]

        updated = api_key_client.patch(f"{base(env, item)}{log['id']}/", {"duration": 120}, format="json")
        assert updated.status_code == 200 and updated.data["duration"] == 120
        assert updated.data["description"] == "Debugging"

        assert api_key_client.delete(f"{base(env, item)}{log['id']}/").status_code == 204
        assert api_key_client.get(base(env, item)).data == []
        assert api_key_client.delete(f"{base(env, item)}{log['id']}/").status_code == 404

    def test_items_in_triage_take_worklogs(self, api_key_client, env):
        triage = State.all_state_objects.create(name="Triage", project=env["project"], group="triage", is_triage=True)
        intake = Issue.objects.create(name="Intake item", project=env["project"], state=triage)
        assert not Issue.issue_objects.filter(pk=intake.pk).exists()  # the lookup that used to refuse it
        created = api_key_client.post(base(env, intake), {"duration": 30, "description": "triage"}, format="json")
        assert created.status_code == 201, created.data
        listed = api_key_client.get(base(env, intake)).data
        rows = listed["results"] if isinstance(listed, dict) else listed
        assert [row["duration"] for row in rows] == [30]
        draft = Issue.objects.create(name="Draft", project=env["project"], state=triage, is_draft=True)
        assert api_key_client.post(base(env, draft), {"duration": 5}, format="json").status_code == 404

    def test_validation(self, api_key_client, env):
        item = env["items"][0]
        for body in (
            {},
            {"duration": 0},
            {"duration": "abc"},
            {"duration": 60 * 24 * 8},
            {"duration": 5, "description": 7},
        ):
            assert api_key_client.post(base(env, item), body, format="json").status_code == 400, body
        other = "00000000-0000-0000-0000-000000000000"
        url = f"/api/v1/workspaces/{env['slug']}/projects/{env['project'].id}/work-items/{other}/worklogs/"
        assert api_key_client.post(url, {"duration": 5}, format="json").status_code == 404

    def test_only_owner_or_admin_can_change(self, api_key_client, env, workspace):
        item = env["items"][0]
        member, member_user = client_for(workspace, env["project"], "member", 15)
        guest, _ = client_for(workspace, env["project"], "guest", 5)
        mine = member.post(base(env, item), {"duration": 30}, format="json").data
        admins = api_key_client.post(base(env, item), {"duration": 45}, format="json").data

        assert guest.get(base(env, item)).status_code == 200  # guests can read
        assert guest.post(base(env, item), {"duration": 5}, format="json").status_code == 403  # but not log
        assert member.patch(f"{base(env, item)}{admins['id']}/", {"duration": 1}, format="json").status_code == 403
        assert member.patch(f"{base(env, item)}{mine['id']}/", {"duration": 31}, format="json").status_code == 200
        # A project admin may correct anyone's entry.
        assert (
            api_key_client.patch(f"{base(env, item)}{mine['id']}/", {"duration": 32}, format="json").status_code == 200
        )
        assert IntegrationWorkLog.objects.get(pk=mine["id"]).logged_by == member_user

    def test_project_summary(self, api_key_client, env):
        a, b = env["items"]
        for item, minutes in ((a, 30), (a, 45), (b, 10)):
            api_key_client.post(base(env, item), {"duration": minutes}, format="json")
        summary = api_key_client.get(f"/api/v1/workspaces/{env['slug']}/projects/{env['project'].id}/total-worklogs/")
        assert summary.status_code == 200
        assert summary.data == [{"issue_id": str(a.id), "duration": 75}, {"issue_id": str(b.id), "duration": 10}]
