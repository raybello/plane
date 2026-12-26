# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""CE compatibility routes for the MCP `milestone` tool, replayed as plane-sdk's `Milestones` sends them."""

from io import StringIO

import pytest
from django.core.management import call_command
from django.test import override_settings
from rest_framework.test import APIClient

from plane.db.models import APIToken, Issue, Project, ProjectMember, State, User, WorkspaceMember
from plane.integrations.models import IntegrationMilestone, IntegrationMilestoneWorkItem
from plane.tests.integrations.sdk_replay import MILESTONE, MILESTONE_WORK_ITEM, SdkHttpError, call, check, check_page


@pytest.fixture(autouse=True)
def _fresh_throttle(fresh_api_throttle, mock_celery):
    yield


@pytest.fixture
def env(workspace, create_user):
    project = Project.objects.create(name="Plan", identifier="PLN", workspace=workspace, created_by=create_user)
    ProjectMember.objects.create(project=project, member=create_user, role=20)
    todo = State.objects.create(name="Todo", project=project, group="unstarted")
    items = [Issue.objects.create(name=f"Item {n}", project=project, state=todo) for n in (1, 2, 3)]
    other = Project.objects.create(name="Else", identifier="ELS", workspace=workspace, created_by=create_user)
    ProjectMember.objects.create(project=other, member=create_user, role=20)
    elsewhere = Issue.objects.create(
        name="Elsewhere", project=other, state=State.objects.create(name="Todo", project=other, group="unstarted")
    )
    return {"project": project, "items": items, "elsewhere": elsewhere, "slug": workspace.slug}


def ep(env, suffix=""):
    return f"{env['slug']}/projects/{env['project'].id}/milestones{suffix}"


def ids(page):
    return [row["issue"] for row in page["results"]]


def client_for(workspace, project, name, role, *, in_project=True):
    user = User.objects.create(email=f"{name}@example.test", username=name)
    WorkspaceMember.objects.create(workspace=workspace, member=user, role=role)
    if in_project:
        ProjectMember.objects.create(project=project, member=user, role=role)
    token = APIToken.objects.create(user=user, workspace=workspace, label=name)
    client = APIClient()
    client.credentials(HTTP_X_API_KEY=token.token)
    return client


