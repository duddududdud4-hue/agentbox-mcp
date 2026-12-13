"""Nonblocking MCP adapter with native images, structured results and real errors."""
from __future__ import annotations

import asyncio
import base64
import functools
import inspect
import json
import logging
import re
import time
import uuid
from typing import get_type_hints
from contextlib import nullcontext
from mcp.server.fastmcp import Context, Image
from mcp.types import CallToolResult, TextContent, ResourceLink
import runtime
from state_store import ToolFailure

logger = logging.getLogger("agentbox.tools")
# A project profile cannot hide the tool that explains the profile itself.
ALWAYS_LISTED = {"get_agent_instructions"}


def project_filtered_list(mcp):
    """tools/list handler that applies the calling agent's .agentbox.json."""
    import project_profile

    async def list_tools():
        tools = await mcp.list_tools()
        workspace = runtime.config().workspace
        return [tool for tool in tools if tool.name in ALWAYS_LISTED or
                project_profile.allows(tool.name, runtime.tool_groups.get(tool.name), workspace)]
    return list_tools


def run_sync(fn, kwargs: dict, group: str):
    cfg = runtime.config()
    if group not in cfg.groups() or fn.__name__ in cfg.disabled_tools:
        raise ToolFailure('access_denied', 'Инструмент отключён в профиле этого агента')
    import project_profile
    if fn.__name__ not in ALWAYS_LISTED and not project_profile.allows(fn.__name__, group, cfg.workspace):
        raise ToolFailure('disabled_by_project', f'{fn.__name__} выключен в {project_profile.FILE_NAME} рабочей папки',
                          profile=project_profile.describe(cfg.workspace))
    lock = runtime.endpoint_lock() if group in ("blender", "assets") else nullcontext()
    with lock:
        result = fn(**kwargs)
    if isinstance(result, str):
        error = re.match(r"^\s*(?:Error:|Execution failed|Failed to |\[Blender Error\]|\[Blender Connection Required\])", result)
        if error:
            raise ToolFailure("tool_execution_failed", result)
        if fn.__name__ == "run_command":
            match = re.match(r"\[Process exited with code (-?\d+)", result)
            if match and int(match[1]) != 0:
                raise ToolFailure("command_failed", result, exit_code=int(match[1]))
    return result


def _image_delivery(ctx) -> str:
    mode = runtime.config().image_delivery
    if mode != "auto":
        return mode
    names = []
    if ctx is not None:
        try:
            request = ctx.request_context.request
            if request is not None:
                names.append(request.headers.get("user-agent", ""))
            params = ctx.session.client_params
            if params is not None:
                names.append(params.clientInfo.name)
        except (AttributeError, ValueError):
            pass
    return "links" if any("notion" in name.lower() for name in names) else "native"


def to_result(result, request_id: str, duration: float, delivery: str = "native") -> CallToolResult:
    if isinstance(result, CallToolResult):
        return result
    blocks = []
    data = result
    if isinstance(result, list) and any(isinstance(item, Image) for item in result):
        data = {"image_count": sum(isinstance(item, Image) for item in result)}
        hint = {}
        for item in result:
            if isinstance(item, str):
                try:
                    candidate = json.loads(item)
                    if isinstance(candidate, dict) and (candidate.get("id") or candidate.get("artifact_id")):
                        hint = candidate
                        break
                except ValueError:
                    pass
        links = []
        for item in result:
            if isinstance(item, Image):
                content = item.to_image_content()
                if delivery in ("links", "both"):
                    from media_tools import publish_image
                    link = publish_image(base64.b64decode(content.data), task_id=hint.get("task_id", ""),
                                         source_id=hint.get("id") or hint.get("artifact_id", ""))
                    links.append(link)
                    blocks.append(TextContent(type="text", text=json.dumps(link, ensure_ascii=False)))
                    blocks.append(ResourceLink(type="resource_link", name="AgentBox image",
                                  uri=link["image_url"], mimeType=link["mime_type"],
                                  description="Временная ссылка на изображение; без base64 в тексте."))
                if delivery in ("native", "both"):
                    blocks.append(content)
            else:
                blocks.append(TextContent(type="text", text=str(item)))
        if links:
            data.update(image_delivery=delivery, image_links=links)
    else:
        blocks.append(TextContent(type="text", text=json.dumps(result, ensure_ascii=False, default=str)
                                  if not isinstance(result, str) else result))
    structured = {"ok": True, "data": data, "request_id": request_id, "duration_seconds": round(duration, 3)}
    return CallToolResult(content=blocks, structuredContent=structured, isError=False)


def failure_result(error: Exception, request_id: str) -> CallToolResult:
    known = isinstance(error, ToolFailure)
    data = {"ok": False, "error": {"code": error.code if known else "internal_error",
            "message": str(error), "retryable": error.retryable if known else False,
            "details": error.details if known else {}}, "request_id": request_id}
    return CallToolResult(content=[TextContent(type="text", text=json.dumps(data, ensure_ascii=False, default=str))],
                          structuredContent=data, isError=True)


def async_tool(fn, group: str):
    async def invoke(*args, **kwargs):
        ctx = kwargs.pop("context", None)
        request_id, began = uuid.uuid4().hex, time.monotonic()
        from usage_stats import begin_call, finish_call
        usage = begin_call(fn.__name__, kwargs)
        if ctx is not None:
            try:
                await ctx.report_progress(0, 1, f"{fn.__name__}: выполняется")
            except Exception:
                pass
        try:
            result = await asyncio.to_thread(run_sync, fn, kwargs, group)
            response = to_result(result, request_id, time.monotonic() - began, _image_delivery(ctx))
        except Exception as error:
            logger.warning("%s failed: %s (%s)", fn.__name__, type(error).__name__,
                           getattr(error, "code", "internal_error"))
            response = failure_result(error, request_id)
        logger.info("tool=%s request=%s duration=%.3fs success=%s", fn.__name__, request_id,
                    time.monotonic() - began, not response.isError)
        finish_call(usage, response, not response.isError)
        if ctx is not None:
            try:
                await ctx.report_progress(1, 1, f"{fn.__name__}: завершено" if not response.isError else f"{fn.__name__}: ошибка")
            except Exception:
                pass
        return response

    @functools.wraps(fn)
    async def wrapped(*args, **kwargs):
        with runtime.configuration_snapshot():
            return await invoke(*args, **kwargs)

    signature = inspect.signature(fn)
    hints = get_type_hints(fn)
    wrapped.__signature__ = signature.replace(parameters=[
        *(p.replace(annotation=hints.get(p.name, p.annotation)) for p in signature.parameters.values()),
        inspect.Parameter("context", inspect.Parameter.KEYWORD_ONLY, default=None, annotation=Context),
    ], return_annotation=CallToolResult)
    wrapped.__annotations__ = {**hints, "context": Context, "return": CallToolResult}
    return wrapped
