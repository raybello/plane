# Plane GitHub Development MCP Tools

This module (`apps/api/plane/integrations/mcp/`) exposes Plane's GitHub development endpoints (F8.1) as standard Model Context Protocol (MCP) tools (F8.2). It is pure Python with no third-party dependencies and runs alongside the upstream `plane-mcp-server` without modifying it.

## Available tools

| Tool                     | Description                                                                                                                |
| ------------------------ | -------------------------------------------------------------------------------------------------------------------------- |
| `list_development_items` | List linked GitHub pull requests (state, reviews, checks, diff stats, previews), branches, and commits for a work item.    |
| `link_pr`                | Link a GitHub pull request (by `url`, or by `repository` + `number`) or a branch (`repository` + `branch`) to a work item. |
| `get_branch_name`        | Return the formatted git branch name and active template for a work item.                                                  |

## Required environment variables

| Variable             | Example                    | Description                                                            |
| -------------------- | -------------------------- | ---------------------------------------------------------------------- |
| `PLANE_API_HOST_URL` | `https://<your-plane-url>` | Base URL of your self-hosted Plane instance.                           |
| `PLANE_API_KEY`      | `plane_api_...`            | Plane personal API token (created in Workspace Settings → API Tokens). |

## Running as an MCP stdio server

You can configure this server alongside `plane-mcp-server` in Claude Desktop, Cursor, or any MCP client that supports stdio servers:

```json
{
  "mcpServers": {
    "plane-development": {
      "command": "python3",
      "args": ["-m", "plane.integrations.mcp.server"],
      "cwd": "/path/to/plane/apps/api",
      "env": {
        "PLANE_API_HOST_URL": "https://<your-plane-url>",
        "PLANE_API_KEY": "plane_api_your_token_here"
      }
    }
  }
}
```

## Optional FastMCP integration

If you run a custom Python FastMCP server (`mcp.server.fastmcp.FastMCP`), you can register the three tools directly:

```python
from mcp.server.fastmcp import FastMCP
from plane.integrations.mcp import PlaneDevelopmentClient, register_with_fastmcp

mcp = FastMCP("plane-development")
register_with_fastmcp(mcp, client=PlaneDevelopmentClient())
```

## Backing REST API endpoints (F8.1)

All requests authenticate with the standard `X-API-Key` header:

- `GET /api/v1/workspaces/<slug>/projects/<project_id>/work-items/<work_item_id>/development/`
- `POST /api/v1/workspaces/<slug>/projects/<project_id>/work-items/<work_item_id>/development/links/`
- `DELETE /api/v1/workspaces/<slug>/projects/<project_id>/work-items/<work_item_id>/development/links/<link_id>/`
- `GET /api/v1/workspaces/<slug>/projects/<project_id>/work-items/<work_item_id>/development/branch-name/`

## Compatibility with the upstream `plane-mcp-server`

The upstream Plane MCP server (`plane-mcp-server` / `plane-sdk`) is written against Plane Cloud. One route it uses for a core feature was missing on CE and is now provided:

- `PATCH /api/v1/workspaces/<slug>/projects/<project_id>/intake-issues/<issue_id>/status/` handles triage decisions (`status`: -2 pending, -1 declined, 0 snoozed with `snoozed_till`, 1 accepted, 2 duplicate with `duplicate_to`). The MCP `intake update` action sends every status change here, so before this route existed CE answered 404 ("not found") to every accept. Only the triage fields are applied. `<issue_id>` may be the work item id (the `issue` field of an intake record) or the intake record's own id.

Tools for Plane Cloud/commercial features (customers, initiatives, releases, milestones, workflows, custom work item types and others) have no CE backend and still return 404.
