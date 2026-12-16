# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import pytest
from django.utils import timezone

from plane.db.models import Issue, Project, ProjectMember, State


@pytest.fixture(autouse=True)
def _fresh_throttle(fresh_api_throttle):
    yield


@pytest.fixture
def env(workspace, create_user):
    project = Project.objects.create(name="Reports", identifier="REP", workspace=workspace, created_by=create_user)
    ProjectMember.objects.create(project=project, member=create_user, role=20)
    triage = State.all_state_objects.create(name="Triage", project=project, group="triage", is_triage=True)
    todo = State.objects.create(name="Todo", project=project, group="unstarted")
    return {"project": project, "slug": workspace.slug, "triage": triage, "todo": todo}


def by_key(env, item):
    return f"/api/v1/workspaces/{env['slug']}/work-items/{env['project'].identifier}-{item.sequence_id}/"


def by_id(env, item):
    return f"/api/v1/workspaces/{env['slug']}/projects/{env['project'].id}/work-items/{item.id}/"


@pytest.mark.django_db
class TestRetrieveTriageItems:
    def test_item_in_triage_is_found_by_key_and_by_id(self, api_key_client, env):
        intake = Issue.objects.create(name="Bug report", project=env["project"], state=env["triage"])
        for url in (by_key(env, intake), by_id(env, intake)):
            response = api_key_client.get(url)
            assert response.status_code == 200, url
            assert str(response.data["id"]) == str(intake.id)
            assert response.data["name"] == "Bug report"

    def test_accepted_items_are_still_found(self, api_key_client, env):
        item = Issue.objects.create(name="Accepted", project=env["project"], state=env["todo"])
        assert api_key_client.get(by_key(env, item)).status_code == 200
        assert api_key_client.get(by_id(env, item)).status_code == 200

    def test_drafts_and_archived_items_stay_hidden(self, api_key_client, env):
        draft = Issue.objects.create(name="Draft", project=env["project"], state=env["triage"], is_draft=True)
        archived = Issue.objects.create(name="Archived", project=env["project"], state=env["todo"])
        Issue.objects.filter(pk=archived.pk).update(archived_at=timezone.now())
        for item in (draft, archived):
            assert api_key_client.get(by_key(env, item)).status_code == 404
            assert api_key_client.get(by_id(env, item)).status_code == 404
