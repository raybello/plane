# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""CE compatibility routes for the MCP `workitem_type` tool, the Epic recipe and project/workspace features.

The `Test…Replay` classes send, call by call, what `plane_mcp/tools/workitem_type.py` sends through plane-sdk.
"""

import pytest
from rest_framework.test import APIClient

from plane.db.models import (
    APIToken,
    Intake,
    Issue,
    IssueType,
    Project,
    ProjectMember,
    State,
    User,
    WorkspaceMember,
)
from plane.db.models.issue_type import ProjectIssueType
from plane.tests.integrations.sdk_replay import (
    PROJECT_FEATURE,
    WORK_ITEM_TYPE,
    WORKSPACE_FEATURE,
    SdkHttpError,
    call,
    check,
)


@pytest.fixture(autouse=True)
def _fresh_throttle(fresh_api_throttle, mock_celery):
    yield


@pytest.fixture
def env(workspace, create_user):
    project = Project.objects.create(name="Types", identifier="TYP", workspace=workspace, created_by=create_user)
    ProjectMember.objects.create(project=project, member=create_user, role=20)
    State.objects.create(name="Todo", project=project, group="unstarted", default=True)
    other = Project.objects.create(name="Other", identifier="OTH", workspace=workspace, created_by=create_user)
    ProjectMember.objects.create(project=other, member=create_user, role=20)
    return {"project": project, "other": other, "slug": workspace.slug, "workspace": workspace}


def client_for(workspace, project, name, role, *, in_project=True):
    user = User.objects.create(email=f"{name}@example.test", username=name)
    WorkspaceMember.objects.create(workspace=workspace, member=user, role=role)
    if in_project:
        ProjectMember.objects.create(project=project, member=user, role=role)
    token = APIToken.objects.create(user=user, workspace=workspace, label=name)
    client = APIClient()
    client.credentials(HTTP_X_API_KEY=token.token)
    return client


def types_ep(env, project=None):
    return f"{env['slug']}/projects/{(project or env['project']).id}/work-item-types"


def named(types, target):
    """The tool's `_named`: exact, case-sensitive, whitespace-stripped."""
    return next((t for t in types if (t["name"] or "").strip() == target), None)


def resolve(client, env, name, project=None):
    """`workitem_type resolve`, step by step as `_resolve` runs it. Returns (type, the calls made)."""
    project = project or env["project"]
    slug, target, calls = env["slug"], name.strip(), []
    listed = call(client, "get", types_ep(env, project))
    calls.append("list")
    assert isinstance(listed, list)
    for row in listed:
        check(row, WORK_ITEM_TYPE)
    found = named(listed, target)
    if found is not None:
        return found, calls
    workspace_features = check(call(client, "get", f"{slug}/features"), WORKSPACE_FEATURE)
    calls.append("workspace_features")
    assert not workspace_features.get("work_item_types"), "the MCP would adopt from the workspace catalogue"
    project_features = check(call(client, "get", f"{slug}/projects/{project.id}/features"), PROJECT_FEATURE)
    calls.append("project_features")
    if not project_features.get("work_item_types"):
        call(client, "patch", f"{slug}/projects/{project.id}/features", {"work_item_types": True})
        calls.append("enable")
    created = call(client, "post", types_ep(env, project), {"name": name})
    calls.append("create")
    return check(created, WORK_ITEM_TYPE), calls


