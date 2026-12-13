"""Regressions found by the user's real Notion agent: shell, input, IDs and images."""
import asyncio
import base64
import io
import json
import logging
import os
import sys
from types import SimpleNamespace
from urllib.parse import urlparse
from unittest.mock import Mock

import httpx
import pytest
from PIL import Image

import artifact_tools
import blender_agent
import code_agent
import desktop_tools
import media_tools
import runtime
import task_tools
import tools
from app_config import AppConfig
from server import create_mcp_app
from state_store import ToolFailure
from tool_bridge import _image_delivery, to_result
from auth import BearerAuthMiddleware
from starlette.responses import JSONResponse


@pytest.fixture
def workspace(tmp_path):
    if runtime.jobs:
        runtime.jobs.close(); runtime.jobs = None
    config = AppConfig(workspace=str(tmp_path), bearer_token="qa-nonsecret-owner-token", access_mode="full")
    runtime.initialize(config, tmp_path / "data")
    tools.DEFAULT_WORKSPACE = str(tmp_path)
    return tmp_path, config


def test_task_id_alias_is_present_and_storage_parent_remains_separate(workspace):
    task = task_tools.start_task("Notion QA", "Check identifiers")
    assert task["task_id"] == task["id"] and task["task_id"]
    updated = task_tools.update_task_context(task["task_id"], decisions=["saved"])
    assert updated["task_id"] == task["id"]
    assert task_tools.get_task_context(task["id"])["decisions"] == ["saved"]
    assert task_tools.list_tasks()["tasks"][0]["task_id"] == task["id"]
    assert runtime.store().get("task", task["id"])["task_id"] == ""


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell")
def test_powershell_unicode_and_native_python_output(workspace):
    assert "Привет, мир! 🔧" in code_agent.run_command("Write-Output 'Привет, мир! 🔧'")["output"]
    executable = sys.executable.replace("'", "''")
    result = code_agent.run_command(f'''& '{executable}' -c "print('Привет из Python')"''')
    assert "Привет из Python" in result["output"]


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell")
def test_long_command_and_clean_powershell_error_output(workspace):
    assert code_agent.run_command("#" + "x" * 40000 + "\nWrite-Output 'Привет'")["output"].strip() == "Привет"
    with pytest.raises(ToolFailure) as caught:
        code_agent.run_command("Write-Error 'Тестовая ошибка'")
    assert caught.value.details["exit_code"] == 1
    assert "Тестовая ошибка" in caught.value.details["output"] and "CLIXML" not in caught.value.details["output"]
    assert "$script:abSucceeded" not in caught.value.details["output"] and "command.ps1" not in caught.value.details["output"]
    assert not list((workspace[0]/"data"/"logs").glob("command-*/command.ps1"))


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell")
def test_native_stderr_is_kept_without_converting_success_into_error(workspace):
    executable = sys.executable.replace("'", "''")
    result = code_agent.run_command(f'''& '{executable}' -c "import sys; print('diagnostic on stderr', file=sys.stderr); print('done')"''')
    assert result['exit_code'] == 0
    assert 'diagnostic on stderr' in result['output'] and 'done' in result['output']
    with pytest.raises(ToolFailure) as caught:
        code_agent.run_command("throw 'Intentional failure'")
    assert caught.value.details['exit_code'] == 1 and 'Intentional failure' in caught.value.details['output']


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell")
@pytest.mark.parametrize("native", [False, True])
@pytest.mark.parametrize("code", [3, 7])
def test_powershell_keeps_exact_nonzero_exit_code(workspace, native, code):
    executable = sys.executable.replace("'", "''")
    command = f"& '{executable}' -c 'import sys; sys.exit({code})'" if native else f"exit {code}"
    with pytest.raises(ToolFailure) as caught:
        code_agent.run_command(command)
    assert caught.value.code == "command_failed"
    assert caught.value.details["exit_code"] == code


