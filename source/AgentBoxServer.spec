# Headless Python sidecar: the desktop UI is rendered exclusively by Electron.
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

data = collect_data_files('playwright') + collect_data_files('jedi') + collect_data_files('parso')
data += [('assets/agentbox.ico', '.')]
data += [('agentbox_blender_bridge.py', '.')]
a = Analysis(['electron_backend.py'], pathex=[], binaries=[], datas=data,
    hiddenimports=collect_submodules('mcp') + collect_submodules('jedi') + collect_submodules('pyflakes') +
      ['uvicorn.logging','uvicorn.loops.auto','uvicorn.protocols.http.auto',
       'uvicorn.protocols.websockets.auto','uvicorn.lifespan.on'],
    hookspath=[], hooksconfig={}, runtime_hooks=[],
    excludes=['desktop_app','ui_components','PySide6','shiboken6','tkinter','matplotlib','numpy','pandas','pytest'],
    noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz,a.scripts,[],exclude_binaries=True,name='AgentBoxServer',debug=False,
    bootloader_ignore_signals=False,strip=False,upx=False,console=True,
    icon='assets/agentbox.ico')
coll = COLLECT(exe,a.binaries,a.datas,strip=False,upx=False,name='backend')