@pytest.mark.django_db
class TestResolveAndEpicRecipeReplay:
    def test_resolve_first_time_then_repeat(self, api_key_client, env):
        assert call(api_key_client, "get", types_ep(env)) == []
        epic, calls = resolve(api_key_client, env, "Epic")
        assert calls == ["list", "workspace_features", "project_features", "create"]
        assert epic["is_epic"] is True and epic["is_default"] is False and epic["level"] == 0
        assert epic["project_ids"] == [str(env["project"].id)]
        assert epic["workspace"] == str(env["workspace"].id)

        again, calls = resolve(api_key_client, env, " Epic ")
        assert calls == ["list"] and again["id"] == epic["id"]
        assert IssueType.objects.filter(name="Epic").count() == 1

        # A second project resolving Epic gets its own type (types are per project here).
        theirs, calls = resolve(api_key_client, env, "Epic", project=env["other"])
        assert calls[-1] == "create" and theirs["id"] != epic["id"]

    def test_epic_recipe_steps(self, api_key_client, env):
        slug, pid = env["slug"], env["project"].id
        epic, _ = resolve(api_key_client, env, "Epic")  # step 1
        # step 2: `workitem create` -> CreateWorkItem(...).model_dump(exclude_none=True)
        created = call(
            api_key_client, "post", f"{slug}/projects/{pid}/work-items", {"name": "Q3 launch", "type_id": epic["id"]}
        )
        assert created["type_id"] == epic["id"]
        # step 4: `workitem retrieve` (RetrieveQueryParams all unset -> no params)
        read = call(api_key_client, "get", f"{slug}/projects/{pid}/work-items/{created['id']}")
        assert read["type_id"] == epic["id"] and read["name"] == "Q3 launch"
        # nest a child under the epic, then retype the child and clear it
        child = call(
            api_key_client, "post", f"{slug}/projects/{pid}/work-items", {"name": "Child", "parent": created["id"]}
        )
        assert child["parent"] == created["id"] and child["type_id"] is None
        task, _ = resolve(api_key_client, env, "Task")
        updated = call(
            api_key_client, "patch", f"{slug}/projects/{pid}/work-items/{child['id']}", {"type_id": task["id"]}
        )
        assert updated["type_id"] == task["id"] and task["is_epic"] is False

    def test_created_type_is_never_a_default(self, api_key_client, env):
        slug, pid = env["slug"], env["project"].id
        resolve(api_key_client, env, "Epic")
        assert not ProjectIssueType.objects.filter(is_default=True).exists()
        assert not IssueType.objects.filter(is_default=True).exists()
        plain = call(api_key_client, "post", f"{slug}/projects/{pid}/work-items", {"name": "Untyped"})
        assert plain["type_id"] is None and Issue.objects.get(pk=plain["id"]).type_id is None

    def test_work_item_refuses_a_type_of_another_project(self, api_key_client, env):
        slug = env["slug"]
        theirs, _ = resolve(api_key_client, env, "Epic", project=env["other"])
        with pytest.raises(SdkHttpError) as error:
            call(
                api_key_client,
                "post",
                f"{slug}/projects/{env['project'].id}/work-items",
                {"name": "x", "type_id": theirs["id"]},
            )
        assert error.value.status_code == 400


