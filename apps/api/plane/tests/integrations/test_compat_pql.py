# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""PQL on real rows: the project list, the workspace-wide list and the count endpoint, replayed the way the MCP
`workitem list` / `workitem count` tools call them through the SDK."""

from datetime import datetime, timedelta, timezone as dt_timezone

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from plane.db.models import (
    APIToken,
    Cycle,
    CycleIssue,
    Issue,
    IssueAssignee,
    IssueLabel,
    IssueMention,
    IssueRelation,
    IssueSubscriber,
    IssueType,
    Label,
    Module,
    ModuleIssue,
    Project,
    ProjectMember,
    State,
    User,
    WorkspaceMember,
)
from plane.integrations.compat.pql import PQLError, compile_pql
from plane.integrations.models import IntegrationMilestone, IntegrationMilestoneWorkItem


@pytest.fixture(autouse=True)
def _fresh_throttle(fresh_api_throttle):
    yield


def client_for(workspace, name, role, projects=()):
    user = User.objects.create(email=f"{name}@example.test", username=name, first_name=name)
    WorkspaceMember.objects.create(workspace=workspace, member=user, role=role)
    for project in projects:
        ProjectMember.objects.create(project=project, member=user, role=role)
    token = APIToken.objects.create(user=user, workspace=workspace, label=name)
    client = APIClient()
    client.credentials(HTTP_X_API_KEY=token.token)
    return client, user


@pytest.fixture
def env(workspace, create_user):
    user = create_user
    project = Project.objects.create(name="Query", identifier="QRY", workspace=workspace, created_by=user)
    ProjectMember.objects.create(project=project, member=user, role=20)
    other = User.objects.create(email="other@example.test", username="other")
    WorkspaceMember.objects.create(workspace=workspace, member=other, role=15)
    ProjectMember.objects.create(project=project, member=other, role=15)
    states = {
        group: State.objects.create(name=group.title(), project=project, group=group)
        for group in ("backlog", "unstarted", "started", "completed", "cancelled")
    }
    triage = State.all_state_objects.create(name="Triage", project=project, group="triage", is_triage=True)
    epic_type = IssueType.objects.create(workspace=workspace, name="Epic", is_epic=True)
    task_type = IssueType.objects.create(workspace=workspace, name="Task")
    bug = Label.objects.create(name="bug", project=project, workspace=workspace)
    module = Module.objects.create(name="M1", project=project)
    now, today = timezone.now(), timezone.now().date()
    cycles = {
        "active": Cycle.objects.create(
            name="Now", project=project, owned_by=user, start_date=now - timedelta(days=2), end_date=now + timedelta(2)
        ),
        "completed": Cycle.objects.create(
            name="Past", project=project, owned_by=user, start_date=now - timedelta(20), end_date=now - timedelta(10)
        ),
        "upcoming": Cycle.objects.create(
            name="Next", project=project, owned_by=user, start_date=now + timedelta(10), end_date=now + timedelta(20)
        ),
    }

    def make(name, **fields):
        fields.setdefault("state", states["unstarted"])
        return Issue.objects.create(name=name, project=project, **fields)

    items = {
        "epic": make(
            "Epic payments", type=epic_type, priority="high", start_date=today, target_date=today + timedelta(9)
        ),
    }
    items["child1"] = make(
        "Child one",
        parent=items["epic"],
        priority="urgent",
        start_date=today - timedelta(10),
        target_date=today - timedelta(3),
    )
    items["child2"] = make(
        "Child two", parent=items["epic"], state=states["completed"], target_date=today - timedelta(3)
    )
    items["loose"] = make("Loose task", type=task_type, priority="low", description_html="<p>the capex budget</p>")
    items["backlog"] = make("Backlog thing", state=states["backlog"], priority="medium")
    items["draft"] = make("Draft idea", is_draft=True)
    items["archived"] = make("Old done", state=states["completed"], archived_at=today)
    items["intake"] = make("Intake report", state=triage)

    def link(model, issue, **fields):
        return model.objects.create(issue=issue, project=project, workspace=workspace, **fields)

    link(IssueAssignee, items["child1"], assignee=user)
    link(IssueAssignee, items["child2"], assignee=other)
    removed = link(IssueAssignee, items["loose"], assignee=user)
    removed.delete()  # a soft-deleted assignment must not count
    link(IssueLabel, items["child1"], label=bug)
    link(ModuleIssue, items["child2"], module=module)
    link(CycleIssue, items["child1"], cycle=cycles["active"])
    link(CycleIssue, items["child2"], cycle=cycles["completed"])
    link(CycleIssue, items["loose"], cycle=cycles["upcoming"])
    link(IssueMention, items["loose"], mention=other)
    link(IssueSubscriber, items["child1"], subscriber=user)
    # loose is blocked by child1 (CE stores "A blocked_by B" as issue=A, related_issue=B)
    link(IssueRelation, items["loose"], related_issue=items["child1"], relation_type="blocked_by")
    link(IssueRelation, items["child2"], related_issue=items["loose"], relation_type="relates_to")
    link(IssueRelation, items["backlog"], related_issue=items["child1"], relation_type="duplicate")
    milestone = IntegrationMilestone.objects.create(workspace=workspace, project=project, title="Beta")
    for key in ("child1", "loose"):
        IntegrationMilestoneWorkItem.objects.create(milestone=milestone, issue=items[key], project=project)

    secret = Project.objects.create(name="Secret", identifier="SEC", workspace=workspace, created_by=other)
    ProjectMember.objects.create(project=secret, member=other, role=20)
    secret_todo = State.objects.create(name="Todo", project=secret, group="unstarted")
    secret_item = Issue.objects.create(name="Secret plan", project=secret, state=secret_todo, priority="high")

    return {
        "slug": workspace.slug,
        "workspace": workspace,
        "project": project,
        "user": user,
        "other": other,
        "states": states,
        "epic_type": epic_type,
        "task_type": task_type,
        "bug": bug,
        "module": module,
        "cycles": cycles,
        "milestone": milestone,
        "items": items,
        "secret": secret,
        "secret_item": secret_item,
    }


# ---- what the MCP server sends (plane_mcp/tools/workitem.py through plane-sdk) -------------------------------


def opt(value):
    """plane_mcp.toolkit.opt: "" and 0 mean "not given"."""
    return value if value not in ("", 0) else None


def sdk_params(**params):
    """WorkItemQueryParams / WorkItemCountQueryParams(...).model_dump(exclude_none=True), after opt()."""
    return {name: value for name, value in ((n, opt(v)) for n, v in params.items()) if value is not None}


def project_list_url(env):  # SDK work_items.list: f"{slug}/projects/{project_id}/work-items" + "/"
    return f"/api/v1/workspaces/{env['slug']}/projects/{env['project'].id}/work-items/"


def workspace_list_url(env):  # SDK work_items.list_workspace: f"{slug}/work-items" + "/"
    return f"/api/v1/workspaces/{env['slug']}/work-items/"


def count_url(env):  # SDK work_items.count_workspace: f"{slug}/work-items/count" + "/"
    return f"/api/v1/workspaces/{env['slug']}/work-items/count/"


def mcp_list(client, env, project_id="", pql="", **query):
    """`workitem list`: project list with project_id, workspace list without."""
    url = project_list_url(env) if project_id else workspace_list_url(env)
    return client.get(url, sdk_params(pql=pql, **query))


def mcp_count(client, env, project_id="", pql="", group_by="", sub_group_by=""):
    """`workitem count`: always the workspace count, with project_id folded into the PQL (_scoped_pql)."""
    scoped = pql
    if project_id:
        scope = f'project = "{project_id}"'
        scoped = f"({pql}) AND {scope}" if pql else scope
    return client.get(count_url(env), sdk_params(pql=scoped, group_by=group_by, sub_group_by=sub_group_by))


def pql_failure(pql, status_code, body):
    """plane_mcp.toolkit.paging.pql_failure: the recovery answer (with the PQL reference) or None (a crash)."""
    if not (pql and status_code == 400 and isinstance(body, dict)):
        return None
    if "pql" in body:
        return body["pql"]
    if not any(word in str(body).lower() for word in ("pql", "filter")):
        return None
    return body.get("message") or body.get("error") or body.get("detail") or body


PRIORITIES = {"urgent", "high", "medium", "low", "none"}
ENVELOPE = {
    "total_count": int,
    "next_cursor": str,
    "prev_cursor": str,
    "next_page_results": bool,
    "prev_page_results": bool,
    "count": int,
    "total_pages": int,
    "total_results": int,
}
WORK_ITEM_TYPES = {  # plane.models.work_items.WorkItem (every field optional, but typed)
    "id": (str,),
    "type_id": (str, type(None)),
    "created_at": (str, type(None)),
    "updated_at": (str, type(None)),
    "point": (int, type(None)),
    "name": (str, type(None)),
    "sequence_id": (int, type(None)),
    "sort_order": (float, int, type(None)),
    "start_date": (str, type(None)),
    "target_date": (str, type(None)),
    "is_draft": (bool, type(None)),
    "created_by": (str, type(None)),
    "project": (str, dict, type(None)),
    "workspace": (str, type(None)),
    "parent": (str, type(None)),
    "state": (str, dict, type(None)),
    "type": (str, dict, type(None)),
}


def assert_paginated_work_items(response):
    """The response validates as PaginatedWorkItemResponse."""
    assert response.status_code == 200, response.data
    body = response.json()
    for name, kind in ENVELOPE.items():
        assert isinstance(body.get(name), kind), (name, body.get(name))
    assert isinstance(body["results"], list)
    for item in body["results"]:
        for name, kinds in WORK_ITEM_TYPES.items():
            if name in item:
                assert isinstance(item[name], kinds), (name, item[name])
        if "priority" in item:
            assert item["priority"] in PRIORITIES | {None}
    return body


def assert_grouped_count(response):
    """The response validates as WorkItemGroupedCountResponse."""
    assert response.status_code == 200, response.data
    body = response.json()
    assert isinstance(body["total_count"], int)
    assert body["grouped_by"] is None or isinstance(body["grouped_by"], str)
    assert body["sub_grouped_by"] is None or isinstance(body["sub_grouped_by"], str)
    for key, entry in body["grouped_counts"].items():
        assert isinstance(key, str) and isinstance(entry["count"], int)
        for sub_key, sub in (entry.get("sub_grouped_counts") or {}).items():
            assert isinstance(sub_key, str) and isinstance(sub["count"], int)
    return body


def names(response):
    return {item["name"] for item in assert_paginated_work_items(response)["results"]}


def project_names(client, env, pql):
    return names(mcp_list(client, env, project_id=str(env["project"].id), pql=pql))


DEFAULT_SET = {"Epic payments", "Child one", "Child two", "Loose task", "Backlog thing"}


@pytest.mark.django_db
class TestMilestoneField:
    def test_milestone_operators(self, api_key_client, env):
        beta = str(env["milestone"].id)
        in_beta = {"Child one", "Loose task"}
        assert project_names(api_key_client, env, f'milestone = "{beta}"') == in_beta
        assert project_names(api_key_client, env, f'milestone IN ("{beta}")') == in_beta
        assert project_names(api_key_client, env, "milestone IS NOT NULL") == in_beta
        assert project_names(api_key_client, env, f'milestone != "{beta}"') == DEFAULT_SET - in_beta
        assert project_names(api_key_client, env, "milestone IS NULL") == DEFAULT_SET - in_beta


@pytest.mark.django_db
class TestFieldFamilies:
    def test_no_pql_keeps_the_default_list(self, api_key_client, env):
        assert names(mcp_list(api_key_client, env, project_id=str(env["project"].id))) == DEFAULT_SET

    @pytest.mark.parametrize(
        "pql,expected",
        [
            ('priority = "urgent"', {"Child one"}),
            ('priority IN ("high", "urgent")', {"Epic payments", "Child one"}),
            ('priority != "none"', {"Epic payments", "Child one", "Loose task", "Backlog thing"}),
            ('stateGroup = "completed"', {"Child two"}),
            ("stateGroup IN openStates()", DEFAULT_SET - {"Child two"}),
            ("stateGroup IN activeStates()", {"Epic payments", "Child one", "Loose task"}),
            ('stateGroup NOT IN closedStates() AND priority = "medium"', {"Backlog thing"}),
            ('title ~ "child"', {"Child one", "Child two"}),
            ('title = "loose task"', {"Loose task"}),
            ('text ~ "capex"', {"Loose task"}),
            ('NOT title ~ "child" AND NOT title ~ "epic"', {"Loose task", "Backlog thing"}),
        ],
    )
    def test_scalar_fields(self, api_key_client, env, pql, expected):
        assert project_names(api_key_client, env, pql) == expected

    def test_ids(self, api_key_client, env):
        epic = env["items"]["epic"]
        assert project_names(api_key_client, env, f'id = "QRY-{epic.sequence_id}"') == {"Epic payments"}
        assert project_names(api_key_client, env, f'id = "qry-{epic.sequence_id}"') == {"Epic payments"}
        assert project_names(api_key_client, env, f'id = "{epic.id}"') == {"Epic payments"}
        assert project_names(api_key_client, env, 'id ~ "QRY"') == DEFAULT_SET
        assert project_names(api_key_client, env, 'id ~ "SEC"') == set()

    def test_uuid_fields(self, api_key_client, env):
        states, items = env["states"], env["items"]
        assert project_names(api_key_client, env, f'state = "{states["backlog"].id}"') == {"Backlog thing"}
        assert project_names(api_key_client, env, f'type = "{env["task_type"].id}"') == {"Loose task"}
        assert project_names(api_key_client, env, "type IS NULL") == DEFAULT_SET - {"Epic payments", "Loose task"}
        assert project_names(api_key_client, env, f'project = "{env["project"].id}"') == DEFAULT_SET
        assert project_names(api_key_client, env, f'createdBy = "{env["other"].id}"') == set()
        assert project_names(api_key_client, env, f'label = "{env["bug"].id}"') == {"Child one"}
        assert project_names(api_key_client, env, "label IS NOT EMPTY") == {"Child one"}
        assert project_names(api_key_client, env, f'module = "{env["module"].id}"') == {"Child two"}
        assert project_names(api_key_client, env, f'mention = "{env["other"].id}"') == {"Loose task"}
        assert project_names(api_key_client, env, "subscriber = currentUser()") == {"Child one"}
        assert items  # fixture sanity

    def test_users(self, api_key_client, env):
        assert project_names(api_key_client, env, "assignee = currentUser()") == {"Child one"}
        assert project_names(api_key_client, env, f'assignee = "{env["other"].id}"') == {"Child two"}
        assert project_names(api_key_client, env, f'assignee IN membersOf("project:{env["project"].id}")') == {
            "Child one",
            "Child two",
        }
        assert project_names(api_key_client, env, "assignee IN workspaceMembers()") == {"Child one", "Child two"}
        # != keeps unassigned items; the soft-deleted assignment on "Loose task" doesn't count
        assert project_names(api_key_client, env, "assignee != currentUser()") == DEFAULT_SET - {"Child one"}
        assert project_names(api_key_client, env, "assignee IS EMPTY") == DEFAULT_SET - {"Child one", "Child two"}
        assert project_names(api_key_client, env, "hasNoAssignee()") == DEFAULT_SET - {"Child one", "Child two"}

    def test_cycles(self, api_key_client, env):
        cycles = env["cycles"]
        assert project_names(api_key_client, env, "cycle IN activeCycle()") == {"Child one"}
        assert project_names(api_key_client, env, "cycle = completedCycles()") == {"Child two"}
        assert project_names(api_key_client, env, "cycle IN upcomingCycles()") == {"Loose task"}
        assert project_names(api_key_client, env, f'cycle NOT IN ("{cycles["active"].id}")') == DEFAULT_SET - {
            "Child one"
        }
        assert project_names(api_key_client, env, "cycle IS NULL") == {"Epic payments", "Backlog thing"}

    def test_dates(self, api_key_client, env):
        today = timezone.now().date()
        assert project_names(api_key_client, env, "isOverdue()") == {"Child one"}  # Child two is completed
        assert project_names(api_key_client, env, "dueDate < today()") == {"Child one", "Child two"}
        assert project_names(api_key_client, env, "dueDate BETWEEN daysAgo(7) AND today()") == {
            "Child one",
            "Child two",
        }
        assert project_names(api_key_client, env, "dueDate > daysFromNow(7)") == {"Epic payments"}
        assert project_names(api_key_client, env, f'startDate = "{today.isoformat()}"') == {"Epic payments"}
        assert project_names(api_key_client, env, "startDate <= weeksAgo(1)") == {"Child one"}
        assert project_names(api_key_client, env, "dueDate IS NULL") == {"Loose task", "Backlog thing"}
        assert project_names(api_key_client, env, "hasStartAndDueDates()") == {"Epic payments", "Child one"}
        assert (
            project_names(api_key_client, env, "createdAt >= startOfDay() AND createdAt <= endOfDay()") == DEFAULT_SET
        )
        assert project_names(api_key_client, env, "createdAt = today()") == DEFAULT_SET
        assert project_names(api_key_client, env, "createdAt < today()") == set()
        assert project_names(api_key_client, env, "updatedAt > now()") == set()
        assert project_names(api_key_client, env, "createdAt >= monthsAgo(1) AND createdAt <= monthsFromNow(1)") == (
            DEFAULT_SET
        )
        for function in ("startOfWeek", "startOfMonth", "startOfYear"):
            assert project_names(api_key_client, env, f"createdAt >= {function}()") == DEFAULT_SET
        for function in ("endOfWeek", "endOfMonth", "endOfYear"):
            assert project_names(api_key_client, env, f"createdAt <= {function}()") == DEFAULT_SET
        assert project_names(api_key_client, env, "createdAt NOT BETWEEN weeksAgo(2) AND weeksFromNow(2)") == set()

    def test_user_timezone_decides_the_day(self, env):
        user, item = env["user"], env["items"]["loose"]
        instant = datetime(2026, 1, 1, 12, 0, tzinfo=dt_timezone.utc)  # 2026-01-02 02:00 in Kiritimati (+14)
        Issue.objects.filter(pk=item.pk).update(created_at=instant)

        def matches(tz):
            user.user_timezone = tz
            compiled = compile_pql('createdAt = "2026-01-02"', user=user, workspace=env["workspace"], now=instant)
            return compiled.work_items().filter(pk=item.pk).exists()

        assert matches("Pacific/Kiritimati") and not matches("UTC")

    def test_structural_predicates(self, api_key_client, env):
        assert project_names(api_key_client, env, "isTopLevel()") == DEFAULT_SET - {"Child one", "Child two"}
        assert project_names(api_key_client, env, "isSubWorkItem()") == {"Child one", "Child two"}
        assert project_names(api_key_client, env, "hasChildren()") == {"Epic payments"}
        assert project_names(api_key_client, env, "hasNoLabel() AND isSubWorkItem()") == {"Child two"}

    def test_draft_archived_intake_broaden_the_set(self, api_key_client, env):
        assert project_names(api_key_client, env, "isDraft()") == {"Draft idea"}
        assert project_names(api_key_client, env, "isDraft = true") == {"Draft idea"}
        assert project_names(api_key_client, env, "isArchived()") == {"Old done"}
        assert project_names(api_key_client, env, "isArchived = false") == DEFAULT_SET
        assert project_names(api_key_client, env, "isIntake()") == {"Intake report"}
        assert project_names(api_key_client, env, 'isDraft() OR title = "Old done"') == {"Draft idea"}
        assert project_names(api_key_client, env, 'NOT isIntake() AND priority = "urgent"') == {"Child one"}


@pytest.mark.django_db
class TestRelations:
    def key(self, item):
        return f"QRY-{item.sequence_id}"

    def test_relation_functions(self, api_key_client, env):
        items = env["items"]
        child1 = self.key(items["child1"])
        assert project_names(api_key_client, env, f'childOf("{self.key(items["epic"])}")') == {"Child one", "Child two"}
        assert project_names(api_key_client, env, f'childOf("{items["epic"].id}")') == {"Child one", "Child two"}
        assert project_names(api_key_client, env, f'parentOf("{child1}")') == {"Epic payments"}
        assert project_names(api_key_client, env, f'parentOf("{self.key(items["epic"])}")') == set()
        # loose is blocked by child1: blockedBy(child1) = items child1 blocks; blocks(loose) = its blockers
        assert project_names(api_key_client, env, f'blockedBy("{child1}")') == {"Loose task"}
        assert project_names(api_key_client, env, f'blocks("{self.key(items["loose"])}")') == {"Child one"}
        assert project_names(api_key_client, env, f'blocks("{child1}")') == set()
        assert project_names(api_key_client, env, f'linkedTo("{self.key(items["loose"])}")') == {"Child two"}
        assert project_names(api_key_client, env, f'linkedTo("{self.key(items["child2"])}")') == {"Loose task"}
        assert project_names(api_key_client, env, f'duplicateOf("{child1}")') == {"Backlog thing"}
        assert project_names(api_key_client, env, f'duplicateOf("{self.key(items["backlog"])}")') == {"Child one"}

    def test_unknown_or_invisible_targets_are_400(self, api_key_client, env):
        for target in ("QRY-999", f"SEC-{env['secret_item'].sequence_id}"):
            response = mcp_list(api_key_client, env, project_id=str(env["project"].id), pql=f'childOf("{target}")')
            assert response.status_code == 400 and "was not found" in response.data["pql"]


@pytest.mark.django_db
class TestEpicRecipe:
    """plane_mcp/instructions.py steps 3 and 5, sent exactly as `workitem list` sends them."""

    def test_list_epics_then_children(self, api_key_client, env):
        project_id = str(env["project"].id)
        epics = mcp_list(api_key_client, env, project_id=project_id, pql=f'type = "{env["epic_type"].id}"')
        body = assert_paginated_work_items(epics)
        assert [item["name"] for item in body["results"]] == ["Epic payments"] and body["total_count"] == 1
        epic = body["results"][0]
        identifier = f"QRY-{epic['sequence_id']}"
        children = mcp_list(api_key_client, env, project_id=project_id, pql=f'childOf("{identifier}")')
        assert names(children) == {"Child one", "Child two"}
        assert names(mcp_list(api_key_client, env, project_id=project_id, pql="isEpic()")) == {"Epic payments"}
        assert names(mcp_list(api_key_client, env, pql="isEpic() AND hasChildren()")) == {"Epic payments"}

    def test_type_named_epic_counts_as_epic(self, api_key_client, env):
        named = IssueType.objects.create(workspace=env["workspace"], name="epic", is_epic=False)
        Issue.objects.filter(pk=env["items"]["backlog"].pk).update(type=named)
        assert project_names(api_key_client, env, "isEpic()") == {"Epic payments", "Backlog thing"}


@pytest.mark.django_db
class TestListsThroughTheTool:
    def test_project_list_paging_fields_expand(self, api_key_client, env):
        project_id, pql = str(env["project"].id), "stateGroup IN openStates()"
        seen, cursor = [], ""
        for _ in range(5):
            body = assert_paginated_work_items(
                mcp_list(
                    api_key_client,
                    env,
                    project_id=project_id,
                    pql=pql,
                    per_page=2,
                    cursor=cursor,
                    order_by="sequence_id",
                    fields="id,name,priority,sequence_id",
                )
            )
            assert body["total_count"] == 4 and body["total_results"] == 4
            assert all(set(item) <= {"id", "name", "priority", "sequence_id"} for item in body["results"])
            seen += [item["name"] for item in body["results"]]
            if not body["next_page_results"]:
                break
            cursor = body["next_cursor"]
        assert len(seen) == 4 and set(seen) == DEFAULT_SET - {"Child two"}

        expanded = assert_paginated_work_items(
            mcp_list(api_key_client, env, project_id=project_id, pql='priority = "urgent"', expand="assignees,labels")
        )["results"]
        assert [assignee["id"] for assignee in expanded[0]["assignees"]] == [str(env["user"].id)]
        assert [label["name"] for label in expanded[0]["labels"]] == ["bug"]

    def test_workspace_list_never_leaks_non_member_projects(self, api_key_client, env):
        everything = names(mcp_list(api_key_client, env))
        assert everything == DEFAULT_SET
        assert names(mcp_list(api_key_client, env, pql='priority = "high"')) == {"Epic payments"}
        assert names(mcp_list(api_key_client, env, pql=f'project = "{env["secret"].id}"')) == set()

        other_client, _ = client_for(env["workspace"], "secretkeeper", 20, projects=[env["secret"]])
        assert names(mcp_list(other_client, env)) == {"Secret plan"}

    def test_workspace_list_guest_rules(self, api_key_client, env):
        project = env["project"]
        guest_client, guest = client_for(env["workspace"], "guest", 5, projects=[project])
        mine = Issue.objects.create(name="Guest report", project=project, state=env["states"]["backlog"])
        Issue.objects.filter(pk=mine.pk).update(created_by=guest)
        assert names(mcp_list(guest_client, env)) == {"Guest report"}
        Project.objects.filter(pk=project.pk).update(guest_view_all_features=True)
        assert names(mcp_list(guest_client, env)) == DEFAULT_SET | {"Guest report"}

    def test_workspace_list_paging(self, api_key_client, env):
        body = assert_paginated_work_items(mcp_list(api_key_client, env, pql="isTopLevel()", per_page=2))
        assert body["total_count"] == 3 and body["count"] == 2 and body["next_page_results"] is True
        rest = assert_paginated_work_items(
            mcp_list(api_key_client, env, pql="isTopLevel()", per_page=2, cursor=body["next_cursor"])
        )
        assert {i["name"] for i in body["results"] + rest["results"]} == {
            "Epic payments",
            "Loose task",
            "Backlog thing",
        }

    def test_non_member_of_workspace_is_refused(self, env):
        outsider = User.objects.create(email="out@example.test", username="out")
        token = APIToken.objects.create(user=outsider, label="out")
        client = APIClient()
        client.credentials(HTTP_X_API_KEY=token.token)
        assert client.get(workspace_list_url(env)).status_code in (403, 404)
        assert client.get(count_url(env)).status_code in (403, 404)


@pytest.mark.django_db
class TestCount:
    def test_total_without_grouping(self, api_key_client, env):
        body = assert_grouped_count(mcp_count(api_key_client, env))
        assert body == {"grouped_by": None, "sub_grouped_by": None, "total_count": 5, "grouped_counts": {}}
        assert assert_grouped_count(mcp_count(api_key_client, env, pql='priority = "high"'))["total_count"] == 1

    def test_project_scope_and_visibility(self, api_key_client, env):
        assert (
            assert_grouped_count(mcp_count(api_key_client, env, project_id=str(env["secret"].id)))["total_count"] == 0
        )
        body = mcp_count(api_key_client, env, project_id=str(env["project"].id), pql="isSubWorkItem()")
        assert assert_grouped_count(body)["total_count"] == 2

    def test_group_by(self, api_key_client, env):
        by_priority = assert_grouped_count(mcp_count(api_key_client, env, group_by="priority"))
        assert by_priority["grouped_by"] == "priority"
        assert {k: v["count"] for k, v in by_priority["grouped_counts"].items()} == {
            "high": 1,
            "urgent": 1,
            "none": 1,
            "low": 1,
            "medium": 1,
        }
        by_group = assert_grouped_count(mcp_count(api_key_client, env, group_by="state__group"))["grouped_counts"]
        assert {k: v["count"] for k, v in by_group.items()} == {"unstarted": 3, "completed": 1, "backlog": 1}
        by_label = assert_grouped_count(mcp_count(api_key_client, env, group_by="labels__id"))["grouped_counts"]
        assert {k: v["count"] for k, v in by_label.items()} == {str(env["bug"].id): 1, "None": 4}
        by_assignee = assert_grouped_count(mcp_count(api_key_client, env, group_by="assignees__id"))["grouped_counts"]
        assert {k: v["count"] for k, v in by_assignee.items()} == {
            str(env["user"].id): 1,
            str(env["other"].id): 1,
            "None": 3,
        }
        by_due = assert_grouped_count(mcp_count(api_key_client, env, group_by="target_date"))["grouped_counts"]
        assert by_due[(timezone.now().date() - timedelta(3)).isoformat()]["count"] == 2 and by_due["None"]["count"] == 2

    @pytest.mark.parametrize(
        "key",
        [
            "state_id",
            "project_id",
            "type_id",
            "issue_module__module_id",
            "cycle_id",
            "created_by",
            "start_date",
            "milestone_id",
        ],
    )
    def test_every_supported_key_answers(self, api_key_client, env, key):
        body = assert_grouped_count(mcp_count(api_key_client, env, group_by=key))
        assert sum(entry["count"] for entry in body["grouped_counts"].values()) == 5

    def test_sub_group_by(self, api_key_client, env):
        body = assert_grouped_count(
            mcp_count(
                api_key_client, env, pql="stateGroup IN openStates()", group_by="state__group", sub_group_by="priority"
            )
        )
        assert body["sub_grouped_by"] == "priority" and body["total_count"] == 4
        assert body["grouped_counts"] == {
            "unstarted": {
                "count": 3,
                "sub_grouped_counts": {"high": {"count": 1}, "urgent": {"count": 1}, "low": {"count": 1}},
            },
            "backlog": {"count": 1, "sub_grouped_counts": {"medium": {"count": 1}}},
        }

    def test_group_by_milestone(self, api_key_client, env):
        body = assert_grouped_count(mcp_count(api_key_client, env, group_by="milestone_id"))
        assert body["grouped_counts"] == {str(env["milestone"].id): {"count": 2}, "None": {"count": 3}}

    def test_unsupported_and_invalid_grouping(self, api_key_client, env):
        response = mcp_count(api_key_client, env, group_by="release_work_items__release_id")
        assert response.status_code == 400 and "not supported on this Plane edition" in response.data["group_by"]
        response = mcp_count(api_key_client, env, group_by="priority", sub_group_by="release_work_items__release_id")
        assert response.status_code == 400 and "release" in response.data["sub_group_by"]
        assert mcp_count(api_key_client, env, group_by="name").status_code == 400
        assert api_key_client.get(count_url(env), {"sub_group_by": "priority"}).status_code == 400


@pytest.mark.django_db
class TestErrorsReachTheAgent:
    @pytest.mark.parametrize(
        "pql,fragment",
        [
            ("priority =", "Expected a value after = for priority"),
            ('priority = "highest"', '"highest" is not a valid priority'),
            ('state = "Todo"', 'state expects a UUID, got "Todo" -- look it up with `state list`'),
            ('dueDate < "next week"', '"next week" is not a valid date'),
            ('dueDate ~ "2025"', "Operator ~ is not supported for dueDate"),
            ("assignee = activeCycle()", "activeCycle() returns cycles"),
            ("daysAgo(3) = dueDate", "daysAgo() is a value"),
            ('stateGroup = "triage"', "use isIntake()"),
            ('cycle = "abc"', "cycle expects a UUID"),
            ("dueDate > daysAgo()", "daysAgo() takes one whole number"),
            ('teamspaceProject = "0b2d3c3e-8a43-4c1b-9b1e-0f6d1d0e0a11"', "teamspaceProject field is not supported"),
            ('assignee IN membersOf("teamspace:0b2d3c3e-8a43-4c1b-9b1e-0f6d1d0e0a11")', "teamspace"),
            ('cf["0b2d3c3e-8a43-4c1b-9b1e-0f6d1d0e0a11"] = "x"', "Custom properties"),
        ],
    )
    def test_bad_pql_becomes_a_recoverable_400(self, api_key_client, env, pql, fragment):
        for response in (
            mcp_list(api_key_client, env, project_id=str(env["project"].id), pql=pql),
            mcp_list(api_key_client, env, pql=pql),
            mcp_count(api_key_client, env, pql=pql),
        ):
            assert response.status_code == 400
            body = response.json()
            recovered = pql_failure(pql, response.status_code, body)
            assert isinstance(recovered, str) and fragment in recovered, body
            assert body["error"].startswith("Invalid PQL: ")

    def test_count_scoping_keeps_positions_meaningful(self, api_key_client, env):
        response = mcp_count(api_key_client, env, project_id=str(env["project"].id), pql="priority =")
        assert response.status_code == 400 and response.json()["position"] == 12  # inside "(priority =) AND …"

    def test_structured_filters_are_still_refused(self, api_key_client, env):
        for url in (project_list_url(env), workspace_list_url(env), count_url(env)):
            response = api_key_client.get(url, {"filters": '{"priority":"urgent"}'})
            assert response.status_code == 400 and "pql" in response.json()["filters"]
            assert pql_failure("x", 400, response.json())  # the tool would still recover


@pytest.mark.django_db
def test_compiler_rejects_unknown_relation_argument(env):
    with pytest.raises(PQLError) as caught:
        compile_pql('childOf("not an id")', user=env["user"], workspace=env["workspace"])
    assert "is not a work item id" in caught.value.message and caught.value.position == 9
