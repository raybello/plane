# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Minimal MCP JSON-RPC 2.0 stdio server exposing Plane's GitHub development tools (F8.2).

Run with:
    PLANE_API_HOST_URL=https://<your-plane-url> PLANE_API_KEY=plane_api_... \
        python -m plane.integrations.mcp.server
"""

import json
import sys
from typing import Any, Dict, Optional, TextIO

from plane.integrations.mcp.client import PlaneAPIError, PlaneDevelopmentClient
from plane.integrations.mcp.tools import TOOL_DEFINITIONS, call_tool

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "plane-development-mcp", "version": "1.0.0"}


class MCPServer:
    """Zero-dependency MCP JSON-RPC 2.0 request dispatcher and stdio loop."""

    def __init__(self, client: Optional[PlaneDevelopmentClient] = None):
        self.client = client or PlaneDevelopmentClient()

    def handle_message(self, message: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return self._error(None, -32600, "Invalid Request")

        msg_id = message.get("id")
        method = message.get("method")
        params = message.get("params") or {}

        # Notifications have no id and expect no response.
        if method == "notifications/initialized":
            return None

        if method == "initialize":
            return self._result(
                msg_id,
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": SERVER_INFO,
                },
            )

        if method == "ping":
            return self._result(msg_id, {})

        if method == "tools/list":
            return self._result(msg_id, {"tools": TOOL_DEFINITIONS})

        if method == "tools/call":
            tool_name = params.get("name")
            arguments = params.get("arguments") or {}
            if not isinstance(tool_name, str) or not tool_name:
                return self._error(msg_id, -32602, "Missing tool name in params.")
            try:
                result = call_tool(tool_name, arguments, client=self.client)
                return self._result(
                    msg_id,
                    {
                        "content": [{"type": "text", "text": json.dumps(result, indent=2, default=str)}],
                        "isError": False,
                    },
                )
            except (ValueError, PlaneAPIError) as exc:
                return self._result(
                    msg_id,
                    {
                        "content": [{"type": "text", "text": str(exc)}],
                        "isError": True,
                    },
                )

        if msg_id is None:
            return None
        return self._error(msg_id, -32601, f"Method not found: {method}")

    @staticmethod
    def _result(msg_id: Any, result: Dict[str, Any]) -> Dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    @staticmethod
    def _error(msg_id: Any, code: int, message: str) -> Dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}

    def serve_stdio(self, stdin: Optional[TextIO] = None, stdout: Optional[TextIO] = None) -> None:
        in_stream = stdin or sys.stdin
        out_stream = stdout or sys.stdout
        for raw_line in in_stream:
            line = raw_line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                response = self._error(None, -32700, "Parse error")
            else:
                response = self.handle_message(message)
            if response is not None:
                out_stream.write(json.dumps(response) + "\n")
                out_stream.flush()


def main() -> None:
    MCPServer().serve_stdio()


if __name__ == "__main__":
    main()
