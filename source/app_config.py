"""Portable configuration. No credentials are embedded in the application."""
from __future__ import annotations

import json
import os
import secrets
import sys
import re
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path


def app_directory() -> Path:
    return Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).parent


def data_directory() -> Path:
    directory = app_directory()
    if not getattr(sys, "frozen", False) and directory.name == "source":
        # The owner's layout keeps data in AgentBox_App next to the sources; a plain checkout uses <repo>/data.
        owner = directory.parent / "AgentBox_App"
        directory = owner if owner.is_dir() else directory.parent
    return Path(os.environ.get("AGENTBOX_DATA_DIR", str(directory / "data"))).resolve()


GROUPS = ("tasks", "artifacts", "code", "blender", "assets", "desktop", "browser")
PROFILES = {
    "full": set(GROUPS),
    "blender": {"tasks", "artifacts", "blender", "assets"},
    "code": {"tasks", "artifacts", "code", "browser"},
    "custom": set(GROUPS),
}


def _integer(value, label: str) -> int:
    # An emptied number field arrives as null; report it instead of a raw TypeError.
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label}: введите число") from None


CONFIG_VERSION = 3


@dataclass
class AppConfig:
    version: int = CONFIG_VERSION
    setup_complete: bool = False
    workspace: str = ""
    port: int = 8765
    access_mode: str = "blender"
    enabled_groups: list[str] = field(default_factory=lambda: list(GROUPS))
    disabled_tools: list[str] = field(default_factory=list)
    bearer_token: str = ""
    auth_enabled: bool = True
    tunnel: str = "none"
    ngrok_token: str = ""
    ngrok_domain: str = ""
    blender_host: str = "127.0.0.1"
    blender_port: int = 9876
    blender_timeout: int = 120
    # A .blend copy before every change. Off: agents request one with checkpoint=true.
    auto_checkpoint: bool = False
    # Empty: launch_blender finds the newest installed Blender.
    blender_executable: str = ""
    image_size: int = 1600
    image_format: str = "png"
    image_delivery: str = "auto"
    browser_headless: bool = True
    max_jobs: int = 3
    model: str = "opus-5.5"
    agent_profiles: list[dict] = field(default_factory=list)
    blender_safe_viewport: bool = True
    blender_viewport_subdivision: int = 1
    # Agent 1 lives at the top level (id "default") so its token, history and OAuth clients stay unchanged.
    agent_name: str = "Агент 1"
    agent_enabled: bool = True

    def agents(self) -> list[dict]:
        """All agents in display order: agent 1 first, then the added ones."""
        return [dict(id='default', name=self.agent_name, token=self.bearer_token, enabled=self.agent_enabled,
                     model=self.model, workspace=self.workspace, access_mode=self.access_mode,
                     blender_host=self.blender_host, blender_port=self.blender_port), *self.agent_profiles]

    def validate(self):
        if self.access_mode not in PROFILES:
            raise ValueError("Агент 1: неизвестный профиль доступа")
        if self.tunnel not in ("none", "auto", "ngrok", "cloudflare", "tailscale"):
            raise ValueError("Неизвестный тип туннеля")
        if not 1024 <= _integer(self.port, "Порт MCP") <= 65535:
            raise ValueError("Некорректный порт MCP: укажите число от 1024 до 65535")
        if not 1 <= _integer(self.blender_port, "Агент 1: порт Blender") <= 65535:
            raise ValueError("Агент 1: порт Blender должен быть от 1 до 65535")
        if not 10 <= _integer(self.blender_timeout, "Таймаут Blender") <= 3600:
            raise ValueError("Таймаут Blender должен быть от 10 до 3600 секунд")
        if not 256 <= _integer(self.image_size, "Размер изображений") <= 4096:
            raise ValueError("Размер изображений должен быть от 256 до 4096")
        if not 1 <= _integer(self.max_jobs, "Число фоновых заданий") <= 8:
            raise ValueError("Число фоновых заданий должно быть от 1 до 8")
        if self.image_format not in ("png", "jpeg"):
            raise ValueError("Формат изображений: png или jpeg")
        if self.image_delivery not in ("auto", "native", "links", "both"):
            raise ValueError("Передача изображений: auto, native, links или both")
        if set(self.enabled_groups) - set(GROUPS):
            raise ValueError("Неизвестная группа инструментов")
        if self.model not in ('opus-5.5', 'sonnet-5.5'):
            raise ValueError('Агент 1: выберите Opus 5.5 или Sonnet 5.5')
        if not isinstance(self.blender_executable, str):
            raise ValueError('Путь к Blender должен быть строкой')
        if not 0 <= _integer(self.blender_viewport_subdivision, 'Подразделение во вьюпорте') <= 3:
            raise ValueError('Подразделение во вьюпорте: 0–3')
        if not isinstance(self.agent_name, str) or not self.agent_name.strip() or len(self.agent_name) > 80:
            raise ValueError('Агент 1: название должно содержать 1–80 символов')
        if not str(self.workspace or '').strip() or not str(self.blender_host or '').strip():
            raise ValueError('Агент 1: задайте рабочую папку и адрес Blender')
        if len(self.agent_profiles) > 16:
            raise ValueError('Можно добавить до 16 агентов')
        ids, tokens = {'default'}, {self.bearer_token}
        for number, profile in enumerate(self.agent_profiles, 2):
            label = f'Агент {number}'
            if not isinstance(profile, dict) or not re.fullmatch(r'[a-z0-9_-]{1,48}', str(profile.get('id', ''))):
                raise ValueError(f'{label}: некорректный ID')
            if profile['id'] in ids or not profile.get('token') or profile['token'] in tokens:
                raise ValueError(f'{label}: ID и токен должны быть уникальны')
            ids.add(profile['id']); tokens.add(profile['token'])
            if not isinstance(profile.get('name'), str) or not profile['name'].strip() or len(profile['name']) > 80:
                raise ValueError(f'{label}: название должно содержать 1–80 символов')
            if profile.get('access_mode') not in PROFILES or profile.get('model') not in ('opus-5.5', 'sonnet-5.5'):
                raise ValueError(f'{label}: некорректный доступ или модель')
            if not str(profile.get('workspace') or '').strip() or not str(profile.get('blender_host') or '').strip():
                raise ValueError(f'{label}: задайте рабочую папку и адрес Blender')
            if not 1 <= _integer(profile.get('blender_port'), f'{label}: порт Blender') <= 65535:
                raise ValueError(f'{label}: порт Blender должен быть от 1 до 65535')
        active = [(number, agent) for number, agent in enumerate(self.agents(), 1) if agent.get('enabled', True)]
        if not active:
            raise ValueError('Включите хотя бы одного агента')
        if not self.auth_enabled and (self.agent_profiles or not self.agent_enabled):
            raise ValueError('Для нескольких агентов включите авторизацию')
        # Agents may share one workspace. Only a Blender instance is exclusive: its scene is a single shared state.
        endpoints = {}
        for number, agent in active:
            if not PROFILES[agent['access_mode']] & set(self.enabled_groups) & {'blender', 'assets'}:
                continue
            endpoint = (str(agent['blender_host']).strip().casefold(), int(agent['blender_port']))
            if endpoint in endpoints:
                raise ValueError(f'Агентам {endpoints[endpoint]} и {number} нужны разные экземпляры Blender и порты (например, 9876 и 9877)')
            endpoints[endpoint] = number
        if self.setup_complete and not Path(self.workspace).is_dir():
            raise ValueError("Агент 1: выберите существующую рабочую папку")
        return self

    def groups(self) -> set[str]:
        return PROFILES[self.access_mode] & set(self.enabled_groups)

    def public(self) -> dict:
        result = asdict(self)
        for key in ("bearer_token", "ngrok_token"):
            result[key] = bool(result[key])
        result['agent_profiles'] = [dict(p, token=bool(p['token'])) for p in result['agent_profiles']]
        return result


