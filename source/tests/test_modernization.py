"""Correctness checks for permissions, recovery, image transport and editing."""
import asyncio
import base64
import hashlib
import json
import socket
import tempfile
import time
from pathlib import Path
from urllib.parse import urlencode, urlparse, parse_qs
import pytest
import httpx
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.client.sse import sse_client
from sse_starlette.sse import AppStatus
import runtime
import tools
import code_agent
import task_tools
import artifact_tools
import job_manager
from app_config import AppConfig, load_config, save_config
from state_store import ToolFailure
from server import create_mcp_app, get_active_tools


@pytest.fixture
def workspace(tmp_path):
    if runtime.jobs:
        runtime.jobs.close(); runtime.jobs = None
    config = AppConfig(workspace=str(tmp_path), setup_complete=True, bearer_token="test-owner-token", access_mode="full")
    runtime.initialize(config, tmp_path/"data"); tools.DEFAULT_WORKSPACE = str(tmp_path)
    yield tmp_path, config
    if runtime.jobs:
        runtime.jobs.close(); runtime.jobs = None


def test_clean_configuration(tmp_path):
    first = load_config(tmp_path/"first.json"); second = load_config(tmp_path/"second.json")
    assert first.bearer_token != second.bearer_token
    assert not first.setup_complete and not first.ngrok_token and not first.ngrok_domain


def test_profiles_and_disabled_job(workspace):
    path, cfg = workspace
    names = {f.__name__ for f in get_active_tools("blender")}
    assert "execute_blender_code" in names and "get_task_context" in names and "view_artifact" in names
    assert not names & {"run_command","read_file","browser_evaluate","desktop_input","capture_desktop"}
    cfg.access_mode = "blender"; cfg.disabled_tools = ["execute_blender_code"]
    create_mcp_app(cfg.bearer_token, config=cfg)
    for name in ("run_command", "execute_blender_code"):
        with pytest.raises(ToolFailure,match="недоступен"): job_manager.start_job(name,{})


def test_context_persists(workspace):
    path,cfg = workspace
    task = task_tools.start_task("Scene", "Create a scene", "blender", ["camera", "red material"])
    task_tools.update_task_context(task["id"], decisions=["Metric units"], next_step="Inspect Blender")
    runtime.initialize(cfg,path/"data")
    context = task_tools.get_task_context(task["id"])
    assert context["requirements"] == ["camera", "red material"]
    assert context["decisions"] == ["Metric units"]


def test_atomic_edits_preconditions_and_idempotency(workspace):
    path,cfg = workspace; file = path/"hello.txt"; file.write_bytes(b'\xef\xbb\xbfhello\r\nworld\r\n')
    sha = hashlib.sha256(file.read_bytes()).hexdigest()
    edits = [{"path":"hello.txt", "expected_sha256":sha,"target_text":"hello","replacement_text":"goodbye"}]
    result = code_agent.apply_edits(edits,"one-edit")
    assert file.read_bytes() == b'\xef\xbb\xbfgoodbye\r\nworld\r\n'
    assert code_agent.apply_edits(edits,"one-edit")["reused"]
    with pytest.raises(ToolFailure): code_agent.apply_edits(edits,"wrong-state")
    with pytest.raises(ToolFailure): code_agent.apply_edits([
        {"path":"new.txt","content":"should not exist"}, {"path":"hello.txt","content":"oops","expected_sha256":"bad"}])
    assert not (path/"new.txt").exists()


def test_checkpoint_no_silent_fallback(workspace):
    import blender_agent
    runtime.store().put("checkpoint",{"name":"real","path":"unused"},"record")
    with pytest.raises(ToolFailure) as error: blender_agent.restore_checkpoint("missing")
    assert error.value.code == "checkpoint_not_found"
    with pytest.raises(ToolFailure): blender_agent.restore_checkpoint()


