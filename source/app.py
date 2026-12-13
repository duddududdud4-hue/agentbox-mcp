"""Portable desktop entry point, also used to spawn owned server/helpers."""
import os
import sys
from pathlib import Path


def configure_utf8_streams():
    """Frozen/QProcess entry points can inherit a Windows ANSI stream encoding."""
    for name in ("stdin", "stdout", "stderr"):
        stream = getattr(sys, name)
        if stream is None and getattr(sys, "frozen", False):
            stream = open(os.devnull, "r" if name == 'stdin' else "w", encoding="utf-8", errors="strict" if name == 'stdin' else "backslashreplace")
            setattr(sys, name, stream)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="strict" if name == 'stdin' else "backslashreplace")
            except (OSError, ValueError):
                pass


def main():
    configure_utf8_streams()
    if "--server" in sys.argv:
        from main import main as server_main
        server_main([a for a in sys.argv[1:] if a != "--server"])
    elif "--install-browser" in sys.argv:
        from app_config import data_directory
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(data_directory() / "browsers")
        from playwright.__main__ import main as playwright_main
        sys.argv = [sys.argv[0], "install", "chromium"]
        playwright_main()
    else:
        import subprocess
        root = Path(__file__).resolve().parent.parent
        packaged = root / 'AgentBox_App' / 'AgentBox.exe'
        if packaged.is_file():
            subprocess.Popen([str(packaged)], cwd=root)
        else:
            electron = root / 'source' / 'electron'
            executable = electron / 'node_modules' / 'electron' / 'dist' / 'electron.exe'
            if not executable.is_file():
                raise RuntimeError('Установите зависимости по инструкции source/README.md или запустите готовый EXE.')
            subprocess.Popen([str(executable), str(electron)], cwd=electron)


if __name__ == "__main__":
    main()
