# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""agents/resolve.py and agents/refs.py: naming a work item by identifier, URL or UUID."""

import pytest

from plane.db.models import Issue, Project, ProjectMember, State, User, Workspace, WorkspaceMember
from plane.integrations.agents.refs import parse_work_item_ref
from plane.integrations.agents.resolve import WorkItemNotFound, resolve_work_item, suggest_identifiers


@pytest.mark.unit
class TestParseRef:
    def test_identifier_forms(self):
        assert parse_work_item_ref("mcore-061").identifier == "MCORE-61"
        assert parse_work_item_ref(" SBX-1 ").path_segment == "SBX-1"

    def test_urls(self):
        ref = parse_work_item_ref("https://plane.example.test/acme/browse/sbx-12/")
        assert (ref.identifier, ref.workspace_slug) == ("SBX-12", "acme")
        project, item = "1b4e28ba-2fa1-11d2-883f-0016d3cca427", "6fa459ea-ee8a-3ca4-894e-db77e160355e"
        ref = parse_work_item_ref(f"https://plane.example.test/acme/projects/{project}/issues/{item}")
        assert (ref.project_id, ref.work_item_id, ref.workspace_slug, ref.path_segment) == (
            project,
            item,
            "acme",
            item,
        )

    def test_uuid_and_junk(self):
        assert parse_work_item_ref("6FA459EA-EE8A-3CA4-894E-DB77E160355E").work_item_id.startswith("6fa459ea")
        for junk in ("", "SBX 12", "12", "https://example.test/acme/settings", "SBX-", "-12"):
            assert parse_work_item_ref(junk) is None


@pytest.fixture
def items(workspace, create_user):
    project = Project.objects.create(name="Core", identifier="MCORE", workspace=workspace, created_by=create_user)
    ProjectMember.objects.create(project=project, member=create_user, role=20)
    state = State.objects.create(name="Todo", project=project, group="unstarted")
    issues = {}
    for number in range(1, 100):
        issue = Issue.objects.create(name=f"Item {number}", project=project, state=state)
        issues[issue.sequence_id] = issue
    return {"project": project, "issues": issues}


@pytest.mark.django_db
class TestResolve:
    def test_by_identifier_url_and_uuid(self, workspace, items):
        issue = items["issues"][61]
        assert resolve_work_item(workspace.slug, "mcore-61") == issue
        assert resolve_work_item(workspace, "MCORE-61") == issue
        assert resolve_work_item(workspace, f"https://plane.example.test/{workspace.slug}/browse/MCORE-61/") == issue
        assert resolve_work_item(workspace, str(issue.id)) == issue
        url = f"https://plane.example.test/{workspace.slug}/projects/{issue.project_id}/issues/{issue.id}"
        assert resolve_work_item(workspace, url) == issue

    def test_unknown_number_suggests_near_misses(self, workspace, items):
        with pytest.raises(WorkItemNotFound) as exc:
            resolve_work_item(workspace, "MCORE-999")
        assert "No work item MCORE-999" in exc.value.message
        assert "Did you mean MCORE-99" in exc.value.message
        assert exc.value.suggestions[0] == "MCORE-99"
        assert exc.value.as_dict()["suggestions"] == exc.value.suggestions

    def test_swapped_digits(self, workspace, items):
        assert "MCORE-12" in suggest_identifiers(workspace, "MCORE", 21)  # adjacent digits swapped
        assert "MCORE-12" in suggest_identifiers(workspace, "MCORE", 120)  # one digit too many

    def test_unknown_project_key(self, workspace, items):
        with pytest.raises(WorkItemNotFound) as exc:
            resolve_work_item(workspace, "MCOR-61")
        assert "No project with identifier MCOR" in exc.value.message
        assert exc.value.suggestions == ["MCORE-61"]
        assert "Project keys: MCORE" in exc.value.message

    def test_archived_and_malformed(self, workspace, items):
        issue = items["issues"][5]
        Issue.objects.filter(pk=issue.pk).update(archived_at="2026-12-01")
        with pytest.raises(WorkItemNotFound, match="MCORE-5 is archived"):
            resolve_work_item(workspace, "MCORE-5")
        with pytest.raises(WorkItemNotFound) as exc:
            resolve_work_item(workspace, "mcore 7")
        assert exc.value.suggestions == ["MCORE-7"]

    def test_other_workspace_url_and_unknown_workspace(self, workspace, items):
        with pytest.raises(WorkItemNotFound, match="points to workspace 'elsewhere'"):
            resolve_work_item(workspace, "https://plane.example.test/elsewhere/browse/MCORE-1/")
        with pytest.raises(WorkItemNotFound, match="No workspace"):
            resolve_work_item("no-such-workspace", "MCORE-1")

    def test_items_in_other_workspaces_never_resolve(self, workspace, items, create_user):
        other = Workspace.objects.create(name="Other", owner=create_user, slug="other-ws")
        project = Project.objects.create(name="Other", identifier="OTH", workspace=other, created_by=create_user)
        state = State.objects.create(name="Todo", project=project, group="unstarted")
        foreign = Issue.objects.create(name="Foreign", project=project, state=state)
        with pytest.raises(WorkItemNotFound):
            resolve_work_item(workspace, "OTH-1")
        with pytest.raises(WorkItemNotFound):
            resolve_work_item(workspace, str(foreign.id))

    def test_suggestions_respect_project_access(self, workspace, items):
        guest = User.objects.create(username="outsider", email="outsider@plane.example.test")
        WorkspaceMember.objects.create(workspace=workspace, member=guest, role=15)
        with pytest.raises(WorkItemNotFound) as exc:
            resolve_work_item(workspace, "MCORE-999", user=guest)
        assert exc.value.suggestions == []
        assert "none you can access" in exc.value.message