def load_config(path: Path | None = None, migrate_legacy: bool = False) -> AppConfig:
    path = path or data_directory() / "config.json"
    config = AppConfig()
    if path.exists():
        raw = json.loads(path.read_text(encoding="utf-8"))
        allowed = {f.name for f in fields(AppConfig)}
        config = AppConfig(**{k: v for k, v in raw.items() if k in allowed})
        if int(raw.get("version") or 0) < 3:
            # Before 3, a ~10 MB .blend copy was written before every call by default.
            config.auto_checkpoint = False
        config.version = CONFIG_VERSION
    elif migrate_legacy and (app_directory() / ".env").exists():
        from dotenv import dotenv_values
        legacy = dotenv_values(app_directory() / ".env")
        config.bearer_token = legacy.get("MCP_BEARER_TOKEN") or ""
        config.ngrok_token = legacy.get("NGROK_AUTHTOKEN") or ""
        config.ngrok_domain = legacy.get("NGROK_DOMAIN") or ""
        config.blender_host = legacy.get("BLENDER_HOST") or config.blender_host
        config.blender_port = int(legacy.get("BLENDER_PORT") or config.blender_port)
        config.tunnel = "ngrok" if config.ngrok_token else "none"
    if not config.bearer_token:
        config.bearer_token = "mcp_sec_" + secrets.token_urlsafe(32)
    if not config.workspace:
        config.workspace = str(app_directory() / "Workspace")
    return config.validate()


def save_config(config: AppConfig, path: Path | None = None):
    config.validate()
    path = path or data_directory() / "config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(asdict(config), ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, path)