@pytest.mark.django_db
class TestProjectScopeReplay:
    def test_create_retrieve_update_delete(self, api_key_client, env):
        ep = types_ep(env)
        # `create` with project_id: CreateWorkItemType(name, description, external_*) dumped without None
        created = check(
            call(
                api_key_client,
                "post",
                ep,
                {"name": "Bug", "description": "Defects", "external_source": "jira", "external_id": "B-1"},
            ),
            WORK_ITEM_TYPE,
        )
        assert (created["is_epic"], created["description"], created["external_id"]) == (False, "Defects", "B-1")
        # `list` with cursor/per_page still answers the plain list the SDK iterates
        listed = call(api_key_client, "get", ep, params={"per_page": 5})
        assert [row["id"] for row in listed] == [created["id"]]
        got = check(call(api_key_client, "get", f"{ep}/{created['id']}"), WORK_ITEM_TYPE)
        assert got["name"] == "Bug"
        updated = check(
            call(api_key_client, "patch", f"{ep}/{created['id']}", {"name": "Defect", "is_active": False}),
            WORK_ITEM_TYPE,
        )
        assert (updated["name"], updated["is_active"], updated["description"]) == ("Defect", False, "Defects")
        assert call(api_key_client, "delete", f"{ep}/{created['id']}") is None
        assert call(api_key_client, "get", ep) == []
        assert not IssueType.objects.filter(pk=created["id"]).exists()
        with pytest.raises(SdkHttpError) as error:
            call(api_key_client, "get", f"{ep}/{created['id']}")
        assert error.value.status_code == 404

    def test_is_epic_rules(self, api_key_client, env):
        ep = types_ep(env)
        assert call(api_key_client, "post", ep, {"name": "  epic "})["is_epic"] is True
        explicit = call(api_key_client, "post", types_ep(env, env["other"]), {"name": "Epic", "is_epic": False})
        assert explicit["is_epic"] is False
        assert call(api_key_client, "post", ep, {"name": "Initiative", "is_epic": True})["is_epic"] is True

    def test_duplicates_are_refused(self, api_key_client, env):
        ep = types_ep(env)
        first = call(api_key_client, "post", ep, {"name": "Epic"})
        with pytest.raises(SdkHttpError) as error:
            call(api_key_client, "post", ep, {"name": "EPIC"})
        body = error.value.response
        assert error.value.status_code == 400 and body["existing_id"] == first["id"]
        # The MCP's `scoped` guard reads these keys as "the workspace owns types": they must not appear.
        assert "work_item_types" not in body and body.get("code") != "workspace_managed"
        other = call(api_key_client, "post", ep, {"name": "Story"})
        with pytest.raises(SdkHttpError):
            call(api_key_client, "patch", f"{ep}/{other['id']}", {"name": "epic"})

    def test_delete_refused_while_in_use(self, api_key_client, env):
        slug, pid = env["slug"], env["project"].id
        epic, _ = resolve(api_key_client, env, "Epic")
        item = call(api_key_client, "post", f"{slug}/projects/{pid}/work-items", {"name": "E", "type_id": epic["id"]})
        with pytest.raises(SdkHttpError) as error:
            call(api_key_client, "delete", f"{types_ep(env)}/{epic['id']}")
        assert error.value.status_code == 400 and "1 work item" in error.value.response["error"]
        assert IssueType.objects.filter(pk=epic["id"]).exists()
        call(api_key_client, "patch", f"{slug}/projects/{pid}/work-items/{item['id']}", {"type_id": None})
        assert call(api_key_client, "delete", f"{types_ep(env)}/{epic['id']}") is None

    def test_delete_in_one_project_keeps_the_type_for_others(self, api_key_client, env):
        shared = call(api_key_client, "post", types_ep(env), {"name": "Spike", "project_ids": [str(env["other"].id)]})
        assert sorted(shared["project_ids"]) == sorted([str(env["project"].id), str(env["other"].id)])
        call(api_key_client, "delete", f"{types_ep(env)}/{shared['id']}")
        assert [row["id"] for row in call(api_key_client, "get", types_ep(env, env["other"]))] == [shared["id"]]
        assert call(api_key_client, "get", types_ep(env)) == []

    def test_import_to_project(self, api_key_client, env):
        slug = env["slug"]
        ws_type = call(api_key_client, "post", f"{slug}/work-item-types/", {"name": "Risk"})
        assert ws_type["project_ids"] == []
        # `import_to_project`: the SDK ignores the answer
        call(
            api_key_client,
            "post",
            f"{slug}/projects/{env['project'].id}/import-work-item-types",
            {"work_item_types": [ws_type["id"]]},
        )
        listed = call(api_key_client, "get", types_ep(env))
        assert [row["id"] for row in listed] == [ws_type["id"]]
        assert listed[0]["project_ids"] == [str(env["project"].id)]
        # importing again is a no-op; unknown ids are listed
        call(
            api_key_client,
            "post",
            f"{slug}/projects/{env['project'].id}/import-work-item-types",
            {"work_item_types": [ws_type["id"]]},
        )
        with pytest.raises(SdkHttpError) as error:
            call(
                api_key_client,
                "post",
                f"{slug}/projects/{env['project'].id}/import-work-item-types",
                {"work_item_types": [ws_type["id"], "nope"]},
            )
        assert error.value.status_code == 400 and error.value.response["unknown_ids"] == ["nope"]
        assert "work_item_types" not in error.value.response


