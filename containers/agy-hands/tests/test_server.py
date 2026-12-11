"""Integration tests for agy_hands.server Streamable HTTP MCP endpoint."""

import json
from pathlib import Path

from starlette.testclient import TestClient

from agy_hands.config import HandsSettings
from agy_hands.server import create_asgi_app


def _parse_mcp_response(resp) -> dict:
    content_type = resp.headers.get("content-type", "")
    if "application/json" in content_type:
        return resp.json()
    # Streamable HTTP may return text/event-stream with "data: {...}" lines
    for line in resp.text.splitlines():
        if line.startswith("data: "):
            return json.loads(line[len("data: ") :])
    raise AssertionError(f"Could not parse MCP response ({content_type}): {resp.text}")


def test_healthz_and_mcp_tools(tmp_path: Path):
    ws = tmp_path / "workspace"
    repo = ws / "repo"
    repo.mkdir(parents=True)
    settings = HandsSettings(workspace_root=ws, repo_dir=repo)
    app = create_asgi_app(settings)

    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        # Explicitly verify non-localhost Kubernetes SandboxRouter Host headers work
        "Host": "agy-hands-abc.agent-sandboxes.svc.cluster.local:8000",
    }

    with TestClient(app) as client:
        health = client.get("/healthz")
        assert health.status_code == 200
        assert health.json() == {"status": "ok"}

        init_resp = client.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "test-client", "version": "0.1.0"},
                },
            },
        )
        assert init_resp.status_code == 200
        init_body = _parse_mcp_response(init_resp)
        assert init_body["result"]["serverInfo"]["name"] == "agy-hands"

        tools_resp = client.post(
            "/mcp",
            headers=headers,
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        )
        assert tools_resp.status_code == 200
        tools_body = _parse_mcp_response(tools_resp)
        tool_names = {t["name"] for t in tools_body["result"]["tools"]}
        assert tool_names == {
            "run_command",
            "read_file",
            "write_file",
            "edit_file",
            "list_files",
            "search_files",
        }

        write_resp = client.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "write_file",
                    "arguments": {"path": "repo/hello.txt", "content": "world"},
                },
            },
        )
        assert write_resp.status_code == 200
        write_body = _parse_mcp_response(write_resp)
        assert not write_body["result"].get("isError", False)
        assert (repo / "hello.txt").read_text(encoding="utf-8") == "world"

        read_resp = client.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "read_file",
                    "arguments": {"path": "repo/hello.txt"},
                },
            },
        )
        assert read_resp.status_code == 200
        read_body = _parse_mcp_response(read_resp)
        assert "1: world" in read_body["result"]["content"][0]["text"]