def input_user(monkeypatch, foreground):
    sent = []
    def send(count, array, size):
        sent.append([(item.ki.wVk, item.ki.wScan, item.ki.dwFlags) for item in array])
        assert size == desktop_tools.ctypes.sizeof(desktop_tools.INPUT)
        return count
    user = SimpleNamespace(GetForegroundWindow=Mock(side_effect=foreground), SendInput=Mock(side_effect=send))
    monkeypatch.setattr(desktop_tools, "_windows", lambda: user)
    monkeypatch.setattr(desktop_tools.time, "sleep", lambda _: None)
    return user, sent


def test_unicode_input_sends_distinct_paced_units_and_enter(monkeypatch):
    _, sent = input_user(monkeypatch, lambda: 123)
    text = "AgentBox QA test| abc XYZ 123 Привет🔧\n"
    result = desktop_tools.desktop_type(text, expected_window_id=123, method="unicode")
    assert result["typed_characters"] == len(text)
    encoded = text[:-1].encode("utf-16-le")
    expected = [int.from_bytes(encoded[i:i+2], "little") for i in range(0, len(encoded), 2)]
    assert [pair[0][1] for pair in sent[:-1]] == expected
    assert all(len(pair) == 2 and pair[0][2] == 4 and pair[1][2] == 6 for pair in sent[:-1])
    assert sent[-1] == [(13, 0, 0), (13, 0, 2)]


def test_unicode_input_stops_when_focus_changes_mid_text(monkeypatch):
    _, sent = input_user(monkeypatch, iter([123, 123, 456]).__next__)
    with pytest.raises(ToolFailure) as caught:
        desktop_tools.desktop_type("abc", expected_window_id=123, method="unicode")
    assert len(sent) == 1
    assert caught.value.code == "window_changed" and caught.value.details["typed_characters"] == 1
    assert caught.value.details["partial_input"]


def test_focus_reports_observed_hwnd_not_setforeground_return_value(monkeypatch):
    user = SimpleNamespace(IsWindow=Mock(return_value=True), IsIconic=Mock(return_value=False),
                           BringWindowToTop=Mock(), SetForegroundWindow=Mock(return_value=False),
                           GetForegroundWindow=Mock(return_value=123), ShowWindow=Mock())
    monkeypatch.setattr(desktop_tools, "_windows", lambda: user)
    result = desktop_tools.focus_window(123)
    assert result["focused"] and result["foreground_window"] == 123
    user.ShowWindow.assert_not_called()


@pytest.mark.parametrize("name,agent,expected", [("Notion", "", "links"), ("other", "Notion-MCP-Client/1.0", "links"),
                                                ("other", "other-client", "native")])
def test_auto_image_delivery_detects_notion(workspace, name, agent, expected):
    ctx = SimpleNamespace(request_context=SimpleNamespace(request=SimpleNamespace(headers={"user-agent": agent})),
                          session=SimpleNamespace(client_params=SimpleNamespace(clientInfo=SimpleNamespace(name=name))))
    assert _image_delivery(ctx) == expected


def test_links_contain_no_base64_and_are_fetchable_with_valid_signature(workspace):
    async def check():
        _, config = workspace
        app = create_mcp_app(config.bearer_token, config=config)
        artifact = artifact_tools.save_image(Image.new("RGB", (800, 400), "red"), "test")
        result = to_result(artifact_tools.view_artifact(artifact["id"]), "test", 0, "links")
        assert not result.isError and all(block.type != "image" for block in result.content)
        assert any(block.type == "resource_link" for block in result.content)
        link = result.structuredContent["data"]["image_links"][0]
        assert config.bearer_token not in link["image_url"]
        target = urlparse(link["image_url"])
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
            response = await client.get(target.path + "?" + target.query)
            assert response.status_code == 200 and response.headers["content-type"] == "image/png"
            assert Image.open(io.BytesIO(response.content)).size == (800, 400)
            assert (await client.get(target.path)).status_code == 403
            assert (await client.get(target.path + "?" + target.query.replace("signature=", "signature=bad"))).status_code == 403
            assert (await client.get("/media/" + "a" * 32 + "?" + target.query)).status_code == 403
            assert (await client.post(target.path + "?" + target.query)).status_code == 405
            assert (await client.head(target.path + "?" + target.query)).status_code == 200
        return result
    result = asyncio.run(check())
    assert "base64" not in json.dumps(result.structuredContent)


