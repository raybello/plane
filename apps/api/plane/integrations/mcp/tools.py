# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""MCP tool schemas, dispatch handlers, and optional FastMCP registration (F8.2)."""

from typing import Any, Dict, List, Optional

from plane.integrations.mcp.client import PlaneDevelopmentClient

TOOL_DEFINITIONS: List[Dict[str, Any]] = [
    {
        "name": "list_development_items",
        "description": (
            "List GitHub pull requests, branches, and commits linked to a Plane work item, "
            "including PR state, reviews, CI checks, diff stats, and preview deployments."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_slug": {"type": "string", "description": "Plane workspace slug."},
                "project_id": {"type": "string", "description": "Plane project UUID."},
                "work_item_id": {"type": "string", "description": "Plane work item (issue) UUID."},
            },
            "required": ["workspace_slug", "project_id", "work_item_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "link_pr",
        "description": (
            "Link a GitHub pull request (by URL, or by repository + PR number) or branch to a Plane work item."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_slug": {"type": "string", "description": "Plane workspace slug."},
                "project_id": {"type": "string", "description": "Plane project UUID."},
                "work_item_id": {"type": "string", "description": "Plane work item (issue) UUID."},
                "url": {
                    "type": "string",
                    "description": "Full GitHub pull request URL (e.g. https://github.com/org/repo/pull/42).",
                },
                "repository": {
                    "type": "string",
                    "description": "Repository full name (owner/repo), used with 'number' or 'branch'.",
                },
                "number": {
                    "type": "integer",
                    "description": "Pull request number, used with 'repository'.",
                },
                "branch": {
                    "type": "string",
                    "description": "Git branch name to link, used with 'repository'.",
                },
                "link_type": {
                    "type": "string",
                    "enum": ["closes", "contributes", "relates"],
                    "default": "closes",
                    "description": "Relationship between the PR/branch and the work item.",
                },
            },
            "required": ["workspace_slug", "project_id", "work_item_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_branch_name",
        "description": "Generate the formatted git branch name for a Plane work item using workspace/user templates.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_slug": {"type": "string", "description": "Plane workspace slug."},
                "project_id": {"type": "string", "description": "Plane project UUID."},
                "work_item_id": {"type": "string", "description": "Plane work item (issue) UUID."},
            },
            "required": ["workspace_slug", "project_id", "work_item_id"],
            "additionalProperties": False,
        },
    },
]


def _require_str(arguments: Dict[str, Any], key: str) -> str:
    value = arguments.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Missing required string argument '{key}'.")
    return value.strip()


def call_tool(
    name: str,
    arguments: Optional[Dict[str, Any]] = None,
    *,
    client: Optional[PlaneDevelopmentClient] = None,
) -> Dict[str, Any]:
    """Validate arguments and execute one of the Plane GitHub development MCP tools."""
    args = arguments or {}
    if not isinstance(args, dict):
        raise ValueError("Tool arguments must be a JSON object.")

    api = client or PlaneDevelopmentClient()

    if name == "list_development_items":
        return api.list_development_items(
            workspace_slug=_require_str(args, "workspace_slug"),
            project_id=_require_str(args, "project_id"),
            work_item_id=_require_str(args, "work_item_id"),
        )

    if name == "link_pr":
        workspace_slug = _require_str(args, "workspace_slug")
        project_id = _require_str(args, "project_id")
        work_item_id = _require_str(args, "work_item_id")
        url = args.get("url")
        repository = args.get("repository")
        number = args.get("number")
        branch = args.get("branch")
        link_type = str(args.get("link_type") or "closes").strip()

        if link_type not in ("closes", "contributes", "relates"):
            raise ValueError("link_type must be one of: closes, contributes, relates.")
        if not url and not (repository and (number is not None or branch)):
            raise ValueError("Provide 'url', or 'repository' with 'number' or 'branch'.")

        return api.link_pr(
            workspace_slug=workspace_slug,
            project_id=project_id,
            work_item_id=work_item_id,
            url=str(url).strip() if url else None,
            repository=str(repository).strip() if repository else None,
            number=int(number) if number is not None else None,
            branch=str(branch).strip() if branch else None,
            link_type=link_type,
        )

    if name == "get_branch_name":
        return api.get_branch_name(
            workspace_slug=_require_str(args, "workspace_slug"),
            project_id=_require_str(args, "project_id"),
            work_item_id=_require_str(args, "work_item_id"),
        )

    raise ValueError(f"Unknown tool: {name}")


def register_with_fastmcp(mcp_app: Any, client: Optional[PlaneDevelopmentClient] = None) -> None:
    """Register the three development tools onto an optional FastMCP server instance."""
    api = client or PlaneDevelopmentClient()

    @mcp_app.tool(
        name="list_development_items",
        description=TOOL_DEFINITIONS[0]["description"],
    )
    def list_development_items(workspace_slug: str, project_id: str, work_item_id: str) -> Dict[str, Any]:
        return call_tool(
            "list_development_items",
            {"workspace_slug": workspace_slug, "project_id": project_id, "work_item_id": work_item_id},
            client=api,
        )

    @mcp_app.tool(
        name="link_pr",
        description=TOOL_DEFINITIONS[1]["description"],
    )
    def link_pr(
        workspace_slug: str,
        project_id: str,
        work_item_id: str,
        url: Optional[str] = None,
        repository: Optional[str] = None,
        number: Optional[int] = None,
        branch: Optional[str] = None,
        link_type: str = "closes",
    ) -> Dict[str, Any]:
        return call_tool(
            "link_pr",
            {
                "workspace_slug": workspace_slug,
                "project_id": project_id,
                "work_item_id": work_item_id,
                "url": url,
                "repository": repository,
                "number": number,
                "branch": branch,
                "link_type": link_type,
            },
            client=api,
        )

    @mcp_app.tool(
        name="get_branch_name",
        description=TOOL_DEFINITIONS[2]["description"],
    )
    def get_branch_name(workspace_slug: str, project_id: str, work_item_id: str) -> Dict[str, Any]:
        return call_tool(
            "get_branch_name",
            {"workspace_slug": workspace_slug, "project_id": project_id, "work_item_id": work_item_id},
            client=api,
        )
