# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""CE compatibility routes for the MCP `project_estimate` tool."""

from unittest.mock import patch

import pytest
from rest_framework.test import APIClient

from plane.db.models import (
    APIToken,
    Estimate,
    EstimatePoint,
    Issue,
    Project,
    ProjectMember,
    State,
    User,
    WorkspaceMember,
)


@pytest.fixture(autouse=True)
def _fresh_throttle(fresh_api_throttle):
    yield


@pytest.fixture(autouse=True)
def no_activity():
    with patch("plane.integrations.compat.estimates.issue_activity.delay") as delay:
        yield delay


@pytest.fixture
def env(workspace, create_user):
    project = Project.objects.create(name="Est", identifier="EST", workspace=workspace, created_by=create_user)
    ProjectMember.objects.create(project=project, member=create_user, role=20)
    State.objects.create(name="Todo", project=project, group="unstarted")
    base = f"/api/v1/workspaces/{workspace.slug}/projects/{project.id}/estimates/"
    return {"project": project, "base": base, "slug": workspace.slug}


@pytest.mark.django_db
class TestEstimates:
    def test_lifecycle_link_and_use(self, api_key_client, env, no_activity):
        base = env["base"]
        assert api_key_client.get(base).status_code == 404
        created = api_key_client.post(base, {"name": "Story points", "type": "points"}, format="json")
        assert created.status_code == 201, created.data
        estimate = created.data
        assert api_key_client.get(base).data["id"] == estimate["id"]
        again = api_key_client.post(base, {"name": "Second"}, format="json")
        assert again.status_code == 400 and estimate["id"] in again.data["error"]

        points_url = f"{base}{estimate['id']}/estimate-points/"
        made = api_key_client.post(
            points_url, [{"value": "1"}, {"value": "2"}, {"value": "3", "key": 7}], format="json"
        )
        assert made.status_code == 201, made.data
        assert [(p["key"], p["value"]) for p in made.data] == [(0, "1"), (1, "2"), (7, "3")]
        assert api_key_client.post(points_url, [{"value": "L"}], format="json").status_code == 400  # numeric only
        listed = api_key_client.get(points_url).data
        assert [p["value"] for p in listed] == ["1", "2", "3"]

        # Linking and using an estimate go through CE's own project and work item routes.
        project_url = f"/api/v1/workspaces/{env['slug']}/projects/{env['project'].id}/"
        linked = api_key_client.patch(project_url, {"estimate": estimate["id"]}, format="json")
        assert linked.status_code == 200, linked.data
        issue = Issue.objects.create(name="Sized", project=env["project"])
        Issue.objects.filter(pk=issue.pk).update(estimate_point_id=listed[0]["id"])

        updated = api_key_client.patch(f"{points_url}{listed[1]['id']}/", {"value": "5"}, format="json")
        assert updated.status_code == 200 and updated.data["value"] == "5"

        # Deleting a point clears it from work items and shifts later keys down.
        assert api_key_client.delete(f"{points_url}{listed[0]['id']}/").status_code == 204
        assert Issue.all_objects.get(pk=issue.pk).estimate_point_id is None
        assert no_activity.call_count == 1
        assert [(p.key, p.value) for p in EstimatePoint.objects.filter(estimate_id=estimate["id"]).order_by("key")] == [
            (0, "5"),
            (6, "3"),
        ]

        renamed = api_key_client.patch(base, {"name": "Points"}, format="json")
        assert renamed.status_code == 200 and renamed.data["name"] == "Points"
        assert api_key_client.delete(base).status_code == 204
        assert Project.objects.get(pk=env["project"].pk).estimate_id is None
        assert not Estimate.objects.filter(pk=estimate["id"]).exists()

    def test_categories_and_validation(self, api_key_client, env):
        base = env["base"]
        assert api_key_client.post(base, {"name": "T", "type": "time"}, format="json").status_code == 400
        assert api_key_client.post(base, {"name": "", "type": "points"}, format="json").status_code == 400
        estimate = api_key_client.post(base, {"name": "Sizes", "type": "categories"}, format="json").data
        points_url = f"{base}{estimate['id']}/estimate-points/"
        assert api_key_client.post(points_url, [{"value": "XL"}], format="json").status_code == 201
        assert api_key_client.post(points_url, [{"value": "x" * 21}], format="json").status_code == 400
        assert api_key_client.post(points_url, [{"value": "S", "key": -1}], format="json").status_code == 400
        other = "00000000-0000-0000-0000-000000000000"
        assert api_key_client.get(f"{base}{other}/estimate-points/").status_code == 404

    def test_guests_read_only(self, api_key_client, env, workspace):
        estimate = api_key_client.post(env["base"], {"name": "Pts"}, format="json").data
        guest = User.objects.create(email="g@example.test", username="g")
        WorkspaceMember.objects.create(workspace=workspace, member=guest, role=5)
        ProjectMember.objects.create(project=env["project"], member=guest, role=5)
        client = APIClient()
        client.credentials(HTTP_X_API_KEY=APIToken.objects.create(user=guest, workspace=workspace, label="g").token)
        assert client.get(env["base"]).status_code == 200
        assert (
            client.post(f"{env['base']}{estimate['id']}/estimate-points/", [{"value": "1"}], format="json").status_code
            == 403
        )
        assert client.delete(env["base"]).status_code == 403