@pytest.mark.django_db
class TestWorkspaceScopeReplay:
    def test_catalogue_crud(self, api_key_client, env):
        slug = env["slug"]
        created = check(
            call(
                api_key_client,
                "post",
                f"{slug}/work-item-types/",
                {"name": "Epic", "project_ids": [str(env["project"].id)]},
            ),
            WORK_ITEM_TYPE,
        )
        assert created["is_epic"] is True and created["project_ids"] == [str(env["project"].id)]
        listed = call(api_key_client, "get", f"{slug}/work-item-types/")
        assert [row["id"] for row in listed] == [created["id"]]
        assert (
            check(call(api_key_client, "get", f"{slug}/work-item-types/{created['id']}/"), WORK_ITEM_TYPE)["name"]
            == "Epic"
        )
        with pytest.raises(SdkHttpError):
            call(api_key_client, "post", f"{slug}/work-item-types/", {"name": "epic"})
        updated = call(
            api_key_client,
            "patch",
            f"{slug}/work-item-types/{created['id']}/",
            {"description": "Big", "project_ids": [str(env["project"].id), str(env["other"].id)]},
        )
        assert updated["description"] == "Big" and len(updated["project_ids"]) == 2
        assert call(api_key_client, "delete", f"{slug}/work-item-types/{created['id']}/") is None
        assert call(api_key_client, "get", f"{slug}/work-item-types/") == []
        assert call(api_key_client, "get", types_ep(env)) == []

    def test_unlinking_a_project_that_uses_the_type_is_refused(self, api_key_client, env):
        slug, pid = env["slug"], env["project"].id
        shared = call(api_key_client, "post", f"{slug}/work-item-types/", {"name": "Epic", "project_ids": [str(pid)]})
        call(api_key_client, "post", f"{slug}/projects/{pid}/work-items", {"name": "E", "type_id": shared["id"]})
        with pytest.raises(SdkHttpError) as error:
            call(api_key_client, "patch", f"{slug}/work-item-types/{shared['id']}/", {"project_ids": []})
        assert error.value.status_code == 400
        with pytest.raises(SdkHttpError):
            call(api_key_client, "delete", f"{slug}/work-item-types/{shared['id']}/")
        assert call(api_key_client, "get", types_ep(env))[0]["id"] == shared["id"]

    def test_project_ids_must_be_projects_you_can_edit(self, api_key_client, env, workspace):
        stranger = Project.objects.create(name="Secret", identifier="SEC", workspace=workspace)
        with pytest.raises(SdkHttpError) as error:
            call(
                api_key_client,
                "post",
                f"{env['slug']}/work-item-types/",
                {"name": "X", "project_ids": [str(stranger.id)]},
            )
        assert error.value.response["unknown_project_ids"] == [str(stranger.id)]


