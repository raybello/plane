# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import pytest
from rest_framework import status

from plane.celery import app as celery_app
from plane.db.models import Intake, IntakeIssue, Issue, Project, ProjectMember, State


@pytest.fixture(autouse=True)
def celery_eager():
    """Run the issue activity task in-process; there is no broker in the test stack."""
    original_always_eager = celery_app.conf.task_always_eager
    original_eager_propagates = celery_app.conf.task_eager_propagates
    celery_app.conf.task_always_eager = True
    celery_app.conf.task_eager_propagates = False
    yield
    celery_app.conf.task_always_eager = original_always_eager
    celery_app.conf.task_eager_propagates = original_eager_propagates


@pytest.fixture
def project(db, workspace, create_user):
    """A project set up like a real one: Backlog is the default state, Triage holds intake work items."""
    project = Project.objects.create(
        name="Intake Project", identifier="IP", workspace=workspace, created_by=create_user, intake_view=True
    )
    ProjectMember.objects.create(project=project, member=create_user, role=20, is_active=True)
    State.objects.create(
        name="Backlog", color="#000", group="backlog", default=True, project=project, workspace=workspace
    )
    State.objects.create(
        name="Triage", color="#000", group="triage", default=False, project=project, workspace=workspace
    )
    return project


@pytest.fixture
def intake_record(db, project, workspace, create_user):
    triage = State.triage_objects.get(project=project)
    intake = Intake.objects.create(name="Intake", project=project, workspace=workspace, is_default=True)
    issue = Issue.all_objects.create(
        name="Intake Issue", project=project, workspace=workspace, created_by=create_user, state=triage
    )
    return IntakeIssue.objects.create(intake=intake, issue=issue, project=project, workspace=workspace, status=-2)


def status_url(workspace, project, issue_id):
    # The Plane SDK builds this URL (with the trailing slash) for every triage update.
    return f"/api/v1/workspaces/{workspace.slug}/projects/{project.id}/intake-issues/{issue_id}/status/"


@pytest.mark.contract
class TestIntakeIssueStatusContract:
    @pytest.mark.django_db
    def test_accept_moves_the_work_item_out_of_triage(self, api_key_client, workspace, project, intake_record):
        response = api_key_client.patch(
            status_url(workspace, project, intake_record.issue_id), {"status": 1}, format="json"
        )

        assert response.status_code == status.HTTP_200_OK, response.data
        intake_record.refresh_from_db()
        assert intake_record.status == 1
        issue = Issue.all_objects.get(pk=intake_record.issue_id)
        assert issue.state.group == "backlog"
        assert Issue.objects.filter(pk=issue.pk).exists()  # visible as a normal work item now

    @pytest.mark.django_db
    def test_accepts_the_intake_record_id_too(self, api_key_client, workspace, project, intake_record):
        response = api_key_client.patch(status_url(workspace, project, intake_record.id), {"status": 1}, format="json")

        assert response.status_code == status.HTTP_200_OK, response.data
        intake_record.refresh_from_db()
        assert intake_record.status == 1

    @pytest.mark.django_db
    def test_decline(self, api_key_client, workspace, project, intake_record):
        response = api_key_client.patch(
            status_url(workspace, project, intake_record.issue_id), {"status": -1}, format="json"
        )

        assert response.status_code == status.HTTP_200_OK, response.data
        intake_record.refresh_from_db()
        assert intake_record.status == -1

    @pytest.mark.django_db
    def test_unknown_id_is_a_helpful_404(self, api_key_client, workspace, project, intake_record):
        response = api_key_client.patch(
            status_url(workspace, project, "00000000-0000-0000-0000-000000000000"), {"status": 1}, format="json"
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert "issue" in response.data["error"]

    @pytest.mark.django_db
    def test_requires_a_triage_field(self, api_key_client, workspace, project, intake_record):
        response = api_key_client.patch(
            status_url(workspace, project, intake_record.issue_id), {"source": "email"}, format="json"
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        intake_record.refresh_from_db()
        assert intake_record.status == -2

    @pytest.mark.django_db
    def test_only_triage_fields_are_applied(self, api_key_client, workspace, project, intake_record):
        response = api_key_client.patch(
            status_url(workspace, project, intake_record.issue_id),
            {"status": 1, "source": "email", "issue": {"name": "Renamed"}},
            format="json",
        )

        assert response.status_code == status.HTTP_200_OK, response.data
        intake_record.refresh_from_db()
        assert intake_record.status == 1
        assert intake_record.source != "email"
        assert Issue.all_objects.get(pk=intake_record.issue_id).name == "Intake Issue"

    @pytest.mark.django_db
    def test_detail_route_still_accepts(self, api_key_client, workspace, project, intake_record):
        url = f"/api/v1/workspaces/{workspace.slug}/projects/{project.id}/intake-issues/{intake_record.issue_id}/"

        response = api_key_client.patch(url, {"status": 1}, format="json")

        assert response.status_code == status.HTTP_200_OK, response.data
        intake_record.refresh_from_db()
        assert intake_record.status == 1
