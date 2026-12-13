"""Unified MCP registry, nonblocking tools and private desktop-app control API."""
from __future__ import annotations
import hmac
from dataclasses import replace
from contextlib import asynccontextmanager, AsyncExitStack
from agent_profiles import profiles, effective_config, use_profile
from mcp.server.fastmcp import FastMCP
from mcp.server.sse import TransportSecuritySettings
from mcp.types import ToolAnnotations
from starlette.middleware.cors import CORSMiddleware
from starlette.responses import JSONResponse, FileResponse
from starlette.routing import Route
from app_config import PROFILES
import runtime
import tools
import blender_tools
import blender_agent
import image_tools
import task_tools
import artifact_tools
import media_tools
import code_agent
import desktop_tools
import browser_tools
import job_manager
from auth import BearerAuthMiddleware
from tool_bridge import async_tool, project_filtered_list

ACCESS_MODES = tuple(PROFILES)
SYSTEM_TOOLS = [code_agent.run_command, tools.read_file, tools.write_file, tools.edit_file,
                tools.list_directory, tools.find_files, tools.grep_search,
                tools.get_file_info, tools.manage_file, tools.get_system_info]
READ_TOOLS = {"read_file", "read_files", "list_directory", "find_files", "grep_search", "search_code",
    "get_file_info", "get_system_info", "get_project_context", "git_status", "git_diff",
    "get_project_instructions", "inspect_code", "get_code_analysis_status",
    "get_scene_info", "get_object_info", "get_blender_context", "validate_scene", "get_blender_status",
    "list_checkpoints", "get_operation_status", "get_task_context", "list_tasks", "get_agent_instructions", "get_task_review",
    "get_job_status", "get_job_result", "list_jobs", "view_image", "view_images", "view_artifact",
    "list_artifacts", "get_viewport_screenshot", "get_multiview_screenshot", "capture_desktop",
    "list_windows", "list_processes", "browser_read", "browser_screenshot",
    "get_artifact_link", "get_browser_status", "get_polyhaven_status", "get_polyhaven_categories", "search_polyhaven_assets",
    "get_sketchfab_status", "search_sketchfab_models", "get_sketchfab_model_preview",
    "get_hyper3d_status", "poll_rodin_job_status", "get_hunyuan3d_status", "poll_hunyuan_job_status"}


def available_tool_groups() -> dict:
    core = [blender_agent.OVERRIDES.get(fn.__name__, fn) for fn in blender_tools.ALL_BLENDER_TOOLS[:10]]
    return {
        "tasks": task_tools.ALL_TASK_TOOLS + job_manager.ALL_JOB_TOOLS,
        "artifacts": artifact_tools.ALL_ARTIFACT_TOOLS + media_tools.ALL_MEDIA_TOOLS,
        "code": SYSTEM_TOOLS + code_agent.ALL_CODE_TOOLS + image_tools.ALL_IMAGE_TOOLS + artifact_tools.ALL_CONTENT_TOOLS,
        "blender": core + blender_agent.EXTRA_BLENDER_TOOLS,
        "assets": blender_tools.ALL_BLENDER_TOOLS[10:],
        "desktop": desktop_tools.ALL_DESKTOP_TOOLS,
        "browser": browser_tools.ALL_BROWSER_TOOLS,
    }


def get_active_tools(access_mode: str = "full", enabled_groups: list[str] | None = None,
                     disabled_tools: list[str] | None = None) -> list:
    if access_mode not in PROFILES:
        raise ValueError(f"Unknown access mode: {access_mode!r}")
    groups = PROFILES[access_mode] & set(enabled_groups if enabled_groups is not None else PROFILES[access_mode])
    disabled = set(disabled_tools or [])
    return [fn for group, fns in available_tool_groups().items() if group in groups
            for fn in fns if fn.__name__ not in disabled]