def test_file_rollback_on_write_failure(workspace, monkeypatch):
    path,cfg=workspace; first=path/'first.txt'; second=path/'second.txt'
    first.write_bytes(b'first'); second.write_bytes(b'second')
    edits=[{'path':p.name,'expected_sha256':hashlib.sha256(p.read_bytes()).hexdigest(),'content':'changed'} for p in (first,second)]
    import os
    replace_file=os.replace; calls=0
    def fail_second(source,target):
        nonlocal calls
        calls+=1
        if calls==2: raise PermissionError('simulated locked destination')
        replace_file(source,target)
    monkeypatch.setattr(code_agent.os,'replace',fail_second)
    with pytest.raises(PermissionError): code_agent.apply_edits(edits,'rollback-test')
    assert first.read_bytes()==b'first' and second.read_bytes()==b'second'
    assert not list(path.glob('*.agentbox-*.tmp'))


def test_image_preferences_are_applied(workspace):
    from PIL import Image
    path,cfg=workspace; cfg.image_format='jpeg'; cfg.image_size=512
    record=artifact_tools.save_image(Image.new('RGB',(1600,1000),'red'),'test')
    result=artifact_tools.view_artifact(record['id'])
    assert next(item.to_image_content().mimeType for item in result if hasattr(item,'to_image_content'))=='image/jpeg'


def test_job_cancellation_and_restart(workspace):
    path,cfg=workspace; create_mcp_app(cfg.bearer_token,config=cfg)
    job=job_manager.start_job('run_command',{'command':'Start-Sleep -Seconds 60'})
    deadline=time.time()+10
    while job_manager.get_job_status(job['id'])['status']=='queued' and time.time()<deadline: time.sleep(.05)
    job_manager.cancel_job(job['id'])
    while job_manager.get_job_status(job['id'])['status'] in ('queued','running','cancelling') and time.time()<deadline: time.sleep(.05)
    assert job_manager.get_job_status(job['id'])['status']=='cancelled'
    job_manager.manager().close(); runtime.jobs=None
    old=runtime.store().put('job',{'tool_name':'run_command','status':'running','message':'old','cancellation_supported':True})
    job_manager.manager()
    assert job_manager.get_job_status(old['id'])['status']=='interrupted'


def test_blender_reference_cannot_read_pc(workspace):
    path,cfg = workspace; cfg.access_mode = "blender"; runtime.initialize(cfg,path/"data")
    file = path/"private.png"; file.write_bytes(b"notimage")
    with pytest.raises(ToolFailure): artifact_tools.register_reference(str(file))


def test_jobs_validate_and_reuse(workspace):
    path,cfg = workspace; create_mcp_app(cfg.bearer_token,config=cfg)
    with pytest.raises(ToolFailure): job_manager.start_job("browser_interact",{"session_id":"x","action":"invalid","selector":"body"})
    job = job_manager.start_job("run_command",{"command":"Write-Output 'finished'"},operation_id="job-one")
    reused = job_manager.start_job("run_command",{"command":"Write-Output 'finished'"},operation_id="job-one")
    assert reused["id"] == job["id"] and reused["reused"]
    deadline = time.time()+15
    while job_manager.get_job_status(job["id"])["status"] in ("queued","running") and time.time()<deadline: time.sleep(.1)
    assert "finished" in job_manager.get_job_result(job["id"])["result"]["output"]


def test_native_images_and_errors(workspace):
    async def check():
        path,cfg = workspace; app = create_mcp_app(cfg.bearer_token,config=cfg)
        result = await app.mcp.call_tool("get_vision_probe",{})
        assert not result.isError and any(block.type=="image" for block in result.content)
        result = await app.mcp.call_tool("read_file",{"path":"missing.txt"})
        assert result.isError and not result.structuredContent["ok"]
        result = await app.mcp.call_tool("run_command",{"command":"exit 7"})
        assert result.isError and result.structuredContent["error"]["details"]["exit_code"] == 7
    asyncio.run(check())


