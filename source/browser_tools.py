"""Persistent Playwright browser operated in a dedicated thread."""
from __future__ import annotations

import atexit
import os
import queue
import threading
import uuid
from concurrent.futures import Future
from contextvars import copy_context
from agent_profiles import identity
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import url2pathname
from typing import Literal
import runtime
from artifact_tools import resolve_artifact, register_file, image_content
from state_store import ToolFailure

_worker = None
_workers = {}
_guard = threading.Lock()


class BrowserWorker:
    def __init__(self):
        self.requests = queue.Queue()
        self.thread = threading.Thread(target=copy_context().run, args=(self._run,), daemon=True, name="agentbox-browser")
        self.thread.start()

    def call(self, action, **kwargs):
        future = Future()
        self.requests.put((future, action, kwargs))
        try:
            return future.result(timeout=65)
        except TimeoutError:
            raise ToolFailure("browser_timeout", "Браузер не ответил за 65 секунд")

    def _run(self):
        playwright = browser = context = None
        pages = {}
        while True:
            future, action, options = self.requests.get()
            if action == "shutdown":
                break
            try:
                if playwright is None:
                    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(runtime.base_store().directory / "browsers")
                    from playwright.sync_api import sync_playwright
                    try:
                        playwright = sync_playwright().start()
                        browser = playwright.chromium.launch(headless=runtime.config().browser_headless)
                        context = browser.new_context(viewport={"width": 1440, "height": 1000})
                    except Exception as error:
                        if browser:
                            browser.close()
                        if playwright:
                            playwright.stop()
                        playwright = browser = context = None
                        if "Executable doesn't exist" in str(error):
                            raise ToolFailure("browser_not_installed", "Установите Chromium кнопкой «Установить Chromium» в настройках AgentBox") from error
                        raise ToolFailure("browser_launch_failed", "Chromium не запустился: " + str(error)[:500]) from error
                if action == "status":
                    result = {"ready": True, "version": browser.version,
                              "headless": runtime.config().browser_headless}
                elif action == "navigate":
                    session = options.get("session_id") or uuid.uuid4().hex
                    page = pages.get(session)
                    if page is None:
                        page = pages[session] = context.new_page()
                    page.goto(options["url"], wait_until="domcontentloaded", timeout=45000)
                    result = {"session_id": session, "url": page.url, "title": page.title()}
                elif action == "list":
                    result = {"sessions": [{"session_id": s, "url": p.url, "title": p.title()} for s, p in pages.items()]}
                else:
                    session = options["session_id"]
                    if session not in pages:
                        raise ToolFailure("browser_session_missing", "Сессия не найдена")
                    page = pages[session]
                    if action == "read":
                        result = {"session_id": session, "url": page.url, "title": page.title(),
                                  "text": page.locator("body").inner_text(timeout=10000)[:options["max_characters"]],
                                  "links": page.locator("a[href]").evaluate_all("(items) => items.slice(0,100).map(x => ({text:x.innerText,url:x.href}))")}
                    elif action == "screenshot":
                        path = runtime.artifact_directory() / (uuid.uuid4().hex + ".png")
                        page.screenshot(path=str(path), full_page=options["full_page"], timeout=30000)
                        record = register_file(path, "browser", options.get("task_id", ""), {"url": page.url})
                        import json
                        result = [json.dumps(record, ensure_ascii=False)] + image_content(path, options["max_size"])
                    elif action == "click":
                        page.locator(options["selector"]).click(timeout=15000)
                        result = {"clicked": options["selector"], "url": page.url}
                    elif action == "fill":
                        page.locator(options["selector"]).fill(options["text"], timeout=15000)
                        result = {"filled": options["selector"]}
                    elif action == "evaluate":
                        result = {"result": page.evaluate(options["script"])}
                    elif action == "close":
                        page.close()
                        del pages[session]
                        result = {"closed": session}
                    else:
                        raise ToolFailure("browser_action_invalid", "Неизвестное действие")
                future.set_result(result)
            except Exception as error:
                future.set_exception(error)
        if browser:
            browser.close()
        if playwright:
            playwright.stop()


def worker():
    global _worker
    with _guard:
        if identity.get() == 'default':
            if _worker is None:
                _worker = BrowserWorker()
            return _worker
        if identity.get() not in _workers:
            _workers[identity.get()] = BrowserWorker()
        return _workers[identity.get()]


def shutdown_browser():
    global _worker
    with _guard:
        if _worker is not None:
            _worker.requests.put((Future(), "shutdown", {}))
            _worker.thread.join(timeout=5)
            _worker = None
        for item in _workers.values():
            item.requests.put((Future(), 'shutdown', {}))
            item.thread.join(timeout=5)
        _workers.clear()


def get_browser_status() -> dict:
    """Actually launch/check Chromium and report readiness, version or a specific cause.
    Missing installation differs from launch failure; this does not install anything."""
    try:
        return worker().call("status")
    except ToolFailure as error:
        return {"ready": False, "error": {"code": error.code, "message": str(error)}}


def browser_navigate(url: str = "", artifact_id: str = "", session_id: str = "") -> dict:
    """Open a website, a local file (path or file:// URL, e.g. an HTML report) or a registered
    HTML/SVG visualization in an isolated browser session.
    Returns a session ID for read/click/fill/screenshot. Chromium must be installed in settings."""
    if artifact_id:
        _, path = resolve_artifact(artifact_id)
        if path.suffix.lower() not in (".html", ".svg"):
            raise ToolFailure("invalid_browser_artifact", "Браузерный предпросмотр доступен для HTML/SVG")
        url = path.as_uri()
    elif urlparse(url).scheme not in ("http", "https"):
        import tools
        parsed = urlparse(url)
        local = Path(url2pathname(parsed.path)) if parsed.scheme == "file" else tools.resolve_path(url) if url.strip() else None
        if local is None or not local.is_file():
            raise ToolFailure("invalid_browser_url", "Передайте HTTP/HTTPS URL, путь к существующему локальному файлу или ID артефакта")
        url = local.resolve().as_uri()
    return worker().call("navigate", url=url, session_id=session_id)


def browser_read(session_id: str, max_characters: int = 20000) -> dict:
    """Read the rendered page's text and links with bounded output."""
    return worker().call("read", session_id=session_id, max_characters=max(1000, min(max_characters, 100000)))


def browser_screenshot(session_id: str, full_page: bool = False, max_size: int = 1600, task_id: str = "") -> list:
    """Return a real browser screenshot for visual verification of HTML/content/UI."""
    return worker().call("screenshot", session_id=session_id, full_page=full_page,
                         max_size=max_size, task_id=task_id)


def browser_interact(session_id: str, action: Literal["click", "fill"], selector: str, text: str = "") -> dict:
    """Click a CSS locator or fill an input in the selected browser session."""
    return worker().call(action, session_id=session_id, selector=selector, text=text)


def browser_evaluate(session_id: str, script: str) -> dict:
    """Evaluate JavaScript inside the page for DOM inspection or interaction."""
    return worker().call("evaluate", session_id=session_id, script=script)


def browser_sessions(session_id: str = "", close: bool = False) -> dict:
    """List browser sessions or close the specified session."""
    if close:
        return worker().call("close", session_id=session_id)
    return worker().call("list")


ALL_BROWSER_TOOLS = [get_browser_status, browser_navigate, browser_read, browser_screenshot, browser_interact,
                     browser_evaluate, browser_sessions]