@pytest.mark.django_db
class TestMilestoneToolReplay:
    def test_every_action(self, api_key_client, env):
        a, b, c = (str(item.id) for item in env["items"])
        # list (empty), with page_params(cursor, per_page) -> {"per_page": 20}
        assert check_page(call(api_key_client, "get", ep(env), params={"per_page": 20}), MILESTONE)["results"] == []
        # create: CreateMilestone(title, target_date, external_*) dumped without None
        beta = check(
            call(api_key_client, "post", ep(env), {"title": "Beta", "target_date": "2027-03-01", "external_id": "M-2"}),
            MILESTONE,
        )
        alpha = check(call(api_key_client, "post", ep(env), {"title": "Alpha", "target_date": "2027-01-15"}), MILESTONE)
        assert (beta["target_date"], beta["external_id"], alpha["external_source"]) == ("2027-03-01", "M-2", None)
        listed = check_page(call(api_key_client, "get", ep(env)), MILESTONE)
        assert [row["title"] for row in listed["results"]] == ["Alpha", "Beta"]
        assert listed["total_count"] == 2
        # paging on with the returned cursor
        first = check_page(call(api_key_client, "get", ep(env), params={"per_page": 1}), MILESTONE)
        assert first["next_page_results"] is True and len(first["results"]) == 1
        second = call(api_key_client, "get", ep(env), params={"per_page": 1, "cursor": first["next_cursor"]})
        assert [row["title"] for row in second["results"]] == ["Beta"]
        # retrieve / update (only the fields sent)
        assert check(call(api_key_client, "get", ep(env, f"/{beta['id']}")), MILESTONE)["title"] == "Beta"
        updated = check(call(api_key_client, "patch", ep(env, f"/{beta['id']}"), {"title": "Beta 2"}), MILESTONE)
        assert (updated["title"], updated["target_date"], updated["external_id"]) == ("Beta 2", "2027-03-01", "M-2")
        # manage_workitems: add (the SDK ignores the answer), then list_workitems
        items_ep = ep(env, f"/{beta['id']}/work-items")
        call(api_key_client, "post", items_ep, {"issues": [a, b]})
        page = check_page(call(api_key_client, "get", items_ep, params={"per_page": 50}), MILESTONE_WORK_ITEM)
        assert sorted(ids(page)) == sorted([a, b]) and {row["milestone"] for row in page["results"]} == {beta["id"]}
        # adding to another milestone moves it
        call(api_key_client, "post", ep(env, f"/{alpha['id']}/work-items"), {"issues": [b, c]})
        assert ids(call(api_key_client, "get", items_ep)) == [a]
        assert sorted(ids(call(api_key_client, "get", ep(env, f"/{alpha['id']}/work-items")))) == sorted([b, c])
        assert IntegrationMilestoneWorkItem.objects.filter(issue_id=b).count() == 1
        # remove: DELETE with a JSON body -> 204 -> None
        assert call(api_key_client, "delete", ep(env, f"/{alpha['id']}/work-items"), {"issues": [c]}) is None
        assert ids(call(api_key_client, "get", ep(env, f"/{alpha['id']}/work-items"))) == [b]
        # removing an item that isn't in this milestone is a no-op
        assert call(api_key_client, "delete", ep(env, f"/{alpha['id']}/work-items"), {"issues": [a]}) is None
        assert ids(call(api_key_client, "get", items_ep)) == [a]
        # delete
        assert call(api_key_client, "delete", ep(env, f"/{alpha['id']}")) is None
        assert [row["id"] for row in call(api_key_client, "get", ep(env))["results"]] == [beta["id"]]
        assert (
            Issue.objects.filter(pk=b).exists() and not IntegrationMilestoneWorkItem.objects.filter(issue_id=b).exists()
        )
        with pytest.raises(SdkHttpError) as error:
            call(api_key_client, "get", ep(env, f"/{alpha['id']}"))
        assert error.value.status_code == 404

    def test_filter_by_milestone_through_the_model(self, api_key_client, env):
        milestone = call(api_key_client, "post", ep(env), {"title": "M"})
        call(api_key_client, "post", ep(env, f"/{milestone['id']}/work-items"), {"issues": [str(env["items"][0].id)]})
        assert list(Issue.objects.filter(integration_milestone__milestone_id=milestone["id"])) == [env["items"][0]]