def test_oauth_owner_confirmation_pkce_and_admin(workspace):
    async def check():
        path,cfg = workspace; app = create_mcp_app(cfg.bearer_token,config=cfg,control_token="private-control",allow_anonymous=True)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://localhost") as client:
            assert (await client.get("/admin/state")).status_code == 401
            assert (await client.get("/admin/state",headers={"Authorization":"Bearer "+cfg.bearer_token})).status_code == 401
            assert (await client.get("/admin/state",headers={"Authorization":"Bearer private-control"})).status_code == 200
            assert (await client.post("/oauth/token",data={"grant_type":"client_credentials"})).status_code == 400
            registration = (await client.post("/oauth/register",json={"redirect_uris":["https://client.example/callback"]})).json()
            verifier = "a"*50; challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
            params = {"client_id":registration["client_id"],"redirect_uri":"https://client.example/callback","code_challenge":challenge,"code_challenge_method":"S256","state":"original"}
            page = await client.get("/oauth/authorize",params=params|{"auto":"true"})
            assert page.status_code == 200 and cfg.bearer_token not in page.text
            assert (await client.post("/oauth/authorize",data=params)).status_code == 403
            assert (await client.get("/oauth/authorize",params=params|{"redirect_uri":"https://attacker.example"})).status_code == 400
            async def code():
                approved = await client.post("/oauth/authorize",data=params|{"server_token":cfg.bearer_token})
                assert approved.status_code == 302
                return parse_qs(urlparse(approved.headers["location"]).query)["code"][0]
            assert (await client.post("/oauth/token",data={"code":await code(),"client_id":params["client_id"],"redirect_uri":params["redirect_uri"]})).status_code == 400
            exchange = await client.post("/oauth/token",data={"code":await code(),"client_id":params["client_id"],"redirect_uri":params["redirect_uri"],"code_verifier":verifier})
            assert exchange.status_code == 200 and exchange.json()["access_token"] == cfg.bearer_token
            refresh = exchange.json()["refresh_token"]
            restarted = create_mcp_app(cfg.bearer_token,config=cfg)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=restarted),base_url="http://localhost") as next_client:
                refreshed = await next_client.post("/oauth/token",data={"grant_type":"refresh_token","refresh_token":refresh,"client_id":params["client_id"]})
                assert refreshed.status_code == 200
                new_refresh = refreshed.json()["refresh_token"]
            cfg.bearer_token = "rotated-test-token"
            rotated = create_mcp_app(cfg.bearer_token,config=cfg)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=rotated),base_url="http://localhost") as next_client:
                assert (await next_client.post("/oauth/token",data={"grant_type":"refresh_token","refresh_token":new_refresh,"client_id":params["client_id"]})).status_code == 400
    asyncio.run(check())


def test_real_http_and_legacy_sse(workspace):
    async def check():
        path,cfg = workspace
        with socket.socket() as sock: sock.bind(("127.0.0.1",0)); port = sock.getsockname()[1]
        cfg.port = port; cfg.access_mode = "blender"
        app = create_mcp_app(cfg.bearer_token,config=cfg,control_token="control")
        server = uvicorn.Server(uvicorn.Config(app,host="127.0.0.1",port=port,log_level="error"))
        AppStatus.should_exit = False; task = asyncio.create_task(server.serve())
        try:
            while not server.started and not task.done(): await asyncio.sleep(.05)
            headers = {"Authorization":"Bearer "+cfg.bearer_token}; base = f"http://127.0.0.1:{port}"
            async with httpx.AsyncClient() as client:
                assert (await client.post(base+"/mcp",json={})).status_code == 401
                for endpoint in ("/mcp", "/sse"):
                    initialize = {"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"qa","version":"1"}}}
                    response = await client.post(base+endpoint,headers=headers,json=initialize)
                    assert response.status_code == 200
            async with httpx.AsyncClient(headers=headers) as transport:
                async with streamable_http_client(base+"/mcp",http_client=transport) as (reader,writer,_):
                    async with ClientSession(reader,writer) as session:
                        await session.initialize(); listed = await session.list_tools()
                        assert "run_command" not in {t.name for t in listed.tools}
                        assert any(c.type == "image" for c in (await session.call_tool("get_vision_probe",{})).content)
                        assert (await session.call_tool("run_command",{"command":"echo blocked"})).isError
            async with sse_client(base+"/sse",headers=headers) as (reader,writer):
                async with ClientSession(reader,writer) as session:
                    await session.initialize()
                    assert {tool.name for tool in (await session.list_tools()).tools} == {fn.__name__ for fn in get_active_tools('blender')}
        finally:
            server.should_exit = True; await asyncio.wait_for(task,15)
    asyncio.run(check())