def test_link_crop_expiry_and_token_rotation(workspace, monkeypatch):
    artifact = artifact_tools.save_image(Image.new("RGB", (1000, 500), "blue"), "test")
    link = media_tools.get_artifact_link(artifact["id"], max_size=256, crop="0,0,500,500", expires_in=60)
    assert (link["width"], link["height"]) == (256, 256)
    target = urlparse(link["image_url"])
    scope = {"method": "GET", "path": target.path, "query_string": target.query.encode()}
    assert media_tools.media_response(scope, "rotated-token").status_code == 403
    monkeypatch.setattr(media_tools.time, "time", lambda: link["expires_at"] + 1)
    assert media_tools.media_response(scope, workspace[1].bearer_token).status_code == 410


def test_link_generation_rejects_html_and_invalid_expiry(workspace):
    artifact = artifact_tools.create_visualization("<p>test</p>")
    with pytest.raises(ToolFailure, match="растровых"):
        media_tools.get_artifact_link(artifact["id"])
    image = artifact_tools.save_image(Image.new("RGB", (400, 400)), "test")
    with pytest.raises(ToolFailure):
        media_tools.get_artifact_link(image["id"], expires_in=86400)


def test_http_diagnostics_record_failure_status_without_logging_request_body(workspace, caplog):
    async def check():
        async def failing_endpoint(scope, receive, send):
            assert scope['path'] == '/mcp'
            await JSONResponse({'error': 'temporary failure'}, status_code=503)(scope, receive, send)
        app = BearerAuthMiddleware(failing_endpoint, token=workspace[1].bearer_token)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://localhost') as client:
            response = await client.post('/mcp/', headers={'Authorization': 'Bearer ' + workspace[1].bearer_token},
                                         json={'private_test_value': 'should-never-appear-in-log'})
            assert response.status_code == 503
    with caplog.at_level(logging.INFO, logger='agentbox.http'):
        asyncio.run(check())
    assert 'POST /mcp -> HTTP 503; duration=' in caplog.text
    assert 'should-never-appear-in-log' not in caplog.text and workspace[1].bearer_token not in caplog.text


def test_blender_timeout_keeps_uncertainty_without_probing_busy_blender(workspace, monkeypatch):
    snapshot = {'scene_revision': 'before', 'file': '', 'objects': []}
    probe = Mock(return_value=snapshot)
    monkeypatch.setattr(blender_agent, '_snapshot', probe)
    monkeypatch.setattr(blender_agent, 'run_script', Mock(side_effect=ToolFailure(
        'blender_unavailable_or_timeout', 'test timeout', operation_may_still_be_running=True)))
    with pytest.raises(ToolFailure) as caught:
        blender_agent.execute_blender_code('print(1)', 'timeout-test', checkpoint=False)
    details = caught.value.details
    assert details['changes_may_have_been_applied'] and details['changes_partially_applied'] is None
    assert details['operation_may_still_be_running'] and 'context' not in details
    assert probe.call_count == 0  # One round trip: no separate read before, no probe after a timeout.
    record = blender_agent.get_operation_status('timeout-test')
    assert record['status'] == 'unknown' and record['failure_details'] == details


def test_blender_checkpoint_failure_does_not_claim_script_ran(workspace, monkeypatch):
    import re
    def run(code, timeout=None):
        # The checkpoint is written inside the same script before the agent's code; it failed.
        marker = re.search(r"__AGENTBOX_OPERATION_[0-9a-f]+__", code)[0]
        return marker + json.dumps({'error': 'Traceback: disk full', 'error_phase': 'checkpoint',
                                    'scene_revision_before': 'a' * 64, 'scene_revision': 'a' * 64,
                                    'created_objects': [], 'checkpoint_saved': False})
    monkeypatch.setattr(blender_agent, 'run_script', run)
    with pytest.raises(ToolFailure) as caught:
        blender_agent.execute_blender_code('print(1)', 'checkpoint-failure', checkpoint=True)
    assert caught.value.code == 'checkpoint_failed'
    assert caught.value.details['changes_may_have_been_applied'] is False
    assert caught.value.details['changes_partially_applied'] is False
