"""Streamable HTTP MCP server entrypoint for agy-hands."""

import logging
from typing import Any

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse

from .bootstrap import bootstrap_workspace
from .config import HandsSettings
from .workspace import WorkspaceTools


def create_mcp_server(settings: HandsSettings | None = None) -> MCPServer:
    """Create and configure the MCPServer instance and its workspace tools."""
    resolved = settings or HandsSettings()
    tools = WorkspaceTools(resolved)

    mcp = MCPServer(
        name="agy-hands",
        instructions=(
            "Execution sandbox exposing workspace-confined shell, file, and search tools. "
            f"Primary repository path: {resolved.repo_dir}."
        ),
    )

    @mcp.custom_route("/healthz", methods=["GET"])
    async def healthz(_request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok"})

    @mcp.tool()
    def run_command(
        command: str,
        cwd: str = "",
        timeout_seconds: int | None = None,
    ) -> dict[str, Any]:
        """Execute a bash command inside the sandbox workspace."""
        return tools.run_command(command=command, cwd=cwd, timeout_seconds=timeout_seconds)

    @mcp.tool()
    def read_file(
        path: str,
        start_line: int = 1,
        end_line: int | None = None,
    ) -> str:
        """Read a UTF-8 file inside the sandbox workspace."""
        return tools.read_file(path=path, start_line=start_line, end_line=end_line)

    @mcp.tool()
    def write_file(path: str, content: str) -> str:
        """Write or overwrite a file inside the sandbox workspace."""
        return tools.write_file(path=path, content=content)

    @mcp.tool()
    def edit_file(path: str, target: str, replacement: str) -> str:
        """Replace exact text occurrences in a file inside the sandbox workspace."""
        return tools.edit_file(path=path, target=target, replacement=replacement)

    @mcp.tool()
    def list_files(path: str = "", max_depth: int = 4) -> list[str]:
        """List files inside the sandbox workspace (excluding .git)."""
        return tools.list_files(path=path, max_depth=max_depth)

    @mcp.tool()
    def search_files(pattern: str, path: str = "") -> str:
        """Search workspace files using a regex pattern (excluding .git)."""
        return tools.search_files(pattern=pattern, path=path)

    return mcp


def create_asgi_app(settings: HandsSettings | None = None) -> Starlette:
    """Build the stateless Streamable HTTP Starlette ASGI app."""
    resolved = settings or HandsSettings()
    mcp = create_mcp_server(resolved)
    return mcp.streamable_http_app(
        streamable_http_path=resolved.mcp_path,
        stateless_http=True,
        host=resolved.mcp_host,
        # Disable DNS rebinding protection so Kubernetes SandboxRouter Host headers work.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )


def main() -> None:
    """Bootstrap the workspace repository and serve the MCP HTTP endpoint."""
    settings = HandsSettings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    bootstrap_workspace(settings)
    app = create_asgi_app(settings)
    uvicorn.run(app, host=settings.mcp_host, port=settings.mcp_port)


if __name__ == "__main__":
    main()
