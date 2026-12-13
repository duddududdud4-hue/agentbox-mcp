"""Explicit Windows desktop and process tools, available only in full/custom profiles."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import functools
import os
import threading
import time
from typing import Literal
import psutil
from PIL import ImageGrab
import runtime
from artifact_tools import save_image, image_content
from pathlib import Path
from state_store import ToolFailure

_input_lock = threading.RLock()


def _exclusive_input(fn):
    @functools.wraps(fn)
    def call(*args, **kwargs):
        with _input_lock:
            return fn(*args, **kwargs)
    return call


def _windows():
    if os.name != "nt":
        raise ToolFailure("windows_required", "Инструмент предназначен для Windows")
    return ctypes.windll.user32


def list_windows() -> dict:
    """List visible Windows windows with stable HWND, process ID, title and bounds.
    Identify the exact window before interacting with the desktop."""
    user = _windows()
    items = []
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def callback(hwnd, _):
        if user.IsWindowVisible(hwnd):
            length = user.GetWindowTextLengthW(hwnd)
            if length:
                buffer = ctypes.create_unicode_buffer(length + 1)
                user.GetWindowTextW(hwnd, buffer, length + 1)
                pid, rect = wintypes.DWORD(), wintypes.RECT()
                user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                user.GetWindowRect(hwnd, ctypes.byref(rect))
                items.append({"window_id": int(hwnd), "pid": pid.value, "title": buffer.value,
                              "bounds": [rect.left, rect.top, rect.right, rect.bottom]})
        return True
    user.EnumWindows(callback_type(callback), 0)
    user.GetForegroundWindow.restype = wintypes.HWND
    return {"windows": items, "foreground_window": int(user.GetForegroundWindow() or 0)}


@_exclusive_input
def focus_window(window_id: int) -> dict:
    """Focus a listed window and verify its actual foreground HWND. Windows may refuse;
    never type until focused=true. Restores a minimized window without unmaximizing it."""
    user = _windows()
    hwnd = wintypes.HWND(window_id)
    if not user.IsWindow(hwnd):
        raise ToolFailure("window_missing", "Окно больше не существует")
    user.GetForegroundWindow.restype = wintypes.HWND
    if user.IsIconic(hwnd):
        user.ShowWindow(hwnd, 9)
    for attempt in range(2):
        attached = []
        if attempt:
            # Attach only while requesting focus; no synthetic Alt key or focus theft
            # through a permanent input-queue attachment.
            current = ctypes.windll.kernel32.GetCurrentThreadId()
            foreground = user.GetForegroundWindow()
            threads = {user.GetWindowThreadProcessId(hwnd, None)}
            if foreground:
                threads.add(user.GetWindowThreadProcessId(wintypes.HWND(foreground), None))
            for target in threads:
                if target and target != current and user.AttachThreadInput(current, target, True):
                    attached.append(target)
        try:
            user.BringWindowToTop(hwnd)
            user.SetForegroundWindow(hwnd)
            deadline = time.monotonic() + .2
            while time.monotonic() < deadline:
                actual = int(user.GetForegroundWindow() or 0)
                if actual == window_id:
                    return {"window_id": window_id, "focused": True, "foreground_window": actual}
                time.sleep(.02)
        finally:
            for target in reversed(attached):
                user.AttachThreadInput(current, target, False)
    return {"window_id": window_id, "focused": False,
            "foreground_window": int(user.GetForegroundWindow() or 0),
            "message": "Windows не передала фокус. Ввод не выполнялся."}


def _print_window(hwnd: int, width: int, height: int):
    """Render one window by itself, even when other windows cover it (PrintWindow, full content).
    Returns a PIL image, or None when Windows cannot render it or the result is blank."""
    if width <= 0 or height <= 0:
        return None
    from PIL import Image
    user, gdi = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")  # private copies: prototypes stay local
    handle = wintypes.HANDLE
    user.GetDC.restype, user.GetDC.argtypes = handle, [wintypes.HWND]
    user.ReleaseDC.argtypes = [wintypes.HWND, handle]
    user.PrintWindow.argtypes = [wintypes.HWND, handle, wintypes.UINT]
    gdi.CreateCompatibleDC.restype, gdi.CreateCompatibleDC.argtypes = handle, [handle]
    gdi.CreateCompatibleBitmap.restype, gdi.CreateCompatibleBitmap.argtypes = handle, [handle, ctypes.c_int, ctypes.c_int]
    gdi.SelectObject.restype, gdi.SelectObject.argtypes = handle, [handle, handle]
    gdi.DeleteObject.argtypes = [handle]
    gdi.DeleteDC.argtypes = [handle]

    class Header(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("width", wintypes.LONG), ("height", wintypes.LONG), ("planes", wintypes.WORD),
                    ("bits", wintypes.WORD), ("compression", wintypes.DWORD), ("image_size", wintypes.DWORD),
                    ("x_ppm", wintypes.LONG), ("y_ppm", wintypes.LONG), ("used", wintypes.DWORD), ("important", wintypes.DWORD)]
    gdi.GetDIBits.argtypes = [handle, handle, wintypes.UINT, wintypes.UINT, ctypes.c_void_p, ctypes.POINTER(Header), wintypes.UINT]
    screen = user.GetDC(None)
    memory = gdi.CreateCompatibleDC(screen)
    bitmap = gdi.CreateCompatibleBitmap(screen, width, height)
    previous = gdi.SelectObject(memory, bitmap)
    try:
        if not user.PrintWindow(wintypes.HWND(hwnd), memory, 2):  # PW_RENDERFULLCONTENT
            return None
        header = Header(ctypes.sizeof(Header), width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
        pixels = ctypes.create_string_buffer(width * height * 4)
        if gdi.GetDIBits(memory, bitmap, 0, height, pixels, ctypes.byref(header), 0) != height:
            return None
        image = Image.frombuffer("RGBA", (width, height), pixels, "raw", "BGRA", 0, 1).convert("RGB")
    finally:
        gdi.SelectObject(memory, previous)
        gdi.DeleteObject(bitmap)
        gdi.DeleteDC(memory)
        user.ReleaseDC(None, screen)
    return None if image.convert("L").getextrema() == (0, 0) else image


def capture_desktop(window_id: int = 0, max_size: int = 1600, task_id: str = "") -> list:
    """Capture the desktop (window_id=0) or one visible window as a native MCP image and registered artifact.
    A window is rendered by itself, so windows covering it do not appear; the artifact records the method."""
    bbox, image, method = None, None, "screen"
    if window_id:
        window = next((w for w in list_windows()["windows"] if w["window_id"] == window_id), None)
        if not window:
            raise ToolFailure("window_missing", "Окно не найдено")
        if _windows().IsIconic(wintypes.HWND(window_id)):
            raise ToolFailure("window_minimized", "Окно свёрнуто. Разверните его через focus_window и повторите.")
        bbox = tuple(window["bounds"])
        try:
            image = _print_window(window_id, bbox[2] - bbox[0], bbox[3] - bbox[1])
        except Exception:
            image = None
        method = "window" if image is not None else "screen"
    if image is None:
        image = ImageGrab.grab(bbox=bbox, all_screens=True)
    artifact = save_image(image, "desktop", task_id, {"window_id": window_id, "bounds": bbox, "method": method})
    import json
    return [json.dumps(artifact, ensure_ascii=False)] + image_content(Path(artifact["path"]), max_size)


@_exclusive_input
def desktop_click(x: int, y: int, button: Literal["left", "right", "double"] = "left",
                  expected_window_id: int = 0) -> dict:
    """Click screen coordinates after inspecting a screenshot. Optional foreground-window
    precondition prevents typing/clicking into an unexpected application."""
    user = _windows()
    user.GetForegroundWindow.restype = wintypes.HWND
    if expected_window_id and int(user.GetForegroundWindow() or 0) != expected_window_id:
        raise ToolFailure("window_changed", "Активное окно изменилось")
    user.SetCursorPos(x, y)
    flags = (0x0008, 0x0010) if button == "right" else (0x0002, 0x0004)
    for _ in range(2 if button == "double" else 1):
        user.mouse_event(flags[0], 0, 0, 0, 0)
        user.mouse_event(flags[1], 0, 0, 0, 0)
        time.sleep(.05)
    return {"clicked": [x, y], "button": button}


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class INPUTUNION(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("value",)
    _fields_ = [("type", wintypes.DWORD), ("value", INPUTUNION)]


class GUITHREADINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("hwndActive", wintypes.HWND), ("hwndFocus", wintypes.HWND),
                ("hwndCapture", wintypes.HWND), ("hwndMenuOwner", wintypes.HWND),
                ("hwndMoveSize", wintypes.HWND), ("hwndCaret", wintypes.HWND),
                ("rcCaret", wintypes.RECT)]


def _native_edit_target(user, expected_window_id: int) -> int:
    info = GUITHREADINFO(cbSize=ctypes.sizeof(GUITHREADINFO))
    user.GetGUIThreadInfo.argtypes = [wintypes.DWORD, ctypes.POINTER(GUITHREADINFO)]
    if not user.GetGUIThreadInfo(0, ctypes.byref(info)) or not info.hwndFocus:
        return 0
    user.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user.GetAncestor.restype = wintypes.HWND
    root = int(user.GetAncestor(info.hwndFocus, 2) or 0)
    if expected_window_id and root != expected_window_id:
        raise ToolFailure("window_changed", "Фокус находится в другом окне")
    name = ctypes.create_unicode_buffer(256)
    user.GetClassNameW(wintypes.HWND(info.hwndFocus), name, len(name))
    if (name.value.lower() == "edit" or name.value.lower().startswith("richedit")) and user.IsWindowUnicode(wintypes.HWND(info.hwndFocus)):
        return int(info.hwndFocus)
    return 0


@_exclusive_input
def desktop_type(text: str, expected_window_id: int = 0, interval_ms: int = 20,
                 method: Literal["auto", "unicode"] = "auto") -> dict:
    """Insert exact Unicode text into the focused control. Auto uses native Edit/RichEdit
    insertion (including modern Notepad), otherwise paced Unicode key events. Unicode
    forces key events. Does not modify the clipboard. Verify actual document contents;
    typed_characters alone confirms submitted input, not its acceptance by the app."""
    user = _windows()
    user.GetForegroundWindow.restype = wintypes.HWND
    if expected_window_id and int(user.GetForegroundWindow() or 0) != expected_window_id:
        raise ToolFailure("window_changed", "Активное окно изменилось")
    if len(text) > 20000:
        raise ToolFailure("text_too_long", "До 20 000 символов за вызов")
    if not 5 <= interval_ms <= 100:
        raise ToolFailure("invalid_input_interval", "Интервал ввода: от 5 до 100 мс")
    if method not in ("auto", "unicode") or "\0" in text:
        raise ToolFailure("invalid_input_text", "Выберите auto/unicode; нулевые символы не поддерживаются")
    if not text:
        return {"typed_characters": 0, "input_method": "none"}
    target = _native_edit_target(user, expected_window_id) if method == "auto" else 0
    if target:
        if expected_window_id and int(user.GetForegroundWindow() or 0) != expected_window_id:
            raise ToolFailure("window_changed", "Активное окно изменилось")
        result = ctypes.c_size_t()
        user.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, ctypes.c_size_t,
                                            ctypes.c_void_p, wintypes.UINT, wintypes.UINT,
                                            ctypes.POINTER(ctypes.c_size_t)]
        user.SendMessageTimeoutW.restype = ctypes.c_size_t
        buffer = ctypes.create_unicode_buffer(text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n"))
        # EM_REPLACESEL inserts at the caret and retains undo. This avoids the
        # VK_PACKET queue corruption observed in modern Notepad under real load.
        if not user.SendMessageTimeoutW(wintypes.HWND(target), 0x00C2, 1, ctypes.cast(buffer, ctypes.c_void_p),
                                        3, 2000, ctypes.byref(result)):
            raise ToolFailure("input_timeout", "Редактор не подтвердил ввод; проверьте текст перед повтором",
                              operation_may_still_be_running=True)
        return {"typed_characters": len(text), "input_method": "native_edit"}
    user.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
    user.SendInput.restype = wintypes.UINT
    typed = 0
    for char in text.replace("\r\n", "\n").replace("\r", "\n"):
        encoded = char.encode("utf-16-le")
        for index in range(0, len(encoded), 2):
            if expected_window_id and int(user.GetForegroundWindow() or 0) != expected_window_id:
                raise ToolFailure("window_changed", "Активное окно изменилось; ввод остановлен",
                                  typed_characters=typed, partial_input=typed > 0)
            unit = int.from_bytes(encoded[index:index + 2], "little")
            vk, scan, flag = (0x0D, 0, 0) if char == "\n" else (0, unit, 0x0004)
            events = (INPUT * 2)()
            events[0].type = events[1].type = 1
            events[0].ki = KEYBDINPUT(vk, scan, flag, 0, 0)
            events[1].ki = KEYBDINPUT(vk, scan, flag | 0x0002, 0, 0)
            if user.SendInput(2, events, ctypes.sizeof(INPUT)) != 2:
                raise ToolFailure("input_rejected", "Windows отклонила ввод; проверьте права окна",
                                  typed_characters=typed, partial_input=typed > 0)
            # A single large VK_PACKET batch can overwrite the queued character in
            # modern Windows editors. Let the target process each Unicode unit.
            time.sleep(interval_ms / 1000)
        typed += 1
    return {"typed_characters": len(text), "input_method": "paced_unicode"}


@_exclusive_input
def desktop_hotkey(keys: list[str], expected_window_id: int = 0) -> dict:
    """Press a combination such as ['CTRL','S'], ['ALT','TAB'] or ['CTRL','SHIFT','P']."""
    user = _windows()
    user.GetForegroundWindow.restype = wintypes.HWND
    if expected_window_id and int(user.GetForegroundWindow() or 0) != expected_window_id:
        raise ToolFailure("window_changed", "Активное окно изменилось")
    named = {"CTRL": 0x11, "SHIFT": 0x10, "ALT": 0x12, "WIN": 0x5B, "ENTER": 0x0D,
             "ESC": 0x1B, "TAB": 0x09, "BACKSPACE": 0x08, "DELETE": 0x2E,
             "LEFT": 0x25, "UP": 0x26, "RIGHT": 0x27, "DOWN": 0x28, "SPACE": 0x20}
    values = []
    if not keys or len(keys) > 5:
        raise ToolFailure("invalid_hotkey", "Укажите от 1 до 5 клавиш")
    for key in keys:
        key = key.upper()
        value = named.get(key)
        if value is None and len(key) == 1 and key.isascii() and key.isalnum():
            value = ord(key)
        if value is None and key.startswith("F") and key[1:].isdigit() and 1 <= int(key[1:]) <= 24:
            value = 0x70 + int(key[1:]) - 1
        if value is None:
            raise ToolFailure("invalid_key", f"Неизвестная клавиша: {key}")
        values.append(value)
    user.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
    user.SendInput.restype = wintypes.UINT
    pressed = []
    def send(value, up=False):
        event = (INPUT * 1)()
        event[0].type = 1
        # Cursor/navigation keys use the extended-key prefix.
        flags = (1 if value in (0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B) else 0) | (2 if up else 0)
        event[0].ki = KEYBDINPUT(value, 0, flags, 0, 0)
        if user.SendInput(1, event, ctypes.sizeof(INPUT)) != 1:
            raise ToolFailure("input_rejected", "Windows отклонила сочетание клавиш")
        time.sleep(.03)
    try:
        for value in values:
            if expected_window_id and int(user.GetForegroundWindow() or 0) != expected_window_id:
                raise ToolFailure("window_changed", "Активное окно изменилось; сочетание остановлено")
            send(value); pressed.append(value)
    finally:
        # Always release any modifiers already pressed, even when focus changes.
        for value in reversed(pressed):
            send(value, up=True)
    return {"pressed": keys}


def list_processes(filter: str = "", limit: int = 100) -> dict:
    """Inspect running processes, memory usage and process IDs."""
    output = []
    for process in psutil.process_iter(["pid", "name", "memory_info", "status"]):
        try:
            item = process.info
            if filter.lower() not in (item["name"] or "").lower():
                continue
            memory = item.pop("memory_info")
            item["memory_mb"] = round(memory.rss / 1024 / 1024, 1) if memory else 0
            output.append(item)
        except psutil.Error:
            pass
    return {"processes": sorted(output, key=lambda x: x["memory_mb"], reverse=True)[:max(1, min(limit, 500))]}


def terminate_process(pid: int) -> dict:
    """Terminate one explicitly selected process. This can discard unsaved work.
    Core Windows processes and the AgentBox application/server are protected."""
    if pid in (0, 4, os.getpid(), os.getppid()):
        raise ToolFailure("protected_process", "Этот процесс защищён")
    process = psutil.Process(pid)
    if process.name().lower() in ("csrss.exe", "wininit.exe", "winlogon.exe", "lsass.exe", "services.exe", "smss.exe"):
        raise ToolFailure("protected_process", "Системный процесс защищён")
    process.terminate()
    return {"terminated_pid": pid}


ALL_DESKTOP_TOOLS = [list_windows, focus_window, capture_desktop, desktop_click, desktop_type,
                     desktop_hotkey, list_processes, terminate_process]