def create_mcp_app(bearer_token: str, allow_anonymous: bool = False, access_mode: str = "full",
                   config=None, control_token: str = "", stop_callback=None):
    config = config or replace(runtime.config(), access_mode=access_mode)
    config.validate()
    active_tools = get_active_tools(config.access_mode, config.enabled_groups, config.disabled_tools)
    runtime.initialize(config, runtime.store().directory)
    from usage_stats import recover
    for store in [runtime.base_store(), *runtime._profile_stores.values()]:
        recover(store)
    tools.DEFAULT_WORKSPACE = config.workspace
    blender_tools._client.host = config.blender_host
    blender_tools._client.port = config.blender_port
    # Task/job state lives in SQLite, not in HTTP transport sessions. Keeping an
    # idle GET stream for every discovery client caused unbounded reconnects.
    mcp = FastMCP("AgentBox", instructions=task_tools.AGENT_INSTRUCTIONS,
                  json_response=True, stateless_http=True)
    mcp.settings.transport_security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    runtime.tool_registry = {fn.__name__: fn for profile in profiles(config) if profile.get('enabled', True)
        for fn in get_active_tools(effective_config(config, profile['id']).access_mode, config.enabled_groups, config.disabled_tools)}
    runtime.tool_groups = {fn.__name__: group for group, fns in available_tool_groups().items() for fn in fns}
    for fn in active_tools:
        read_only = fn.__name__ in READ_TOOLS
        annotations = ToolAnnotations(readOnlyHint=read_only,
            destructiveHint=fn.__name__ in {"manage_file", "terminate_process", "restore_checkpoint",
                                          "run_command", "execute_blender_code", "run_blender_script", "desktop_hotkey"},
            idempotentHint=read_only,
            openWorldHint=runtime.tool_groups[fn.__name__] in ("assets", "browser"))
        mcp.tool(structured_output=False, annotations=annotations)(async_tool(fn, runtime.tool_groups[fn.__name__]))
    # tools/list honours the calling agent's project .agentbox.json (read per request).
    mcp._mcp_server.list_tools()(project_filtered_list(mcp))
    base = mcp.streamable_http_app()
    profile_apps = {}
    for profile in profiles(config)[1:]:
        if not profile.get('enabled', True):
            continue
        cfg = effective_config(config, profile['id'])
        agent_mcp = FastMCP('AgentBox · ' + profile['name'], instructions=task_tools.AGENT_INSTRUCTIONS,
                            json_response=True, stateless_http=True)
        agent_mcp.settings.transport_security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
        for fn in get_active_tools(cfg.access_mode, cfg.enabled_groups, cfg.disabled_tools):
            read_only = fn.__name__ in READ_TOOLS
            agent_mcp.tool(structured_output=False, annotations=ToolAnnotations(readOnlyHint=read_only,
                destructiveHint=not read_only, idempotentHint=read_only,
                openWorldHint=runtime.tool_groups[fn.__name__] in ('browser', 'assets')))(async_tool(fn, runtime.tool_groups[fn.__name__]))
        agent_mcp._mcp_server.list_tools()(project_filtered_list(agent_mcp))
        agent_app = agent_mcp.streamable_http_app()
        for route in agent_mcp.sse_app().routes:
            if not any(getattr(r, 'path', None) == route.path for r in agent_app.routes):
                agent_app.routes.append(route)
        profile_apps[profile['id']] = agent_app
    original_lifespan = base.router.lifespan_context
    @asynccontextmanager
    async def lifespan(app):
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(original_lifespan(app))
            for agent_app in profile_apps.values():
                await stack.enter_async_context(agent_app.router.lifespan_context(agent_app))
            yield
    base.router.lifespan_context = lifespan
    async def no_background_stream(request):
        # Stateless clients need only POST. The SDK otherwise accepts GET and
        # holds an idle SSE channel even when there is no session to maintain.
        return JSONResponse({"error": "Method not allowed", "message": "Use POST for MCP requests"},
                            status_code=405, headers={"Allow": "POST"})
    base.routes.insert(0, Route("/mcp", no_background_stream, methods=["GET", "HEAD"]))
    for agent_app in profile_apps.values():
        agent_app.routes.insert(0, Route('/mcp', no_background_stream, methods=['GET', 'HEAD']))
    for route in mcp.sse_app().routes:
        if not any(getattr(r, "path", None) == route.path for r in base.routes):
            base.routes.append(route)

    async def admin(request):
        supplied = request.headers.get("authorization", "")
        if not control_token or not hmac.compare_digest(supplied, "Bearer " + control_token):
            return JSONResponse({"error": "Private app control API"}, status_code=401)
        action = request.path_params["action"]
        if action == 'apply-workspaces' and request.method == 'POST':
            try:
                payload = await request.json()
                return JSONResponse({'workspaces': runtime.apply_workspaces(payload['workspaces'])})
            except (ValueError, KeyError, TypeError, OSError) as error:
                return JSONResponse({'error': str(error)}, status_code=400)
        if action == "state":
            current = runtime.base_config()
            return JSONResponse({"status": "online", "access_mode": current.access_mode,
                "tool_count": len(active_tools), "groups": sorted(current.groups()), "workspace": current.workspace})
        if action == "tools":
            listed = await mcp.list_tools()
            return JSONResponse({"tools": [t.model_dump(mode="json", exclude_none=True) |
                                 {"group": runtime.tool_groups[t.name]} for t in listed]})
        if action in ("tasks", "jobs", "artifacts", "checkpoints"):
            kind = {"tasks": "task", "jobs": "job", "artifacts": "artifact", "checkpoints": "checkpoint"}[action]
            return JSONResponse({"items": runtime.store().list(kind, limit=100)})
        if action == "stop" and request.method == "POST":
            if stop_callback: stop_callback()
            return JSONResponse({"stopping": True})
        if action == "cancel-job" and request.method == "POST":
            try:
                payload = await request.json()
                for profile_id, store in [('default', runtime.base_store()), *runtime._profile_stores.items()]:
                    try:
                        store.get('job', payload['job_id'])
                    except Exception:
                        continue
                    with use_profile(profile_id):
                        return JSONResponse(job_manager.cancel_job(payload['job_id']))
                raise ValueError('Задание не найдено')
            except Exception as error:
                return JSONResponse({"error": str(error)}, status_code=400)
        if action == "artifact":
            try:
                for profile_id, store in [('default', runtime.base_store()), *runtime._profile_stores.items()]:
                    try:
                        store.get('artifact', request.query_params['id'])
                    except Exception:
                        continue
                    with use_profile(profile_id):
                        record, path = artifact_tools.resolve_artifact(request.query_params['id'])
                        return FileResponse(path, media_type=record['mime_type'])
                raise ValueError('Артефакт не найден')
            except Exception as error:
                return JSONResponse({"error": str(error)}, status_code=404)
        return JSONResponse({"error": "Not found"}, status_code=404)

    base.routes.append(Route("/admin/{action}", admin, methods=["GET", "POST"]))
    async def dispatch(scope, receive, send):
        target = profile_apps.get(scope.get('agentbox_profile'), base) if not scope.get('path', '').startswith('/admin/') else base
        await target(scope, receive, send)
    protected = BearerAuthMiddleware(dispatch, token=bearer_token, allow_anonymous=allow_anonymous,
                                     access_mode=config.access_mode, control_token=control_token)
    app = CORSMiddleware(protected, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
    app.mcp, app.config = mcp, config
    return app
