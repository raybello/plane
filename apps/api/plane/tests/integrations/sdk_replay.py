# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Replay plane-sdk calls against the test client, the way the SDK's BaseResource sends and reads them.

`call` builds the URL as `BaseResource._build_url` does (`/api/v1/workspaces/` + the endpoint stripped of
slashes + a trailing slash), sends the JSON body (already `model_dump(exclude_none=True)`), and reads the
answer as `_handle_response` does: 204 or an empty body is None, other 2xx is the JSON, anything else raises
`SdkHttpError` (the SDK's HttpError). `check` validates a response against a copy of an SDK model's fields.
"""

import json

BASE = "/api/v1/workspaces/"


class SdkHttpError(Exception):
    def __init__(self, status_code, response):
        super().__init__(f"HTTP {status_code}: {response}")
        self.status_code = status_code
        self.response = response


def url(endpoint: str) -> str:
    endpoint = endpoint.strip("/")
    return f"{BASE}{endpoint}/" if endpoint else BASE


def call(client, method: str, endpoint: str, data=None, params=None):
    path = url(endpoint)
    if method == "get":
        response = client.get(path, params or None)
    else:
        assert not params, "the replayed SDK calls only send query params on GET"
        # requests sends `json=None` as no body at all.
        body = json.dumps(data) if data is not None else ""
        response = getattr(client, method)(path, body, content_type="application/json")
    if response.status_code == 204:
        return None
    if 200 <= response.status_code < 300:
        if not response.content:
            return None
        assert "application/json" in response["Content-Type"].lower()
        return response.json()
    try:
        payload = response.json()
    except ValueError:
        payload = response.content.decode()
    raise SdkHttpError(response.status_code, payload)


OPT_STR = (str, type(None))
OPT_BOOL = (bool, type(None))
OPT_INT = (int, type(None))

# Copies of the SDK's pydantic models: field -> (allowed types, required).
WORK_ITEM_TYPE = {
    "id": (OPT_STR, False),
    "deleted_at": (OPT_STR, False),
    "project_ids": ((list, type(None)), False),
    "created_at": (OPT_STR, False),
    "updated_at": (OPT_STR, False),
    "name": ((str,), True),
    "description": (OPT_STR, False),
    "is_epic": (OPT_BOOL, False),
    "is_default": (OPT_BOOL, False),
    "is_active": (OPT_BOOL, False),
    "level": (OPT_INT, False),
    "external_source": (OPT_STR, False),
    "external_id": (OPT_STR, False),
    "created_by": (OPT_STR, False),
    "updated_by": (OPT_STR, False),
    "workspace": (OPT_STR, False),
}
PROJECT_FEATURE = {
    name: (OPT_BOOL, False)
    for name in (
        "epics",
        "modules",
        "cycles",
        "views",
        "pages",
        "intakes",
        "work_item_types",
        "workflows",
        "parallel_cycles",
        "project_updates",
    )
}
WORKSPACE_FEATURE = {
    name: (OPT_BOOL, False)
    for name in (
        "project_grouping",
        "initiatives",
        "teams",
        "customers",
        "wiki",
        "pi",
        "work_item_types",
        "releases",
        "states_owned_by_workspace",
    )
}
MILESTONE = {
    "id": (OPT_STR, False),
    "title": ((str,), True),
    "target_date": (OPT_STR, False),
    "external_source": (OPT_STR, False),
    "external_id": (OPT_STR, False),
    "created_at": (OPT_STR, False),
    "updated_at": (OPT_STR, False),
}
MILESTONE_WORK_ITEM = {"id": (OPT_STR, False), "issue": (OPT_STR, False), "milestone": (OPT_STR, False)}
PAGINATED = {
    "grouped_by": (OPT_STR, False),
    "sub_grouped_by": (OPT_STR, False),
    "total_count": ((int,), True),
    "next_cursor": ((str,), True),
    "prev_cursor": ((str,), True),
    "next_page_results": ((bool,), True),
    "prev_page_results": ((bool,), True),
    "count": ((int,), True),
    "total_pages": ((int,), True),
    "total_results": ((int,), True),
    "extra_stats": (OPT_STR, False),
    "results": ((list,), True),
}


def check(data, model):
    """Assert `data` would validate against the SDK model (strictly: no coercion relied on)."""
    assert isinstance(data, dict), data
    for field, (types, required) in model.items():
        if required:
            assert field in data, f"missing required {field}: {data}"
        if field in data:
            value = data[field]
            # bool is an int subclass; pydantic wouldn't take True for an int field strictly either.
            ok = isinstance(value, types) and not (isinstance(value, bool) and bool not in types)
            assert ok, f"{field}={value!r} isn't {types}"
    return data


def check_page(data, item_model):
    check(data, PAGINATED)
    for row in data["results"]:
        check(row, item_model)
    return data
