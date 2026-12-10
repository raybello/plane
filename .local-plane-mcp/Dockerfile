# Remote Plane MCP server (HTTP mode), served at https://plane-mcp.raybello.com via the Cloudflare Tunnel.
FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim
ARG PLANE_MCP_VERSION=0.3.7
RUN uv tool install "plane-mcp-server==${PLANE_MCP_VERSION}"
ENV PATH="/root/.local/bin:${PATH}" LOG_PAYLOADS=false
EXPOSE 8211
CMD ["plane-mcp-server", "http"]
