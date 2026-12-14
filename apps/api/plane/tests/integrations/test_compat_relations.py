# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""CE compatibility routes for the MCP `workitem_relation` tool (dependencies, relations, definitions)."""

from unittest.mock import patch

import pytest

from plane.db.models import Issue, IssueRelation, Project, ProjectMember, State, User, WorkspaceMember


@pytest.fixture(autouse=True)
def _fresh_throttle(fresh_api_throttle):
    yield


@pytest.fixture(autouse=True)
def no_activity():
    with patch("plane.integrations.compat.relations.issue_activity.delay") as delay:
        yield delay


@pytest.fixture
def env(workspace, create_user):
    project = Project.objects.create(name="Rel", identifier="REL", workspace=workspace, created_by=create_user)
    other = Project.objects.create(name="Other", identifier="OTH", workspace=workspace, created_by=create_user)
    ProjectMember.objects.create(project=project, member=create_user, role=20)
    todo = State.objects.create(name="Todo", project=project, group="unstarted")
    items = [Issue.objects.create(name=f"Item {n}", project=project, state=todo) for n in range(1, 5)]
    elsewhere = Issue.objects.create(name="Elsewhere", project=other)
    return {"project": project, "items": items, "elsewhere": elsewhere, "slug": workspace.slug}


def url(env, item, suffix):
    return f"/api/v1/workspaces/{env['slug']}/projects/{env['project'].id}/work-items/{item.id}/{suffix}"


def names(entries):
    return sorted(entry["name"] for entry in entries)


@pytest.mark.django_db
class TestDependencies:
    def test_create_list_both_directions_and_delete(self, api_key_client, env, no_activity):
        a, b, c, d = env["items"]
        response = api_key_client.post(
            url(env, a, "dependencies/"), {"relation_type": "blocking", "work_item_ids": [str(b.id)]}, format="json"
        )
        assert response.status_code == 201, response.data
        assert response.data[0]["id"] == str(b.id) and response.data[0]["relation_type"] == "blocking"
        api_key_client.post(
            url(env, a, "dependencies/"), {"relation_type": "start_after", "work_item_ids": [str(c.id)]}, format="json"
        )
        api_key_client.post(
            url(env, a, "dependencies/"),
            {"relation_type": "finish_before", "work_item_ids": [str(d.id), str(env["elsewhere"].id)]},
            format="json",
        )

        data = api_key_client.get(url(env, a, "dependencies/")).data
        assert set(data) == {"blocking", "blocked_by", "start_before", "start_after", "finish_before", "finish_after"}
        assert names(data["blocking"]) == ["Item 2"]
        assert names(data["start_after"]) == ["Item 3"]
        assert names(data["finish_before"]) == ["Elsewhere", "Item 4"]  # relations may cross projects
        # Seen from the other side.
        assert names(api_key_client.get(url(env, b, "dependencies/")).data["blocked_by"]) == ["Item 1"]
        assert names(api_key_client.get(url(env, c, "dependencies/")).data["start_before"]) == ["Item 1"]
        # Stored like CE's own relation view.
        assert IssueRelation.objects.filter(issue=b, related_issue=a, relation_type="blocked_by").exists()
        assert no_activity.call_count == 3

        assert api_key_client.delete(url(env, a, f"dependencies/{b.id}/")).status_code == 204
        assert api_key_client.get(url(env, a, "dependencies/")).data["blocking"] == []
        assert api_key_client.delete(url(env, a, f"dependencies/{b.id}/")).status_code == 404

    def test_items_in_triage_can_be_linked_both_ways(self, api_key_client, env):
        a, b = env["items"][:2]
        triage = State.all_state_objects.create(name="Triage", project=env["project"], group="triage", is_triage=True)
        intake = Issue.objects.create(name="Intake item", project=env["project"], state=triage)
        assert not Issue.issue_objects.filter(pk=intake.pk).exists()  # the lookup that used to refuse it

        response = api_key_client.post(
            url(env, a, "dependencies/"),
            {"relation_type": "blocked_by", "work_item_ids": [str(intake.id)]},
            format="json",
        )
        assert response.status_code == 201, response.data
        assert names(api_key_client.get(url(env, a, "dependencies/")).data["blocked_by"]) == ["Intake item"]
        # Starting from the triage item works too.
        assert names(api_key_client.get(url(env, intake, "dependencies/")).data["blocking"]) == ["Item 1"]
        relates = api_key_client.post(
            url(env, intake, "work-item-relations/"),
            {
                "relation_definition_id": "relates_to",
                "relation_definition_type": "relates to",
                "work_item_ids": [str(b.id)],
            },
            format="json",
        )
        assert relates.status_code == 201, relates.data
        assert api_key_client.delete(url(env, intake, f"dependencies/{a.id}/")).status_code == 204

        draft = Issue.objects.create(name="Draft", project=env["project"], state=triage, is_draft=True)
        refused = api_key_client.post(
            url(env, a, "dependencies/"), {"relation_type": "blocking", "work_item_ids": [str(draft.id)]}, format="json"
        )
        assert refused.status_code == 404

    def test_validation(self, api_key_client, env):
        a, b = env["items"][:2]
        bad = api_key_client.post(
            url(env, a, "dependencies/"), {"relation_type": "relates_to", "work_item_ids": [str(b.id)]}, format="json"
        )
        assert bad.status_code == 400 and "relation_type must be one of" in bad.data["error"]
        assert (
            api_key_client.post(url(env, a, "dependencies/"), {"relation_type": "blocking"}, format="json").status_code
            == 400
        )
        missing = api_key_client.post(
            url(env, a, "dependencies/"),
            {"relation_type": "blocking", "work_item_ids": ["00000000-0000-0000-0000-000000000000"]},
            format="json",
        )
        assert missing.status_code == 404
        itself = api_key_client.post(
            url(env, a, "dependencies/"), {"relation_type": "blocking", "work_item_ids": [str(a.id)]}, format="json"
        )
        assert itself.status_code == 400

    def test_one_relation_per_pair(self, api_key_client, env):
        a, b = env["items"][:2]
        for relation_type in ("blocking", "blocked_by"):
            api_key_client.post(
                url(env, a, "dependencies/"),
                {"relation_type": relation_type, "work_item_ids": [str(b.id)]},
                format="json",
            )
        assert IssueRelation.objects.filter(issue__in=[a, b], related_issue__in=[a, b]).count() == 1

    def test_requires_project_membership(self, api_key_client, env, workspace):
        outsider = User.objects.create(email="out@example.test", username="out")
        WorkspaceMember.objects.create(workspace=workspace, member=outsider, role=15)
        a = env["items"][0]
        ProjectMember.objects.filter(project=env["project"]).delete()
        assert api_key_client.get(url(env, a, "dependencies/")).status_code == 403


