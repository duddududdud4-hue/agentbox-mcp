"""Render logo.svg with the project's own Electron and write assets/agentbox.png and a multi-size ICO.

No extra browsers are needed. Usage (from source): python assets/build_icon.py
"""
import shutil
import subprocess
import tempfile
from pathlib import Path
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
ELECTRON = ROOT / 'electron/node_modules/electron/dist/electron.exe'
SIZES = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)

with tempfile.TemporaryDirectory(prefix='agentbox_icon_') as temporary:
    subprocess.run([str(ELECTRON), str(ROOT / 'assets/render_icon.cjs'), str(ROOT / 'electron/renderer/logo.svg'), temporary],
                   check=True, timeout=120)
    large = Image.open(Path(temporary) / 'icon-512.png').convert('RGBA')
    shutil.copyfile(Path(temporary) / 'icon-256.png', ROOT / 'assets/agentbox.png')
    # Pillow resizes each entry from the 512 px master, so small sizes stay sharp.
    frames = [large.resize((n, n), Image.LANCZOS) for n in SIZES]
    frames[-1].save(ROOT / 'assets/agentbox.ico', format='ICO', sizes=[(n, n) for n in SIZES], append_images=frames[:-1])
print('AgentBox icon ready:', ROOT / 'assets/agentbox.ico')
