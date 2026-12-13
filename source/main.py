"""AgentBox server entry point used by BAT, source CLI and the desktop EXE."""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import secrets
import socket
import sys
from pathlib import Path
import uvicorn
from app_config import AppConfig, app_directory, data_directory, load_config, save_config
import runtime
from server import ACCESS_MODES, create_mcp_app, get_active_tools
from tunnel import create_tunnel, NgrokTunnel, TunnelWatchdog

logger = logging.getLogger("agentbox")


class RedactSecrets(logging.Filter):
    def __init__(self, values):
        super().__init__()
        self.values = [v for v in values if v]

    def filter(self, record):
        message = record.getMessage()
        for value in self.values:
            message = message.replace(value, "[REDACTED]")
        record.msg, record.args = message, ()
        return True


def setup_logging(config: AppConfig, directory: Path, control_token: str):
    from app import configure_utf8_streams
    configure_utf8_streams()
    secrets_to_hide = [config.bearer_token, config.ngrok_token, control_token,
                       *(profile.get("token", "") for profile in config.agent_profiles)]
    directory.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(directory / "server.log", maxBytes=2_000_000,
                                  backupCount=4, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%H:%M:%S"))
    handler.addFilter(RedactSecrets(secrets_to_hide))
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
    if sys.stdout is not None:
        stream = logging.StreamHandler(sys.stdout)
        stream.setFormatter(handler.formatter)
        stream.addFilter(RedactSecrets(secrets_to_hide))
        logging.getLogger().addHandler(stream)
    logging.getLogger("httpx").setLevel(logging.WARNING)


def write_status(directory: Path, **payload):
    path = directory / "runtime.json"
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(dict(pid=os.getpid(), **payload), ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, path)


def print_banner(config, public_url):
    endpoint = (public_url or f"http://127.0.0.1:{config.port}") + "/mcp"
    print("\n" + "=" * 72)
    print(" AGENTBOX 2 • MCP / BLENDER / CODE / CONTENT / DESKTOP")
    print("=" * 72)
    print(f"Profile: {config.access_mode} | Tools: {len(runtime.tool_registry)}")
    print(f"Workspace: {config.workspace}")
    print(f"MCP URL: {endpoint}")
    print(f"SSE URL: {endpoint[:-4]}/sse")
    print("Authentication: " + ("Bearer token / OAuth" if config.auth_enabled else "disabled"))
    if config.access_mode in ("blender", "code"):
        print("Profiles limit MCP tools. Blender Python and shell commands retain OS process permissions.")
    print("Connection token is available in the desktop application or local config.")
    print("Press Ctrl+C to stop.\n", flush=True)


async def async_main(args):
    config_path = Path(args.config).resolve() if args.config else data_directory() / "config.json"
    directory = config_path.parent
    config = load_config(config_path, migrate_legacy=not bool(args.config))
    if not args.config and not config_path.exists():
        config.workspace = str(Path(args.workspace or os.getcwd()).resolve())
        config.access_mode = args.access_mode or "full"
    for argument, attribute in (("port", "port"), ("workspace", "workspace"),
            ("access_mode", "access_mode"), ("ngrok_token", "ngrok_token"),
            ("ngrok_domain", "ngrok_domain"), ("tunnel", "tunnel"), ("token", "bearer_token"),
            ("blender_host", "blender_host"), ("blender_port", "blender_port")):
        value = getattr(args, argument, None)
        if value is not None:
            setattr(config, attribute, value)
    if args.no_tunnel:
        config.tunnel = "none"
    if args.no_auth:
        config.auth_enabled = False
    if args.new_token:
        config.bearer_token = "mcp_sec_" + secrets.token_urlsafe(32)
    config.workspace = str(Path(config.workspace).resolve())
    Path(config.workspace).mkdir(parents=True, exist_ok=True)
    config.validate()
    # Every agent may point to its own folder or share one; create any that were removed since the last run.
    for agent in config.agents():
        Path(agent["workspace"]).mkdir(parents=True, exist_ok=True)
    if not config_path.exists() or args.new_token:
        save_config(config, config_path)
    control_token = args.control_token or secrets.token_urlsafe(32)
    runtime.initialize(config, directory)
    setup_logging(config, directory / "logs", control_token)
    write_status(directory, status="starting", port=config.port, access_mode=config.access_mode,
                 public_url="", tool_count=0)
    tunnel = None
    watchdog = None
    server = None
    try:
        # Fail before opening a tunnel if another program already owns the local port.
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", config.port))
            except OSError as error:
                raise RuntimeError(f"Порт {config.port} занят. Остановите прежний сервер или выберите другой порт в настройках.") from error
        def stop():
            if server is not None:
                server.should_exit = True
        app = create_mcp_app(config.bearer_token, not config.auth_enabled, config.access_mode,
                             config=config, control_token=control_token, stop_callback=stop)
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=config.port,
                                log_level="warning", access_log=False, log_config=None,
                                timeout_graceful_shutdown=10))
        server_task = asyncio.create_task(server.serve())
        while not server.started and not server_task.done():
            await asyncio.sleep(.05)
        if not server.started:
            await server_task
            raise RuntimeError("Не удалось запустить локальный сервер")
        def publish(public_url, tunnel_error=""):
            for value in (config.bearer_token, config.ngrok_token, control_token,
                          *(profile.get("token", "") for profile in config.agent_profiles)):
                if value: tunnel_error = tunnel_error.replace(value, "[REDACTED]")
            if public_url:
                runtime.public_url = public_url
            write_status(directory, status="online", port=config.port, access_mode=config.access_mode,
                         public_url=public_url, tunnel_error=tunnel_error,
                         mcp_transport="stateless-json",
                         tunnel_reused=bool(tunnel and getattr(tunnel, "reused", False)),
                         tool_count=len(runtime.tool_registry), groups=sorted(config.groups()))
        public_url, tunnel_error = "", ""
        if config.tunnel != "none":
            tunnel = create_tunnel(config.port, config.tunnel,
                                   config.ngrok_token or None, config.ngrok_domain or None)
            try:
                logger.info("Открывается %s туннель", config.tunnel)
                public_url = await tunnel.start(timeout=25)
            except Exception as error:
                tunnel_error = str(error)
                logger.warning("Туннель недоступен. Локальный сервер работает: %s", error)
                tunnel.stop()
        publish(public_url, tunnel_error)
        print_banner(config, public_url)
        if tunnel:
            # The watchdog retries a failed start and restarts a tunnel whose public route went dead.
            watchdog = asyncio.create_task(TunnelWatchdog(tunnel, publish, public_url).run())
        await server_task
    except (KeyboardInterrupt, asyncio.CancelledError):
        if server:
            server.should_exit = True
    except Exception as error:
        logger.exception("Ошибка запуска сервера")
        write_status(directory, status="error", port=config.port, error=str(error), public_url="")
        raise
    finally:
        from browser_tools import shutdown_browser
        await asyncio.to_thread(shutdown_browser)
        if watchdog:
            watchdog.cancel()
            try:
                await watchdog
            except (asyncio.CancelledError, Exception):
                pass
        if tunnel:
            # A Cloudflare quick tunnel outlives a short restart: its random URL cannot be opened again.
            getattr(tunnel, "release", tunnel.stop)()
        if runtime.jobs:
            runtime.jobs.close()
        if 'server_task' in locals() and not server_task.done():
            server.should_exit = True
            try:
                await asyncio.wait_for(server_task, 12)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                server_task.cancel()
        if (directory / "runtime.json").exists():
            state = json.loads((directory / "runtime.json").read_text(encoding="utf-8"))
            if state.get("status") != "error":
                write_status(directory, status="stopped", port=config.port, public_url="")
        logger.info("Сервер остановлен")


def main(argv=None):
    parser = argparse.ArgumentParser(description="AgentBox 2: portable MCP server")
    parser.add_argument("--config")
    parser.add_argument("--control-token")
    parser.add_argument("--port", type=int)
    parser.add_argument("--workspace")
    parser.add_argument("--access-mode", choices=ACCESS_MODES)
    parser.add_argument("--tunnel", choices=["none", "auto", "ngrok", "cloudflare", "tailscale"])
    parser.add_argument("--ngrok-token")
    parser.add_argument("--ngrok-domain")
    parser.add_argument("--token")
    parser.add_argument("--blender-host")
    parser.add_argument("--blender-port", type=int)
    parser.add_argument("--new-token", action="store_true")
    parser.add_argument("--no-tunnel", action="store_true")
    parser.add_argument("--no-auth", action="store_true")
    args = parser.parse_args(argv)
    asyncio.run(async_main(args))


if __name__ == "__main__":
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    main()