@pytest.mark.django_db
class TestMilestoneValidation:
    def test_fields(self, api_key_client, env):
        for body in ({}, {"title": "  "}, {"title": "x", "target_date": "soon"}, {"title": 5}, {"title": "x" * 300}):
            with pytest.raises(SdkHttpError) as error:
                call(api_key_client, "post", ep(env), body)
            assert error.value.status_code == 400, body
        milestone = call(api_key_client, "post", ep(env), {"title": "M", "target_date": "2027-01-01"})
        cleared = call(api_key_client, "patch", ep(env, f"/{milestone['id']}"), {"target_date": None})
        assert cleared["target_date"] is None and cleared["title"] == "M"

    def test_work_items_must_belong_to_the_project(self, api_key_client, env):
        milestone = call(api_key_client, "post", ep(env), {"title": "M"})
        items_ep = ep(env, f"/{milestone['id']}/work-items")
        own = str(env["items"][0].id)
        draft = Issue.objects.create(name="Draft", project=env["project"], state=env["items"][0].state, is_draft=True)
        unknown = [str(env["elsewhere"].id), "not-a-uuid", str(draft.id)]
        with pytest.raises(SdkHttpError) as error:
            call(api_key_client, "post", items_ep, {"issues": [own, *unknown]})
        assert error.value.status_code == 400
        assert sorted(error.value.response["unknown_issue_ids"]) == sorted(unknown)
        assert call(api_key_client, "get", items_ep)["results"] == []  # nothing was added
        for body in ({}, {"issues": []}, {"issues": own}):
            with pytest.raises(SdkHttpError) as error:
                call(api_key_client, "post", items_ep, body)
            assert error.value.status_code == 400
        with pytest.raises(SdkHttpError) as error:
            call(api_key_client, "delete", items_ep, {"issues": [str(env["elsewhere"].id)]})
        assert error.value.status_code == 400

    def test_triage_items_can_join(self, api_key_client, env):
        triage = State.all_state_objects.create(name="Triage", project=env["project"], group="triage", is_triage=True)
        intake = Issue.objects.create(name="Intake item", project=env["project"], state=triage)
        milestone = call(api_key_client, "post", ep(env), {"title": "M"})
        call(api_key_client, "post", ep(env, f"/{milestone['id']}/work-items"), {"issues": [str(intake.id)]})
        assert ids(call(api_key_client, "get", ep(env, f"/{milestone['id']}/work-items"))) == [str(intake.id)]

    def test_milestone_of_another_project_is_not_found(self, api_key_client, env):
        theirs = IntegrationMilestone.objects.create(
            workspace=env["elsewhere"].workspace, project=env["elsewhere"].project, title="Theirs"
        )
        for method in ("get", "patch", "delete"):
            with pytest.raises(SdkHttpError) as error:
                call(api_key_client, method, ep(env, f"/{theirs.id}"), {"title": "x"} if method == "patch" else None)
            assert error.value.status_code == 404


@pytest.mark.django_db
class TestMilestonePermissions:
    def test_guest_reads_member_writes_outsider_refused(self, api_key_client, env, workspace):
        milestone = call(api_key_client, "post", ep(env), {"title": "M"})
        items_ep = ep(env, f"/{milestone['id']}/work-items")
        call(api_key_client, "post", items_ep, {"issues": [str(env["items"][0].id)]})
        guest = client_for(workspace, env["project"], "guest", 5)
        assert call(guest, "get", ep(env))["total_count"] == 1
        assert call(guest, "get", ep(env, f"/{milestone['id']}"))["title"] == "M"
        assert len(call(guest, "get", items_ep)["results"]) == 1
        for method, url, body in (
            ("post", ep(env), {"title": "G"}),
            ("patch", ep(env, f"/{milestone['id']}"), {"title": "G"}),
            ("delete", ep(env, f"/{milestone['id']}"), None),
            ("post", items_ep, {"issues": [str(env["items"][1].id)]}),
            ("delete", items_ep, {"issues": [str(env["items"][0].id)]}),
        ):
            with pytest.raises(SdkHttpError) as error:
                call(guest, method, url, body)
            assert error.value.status_code == 403, (method, url)

        member = client_for(workspace, env["project"], "member", 15)
        call(member, "post", items_ep, {"issues": [str(env["items"][1].id)]})
        assert call(member, "patch", ep(env, f"/{milestone['id']}"), {"title": "M2"})["title"] == "M2"

        outsider = client_for(workspace, env["project"], "outsider", 15, in_project=False)
        for url in (ep(env), ep(env, f"/{milestone['id']}"), items_ep):
            with pytest.raises(SdkHttpError) as error:
                call(outsider, "get", url)
            assert error.value.status_code in (403, 404)


@pytest.mark.django_db
def test_no_missing_migrations():
    """The hand-written 0010_milestones matches the models (pytest runs with --nomigrations, so re-enable them)."""
    out = StringIO()
    with override_settings(MIGRATION_MODULES={}):
        call_command("makemigrations", "integrations", "--check", "--dry-run", stdout=out, stderr=out)