@pytest.mark.django_db
class TestCustomRelations:
    def test_create_list_and_delete(self, api_key_client, env):
        a, b, c, d = env["items"]
        ok = api_key_client.post(
            url(env, a, "work-item-relations/"),
            {
                "relation_definition_id": "relates_to",
                "relation_definition_type": "relates to",
                "work_item_ids": [str(b.id)],
            },
            format="json",
        )
        assert ok.status_code == 201, ok.data
        api_key_client.post(
            url(env, a, "work-item-relations/"),
            {
                "relation_definition_id": "implemented_by",
                "relation_definition_type": "implements",
                "work_item_ids": [str(c.id)],
            },
            format="json",
        )
        api_key_client.post(
            url(env, a, "work-item-relations/"),
            {
                "relation_definition_id": "duplicate",
                "relation_definition_type": "duplicate of",
                "work_item_ids": [str(d.id)],
            },
            format="json",
        )
        data = api_key_client.get(url(env, a, "work-item-relations/")).data
        assert {label: names(items) for label, items in data.items()} == {
            "relates to": ["Item 2"],
            "implements": ["Item 3"],
            "duplicate of": ["Item 4"],
        }
        assert names(api_key_client.get(url(env, c, "work-item-relations/")).data["implemented by"]) == ["Item 1"]
        assert IssueRelation.objects.filter(issue=c, related_issue=a, relation_type="implemented_by").exists()
        # Dependencies and relations are separate lists.
        assert all(entries == [] for entries in api_key_client.get(url(env, a, "dependencies/")).data.values())

        assert api_key_client.delete(url(env, a, f"work-item-relations/{c.id}/")).status_code == 204
        assert "implements" not in api_key_client.get(url(env, a, "work-item-relations/")).data
        # A custom delete never removes a dependency.
        api_key_client.post(
            url(env, a, "dependencies/"), {"relation_type": "blocking", "work_item_ids": [str(c.id)]}, format="json"
        )
        assert api_key_client.delete(url(env, a, f"work-item-relations/{c.id}/")).status_code == 404

    def test_unknown_definition_or_label(self, api_key_client, env):
        a, b = env["items"][:2]
        for body in (
            {"relation_definition_id": "causes", "relation_definition_type": "causes"},
            {"relation_definition_id": "implemented_by", "relation_definition_type": "relates to"},
        ):
            response = api_key_client.post(
                url(env, a, "work-item-relations/"), {**body, "work_item_ids": [str(b.id)]}, format="json"
            )
            assert response.status_code == 400, body


@pytest.mark.django_db
class TestDefinitions:
    def test_fixed_definitions(self, api_key_client, env):
        base = f"/api/v1/workspaces/{env['slug']}/work-item-relation-definitions/"
        data = api_key_client.get(base, {"per_page": 100}).data
        assert [d["id"] for d in data["results"]] == ["relates_to", "duplicate", "implemented_by"]
        assert data["next_page_results"] is False and data["total_results"] == 3
        assert api_key_client.get(f"{base}implemented_by/").data["inward"] == "implements"
        assert api_key_client.post(base, {"name": "Causes"}, format="json").status_code == 400
        assert api_key_client.patch(f"{base}relates_to/", {"name": "x"}, format="json").status_code == 400
        assert api_key_client.delete(f"{base}relates_to/").status_code == 400
