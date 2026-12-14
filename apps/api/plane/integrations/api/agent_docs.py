# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""GET /api/integrations/openapi.json and /api/integrations/llms.txt (AGENT_PLAN E3).

Both are public documentation: they describe routes, not data, and every route still needs an API key.
"""

from django.http import HttpResponse, JsonResponse
from django.views.decorators.http import require_GET

from plane.integrations.github.app_setup import plane_base_url
from plane.integrations.agents.openapi import document, llms_txt

CACHE = "public, max-age=300"


@require_GET
def openapi_json(request):
    response = JsonResponse(document(plane_base_url()), json_dumps_params={"indent": 2})
    response["Cache-Control"] = CACHE
    return response


@require_GET
def llms(request):
    response = HttpResponse(llms_txt(plane_base_url()), content_type="text/plain; charset=utf-8")
    response["Cache-Control"] = CACHE
    return response
