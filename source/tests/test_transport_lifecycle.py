"""Regression: repeated discovery must not retain sessions or idle GET streams."""
import asyncio
from contextlib import asynccontextmanager
import socket

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
import pytest
from sse_starlette.sse import AppStatus
import uvicorn

from app_config import AppConfig
import runtime
from server import create_mcp_app, get_active_tools


@pytest.fixture
def workspace(tmp_path):
    if runtime.jobs:
        runtime.jobs.close()
        runtime.jobs = None
    config = AppConfig(workspace=str(tmp_path), bearer_token="transport-regression-token", access_mode="full")
    runtime.initialize(config, tmp_path / "data")
    yield config
    if runtime.jobs:
        runtime.jobs.close()
        runtime.jobs = None


@asynccontextmanager
async def running_app(config, control_token=''):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    app = create_mcp_app(config.bearer_token, config=config, control_token=control_token)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    AppStatus.should_exit = False
    task = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(10):
            while not server.started and not task.done():
                await asyncio.sleep(.01)
        assert server.started
        yield app, f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 10)


def initialize(request_id):
    return {"jsonrpc": "2.0", "id": request_id, "method": "initialize", "params": {
        "protocolVersion": "2025-11-25", "capabilities": {},
        "clientInfo": {"name": "notion-mcp-client", "version": "1.0.0"}}}


def test_repeated_discovery_has_no_persistent_sessions(workspace):
    async def check():
        async with running_app(workspace) as (app, base):
            headers = {"Authorization": "Bearer " + workspace.bearer_token,
                       "Accept": "application/json, text/event-stream", "User-Agent": "Notion-MCP-Client/1.0"}
            async with httpx.AsyncClient(headers=headers) as client:
                for index in range(100):
                    response = await client.post(base + "/mcp", json=initialize(index * 2))
                    assert response.status_code == 200
                    assert response.headers["content-type"].startswith("application/json")
                    assert "mcp-session-id" not in response.headers
                    assert response.json()["result"]["protocolVersion"] == "2025-11-25"
                    assert (await client.post(base + "/mcp", json={"jsonrpc": "2.0",
                        "method": "notifications/initialized"})).status_code == 202
                    listed = await client.post(base + "/mcp", json={"jsonrpc": "2.0", "id": index * 2 + 1,
                        "method": "tools/list", "params": {}})
                    assert listed.headers["content-type"].startswith("application/json")
                    assert {tool["name"] for tool in listed.json()["result"]["tools"]} == {
                        fn.__name__ for fn in get_active_tools("full")}
                # SDK state is inspected only to prove the leak stays fixed after 100 clients.
                assert app.mcp.session_manager._server_instances == {}
                assert app.mcp.session_manager._session_owners == {}
    asyncio.run(check())


def test_background_get_is_rejected_after_authentication(workspace):
    async def check():
        async with running_app(workspace) as (_, base):
            async with httpx.AsyncClient(timeout=2) as client:
                for path in ("/mcp", "/mcp/"):
                    assert (await client.get(base + path)).status_code == 401
                    response = await client.get(base + path, headers={
                        "Authorization": "Bearer " + workspace.bearer_token,
                        "Accept": "text/event-stream", "Mcp-Session-Id": "obsolete-session"})
                    assert response.status_code == 405
                    assert response.headers["allow"] == "POST"
                    assert "mcp-session-id" not in response.headers
                    assert "text/event-stream" not in response.headers["content-type"]
    asyncio.run(check())


def test_task_context_and_errors_survive_client_reconnections(workspace):
    async def check():
        async with running_app(workspace) as (_, base):
            observed_methods = []
            async def observe(request):
                observed_methods.append(request.method)
            headers = {"Authorization": "Bearer " + workspace.bearer_token, "User-Agent": "Notion-MCP-Client/1.0"}
            async def call_once(name, arguments):
                async with httpx.AsyncClient(headers=headers, event_hooks={"request": [observe]}) as transport:
                    async with streamable_http_client(base + "/mcp", http_client=transport) as (reader, writer, session_id):
                        async with ClientSession(reader, writer) as client:
                            await client.initialize()
                            assert session_id() is None
                            return await client.call_tool(name, arguments)
            created = await call_once("start_task", {"title": "Reconnect regression", "brief": "Keep saved decisions", "kind": "code"})
            assert not created.isError
            task = created.structuredContent["data"]
            saved = await call_once("update_task_context", {"task_id": task["id"], "decisions": ["Kept after reconnect"]})
            assert not saved.isError
            loaded = await call_once("get_task_context", {"task_id": task["id"]})
            assert not loaded.isError and loaded.structuredContent["data"]["decisions"] == ["Kept after reconnect"]
            failed = await call_once("get_task_context", {"task_id": "missing-task"})
            assert failed.isError and failed.structuredContent["error"]["code"] == "not_found"
            assert observed_methods and set(observed_methods) == {"POST"}
    asyncio.run(check())


def test_old_session_header_does_not_break_post_after_server_update(workspace):
    async def check():
        async with running_app(workspace) as (_, base):
            async with httpx.AsyncClient(headers={"Authorization": "Bearer " + workspace.bearer_token,
                "Accept": "application/json, text/event-stream", "Mcp-Session-Id": "previous-release-session"}) as client:
                listed = await client.post(base + "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
                assert listed.status_code == 200
                assert "execute_blender_code" in {tool["name"] for tool in listed.json()["result"]["tools"]}
    asyncio.run(check())


def test_header_auth_variants_for_generic_mcp_clients(workspace):
    async def check():
        async with running_app(workspace) as (_, base):
            token = workspace.bearer_token
            payload = initialize(1)
            async with httpx.AsyncClient(timeout=5) as client:
                valid_headers = [
                    {"Authorization": f"Bearer {token}"},
                    {"Authorization": token},
                    {"Authorization": f"Token {token}"},
                    {"X-API-Key": token},
                    {"X-API-Key": f"Bearer {token}"},
                    {"Api-Key": token},
                    {"X-Auth-Token": token},
                    {"X-MCP-Token": token},
                ]
                for hdrs in valid_headers:
                    resp = await client.post(base + "/mcp", headers=hdrs, json=payload)
                    assert resp.status_code == 200, f"Expected 200 for {list(hdrs.keys())}, got {resp.status_code}"
                    assert resp.json()["result"]["serverInfo"]["name"] == "AgentBox"

                for bad_hdrs in (
                    {"Authorization": "Bearer wrong-token"},
                    {"Authorization": "Basic " + token},
                    {"X-API-Key": "wrong-token"},
                ):
                    resp = await client.post(base + "/mcp", headers=bad_hdrs, json=payload)
                    assert resp.status_code == 401

                preflight = await client.options(base + "/mcp")
                assert preflight.status_code == 200
                assert "DELETE" in preflight.headers.get("access-control-allow-methods", "")
    asyncio.run(check())