@pytest.mark.django_db
class TestFeatures:
    def test_project_features_get_and_patch(self, api_key_client, env):
        slug, project = env["slug"], env["project"]
        ep = f"{slug}/projects/{project.id}/features"
        got = check(call(api_key_client, "get", ep), PROJECT_FEATURE)
        assert got == {
            "modules": False,
            "cycles": False,
            "views": False,
            "pages": True,
            "intakes": False,
            "work_item_types": True,
            "epics": True,
            "workflows": False,
            "parallel_cycles": False,
            "project_updates": False,
        }
        updated = call(
            api_key_client, "patch", ep, {"cycles": True, "modules": True, "intakes": True, "work_item_types": True}
        )
        assert updated["cycles"] and updated["modules"] and updated["intakes"]
        project.refresh_from_db()
        assert project.cycle_view and project.module_view and project.intake_view
        assert Intake.objects.filter(project=project, is_default=True).exists()
        for body in (
            {"work_item_types": False},
            {"epics": False},
            {"workflows": True},
            {"cycles": "yes"},
            {"bogus": True},
        ):
            with pytest.raises(SdkHttpError) as error:
                call(api_key_client, "patch", ep, body)
            assert error.value.status_code == 400, body
            assert set(error.value.response) == {"error"}, body
        assert call(api_key_client, "patch", ep, {"pages": False})["pages"] is False

    def test_project_features_patch_needs_an_admin(self, env, workspace):
        member = client_for(workspace, env["project"], "member", 15)
        guest = client_for(workspace, env["project"], "guest", 5)
        ep = f"{env['slug']}/projects/{env['project'].id}/features"
        assert check(call(guest, "get", ep), PROJECT_FEATURE)["work_item_types"] is True
        for client in (member, guest):
            with pytest.raises(SdkHttpError) as error:
                call(client, "patch", ep, {"cycles": True})
            assert error.value.status_code == 403

    def test_workspace_features(self, api_key_client, env, workspace):
        ep = f"{env['slug']}/features"
        got = check(call(api_key_client, "get", ep), WORKSPACE_FEATURE)
        assert got and not any(got.values()) and got["work_item_types"] is False
        assert not any(call(api_key_client, "patch", ep, {"teams": False}).values())
        for body in ({"work_item_types": True}, {"initiatives": True}, {"states_owned_by_workspace": True}):
            with pytest.raises(SdkHttpError) as error:
                call(api_key_client, "patch", ep, body)
            assert error.value.status_code == 400 and set(error.value.response) == {"error"}
        member = client_for(workspace, env["project"], "wsmember", 15)
        with pytest.raises(SdkHttpError) as error:
            call(member, "patch", ep, {"teams": False})
        assert error.value.status_code == 403


@pytest.mark.django_db
class TestPermissions:
    def test_guest_reads_but_cannot_write(self, api_key_client, env, workspace):
        epic, _ = resolve(api_key_client, env, "Epic")
        guest = client_for(workspace, env["project"], "guest", 5)
        assert [row["id"] for row in call(guest, "get", types_ep(env))] == [epic["id"]]
        assert call(guest, "get", f"{types_ep(env)}/{epic['id']}")["name"] == "Epic"
        assert [row["id"] for row in call(guest, "get", f"{env['slug']}/work-item-types/")] == [epic["id"]]
        for method, ep, body in (
            ("post", types_ep(env), {"name": "Mine"}),
            ("patch", f"{types_ep(env)}/{epic['id']}", {"name": "Renamed"}),
            ("delete", f"{types_ep(env)}/{epic['id']}", None),
            (
                "post",
                f"{env['slug']}/projects/{env['project'].id}/import-work-item-types",
                {"work_item_types": [epic["id"]]},
            ),
            ("post", f"{env['slug']}/work-item-types/", {"name": "Mine"}),
            ("delete", f"{env['slug']}/work-item-types/{epic['id']}/", None),
        ):
            with pytest.raises(SdkHttpError) as error:
                call(guest, method, ep, body)
            assert error.value.status_code == 403, (method, ep)

    def test_member_writes(self, env, workspace):
        member = client_for(workspace, env["project"], "member", 15)
        created = call(member, "post", types_ep(env), {"name": "Epic"})
        assert created["is_epic"] is True

    def test_non_members_are_refused(self, api_key_client, env, workspace):
        epic, _ = resolve(api_key_client, env, "Epic")
        outsider = client_for(workspace, env["project"], "outsider", 15, in_project=False)
        for ep in (
            types_ep(env),
            f"{types_ep(env)}/{epic['id']}",
            f"{env['slug']}/projects/{env['project'].id}/features",
        ):
            with pytest.raises(SdkHttpError) as error:
                call(outsider, "get", ep)
            assert error.value.status_code in (403, 404)

        stranger = User.objects.create(email="stranger@example.test", username="stranger")
        token = APIToken.objects.create(user=stranger, label="stranger")
        client = APIClient()
        client.credentials(HTTP_X_API_KEY=token.token)
        for ep in (f"{env['slug']}/work-item-types/", f"{env['slug']}/features", types_ep(env)):
            with pytest.raises(SdkHttpError) as error:
                call(client, "get", ep)
            assert error.value.status_code in (403, 404)
