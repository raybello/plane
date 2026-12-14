# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""AGENT_PLAN E3: the agent OpenAPI document matches the real routes, and the docs are served."""

import re
import uuid

import pytest
from django.test import Client
from django.urls import Resolver404, resolve

from plane.integrations.agents.openapi import document, llms_txt
from plane.integrations.api.public import urlpatterns as integration_v1_patterns

HTTP_METHODS = {"get", "post", "put", "patch", "delete"}


def _openapi_path(route: str) -> str:
    return "/api/v1/" + re.sub(r"<(?:\w+:)?(\w+)>", r"{\1}", route)


def _methods(pattern) -> set:
    view = pattern.callback
    initkwargs = getattr(view, "view_initkwargs", {}) or {}
    names = initkwargs.get("http_method_names") or getattr(view.view_class, "http_method_names", [])
    return {name for name in names if name in HTTP_METHODS and hasattr(view.view_class, name)}


def _concrete(path: str) -> str:
    sample = str(uuid.uuid4())
    return re.sub(
        r"\{(\w+)\}",
        lambda m: "ws" if m.group(1) == "slug" else ("SBX-1" if m.group(1) in ("work_item", "agent") else sample),
        path,
    )


class TestOpenAPIDocument:
    def test_every_integration_v1_route_is_documented(self):
        paths = document()["paths"]
        missing = []
        for pattern in integration_v1_patterns:
            path = _openapi_path(str(pattern.pattern))
            documented = set(paths.get(path, {}))
            for method in _methods(pattern):
                if method not in documented:
                    missing.append(f"{method.upper()} {path}")
        assert missing == [], "Document these routes in plane/integrations/agents/openapi.py"

    def test_every_documented_path_resolves(self):
        for path in document()["paths"]:
            try:
                match = resolve(_concrete(path))
            except Resolver404:
                pytest.fail(f"{path} doesn't resolve")
            assert match.func is not None

    def test_shape(self):
        doc = document("https://plane.example.test/")
        assert doc["openapi"].startswith("3.")
        assert doc["servers"] == [{"url": "https://plane.example.test"}]
        for path, item in doc["paths"].items():
            for method, op in item.items():
                assert method in HTTP_METHODS, path
                assert op["summary"] and op["description"] and op["responses"], f"{method} {path}"
                declared = {p["name"] for p in op.get("parameters", []) if p["in"] == "path"}
                assert declared == set(re.findall(r"\{(\w+)\}", path)), f"{method} {path} path parameters"

    def test_llms_txt_mentions_the_workflow(self):
        text = llms_txt("https://plane.example.test")
        for needle in ("/context/", "/development/start/", "/preview-links/", "Plane: closes", "openapi.json", "/mcp/"):
            assert needle in text
        assert "<your-plane-url>" in llms_txt("")


@pytest.mark.django_db
class TestServed:
    def test_openapi_and_llms_are_public(self):
        client = Client()
        response = client.get("/api/integrations/openapi.json")
        assert response.status_code == 200
        assert response.json()["info"]["title"]
        response = client.get("/api/integrations/llms.txt")
        assert response.status_code == 200
        assert response["Content-Type"].startswith("text/plain")
        assert client.post("/api/integrations/llms.txt").status_code == 405
