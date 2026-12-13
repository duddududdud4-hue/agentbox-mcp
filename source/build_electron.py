"""Build Electron and always publish owner and clean distributions together."""
from pathlib import Path
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import zipfile

ROOT=Path(__file__).resolve().parent
PROJECT=Path(os.environ.get('AGENTBOX_PROJECT_DIR') or ROOT.parent)  # override only for dry runs


def copy_program(source,destination):
    '''copytree with retries: a scanner may briefly lock a freshly written file on Windows (seen on app.asar).'''
    for file in sorted(source.rglob('*')):
        target=destination/file.relative_to(source)
        if file.is_dir():
            target.mkdir(parents=True,exist_ok=True);continue
        target.parent.mkdir(parents=True,exist_ok=True)
        for attempt in range(8):
            try:
                shutil.copy2(file,target);break
            except OSError as error:
                if attempt==7: raise RuntimeError(f'Cannot copy {file.relative_to(source)}: {error}') from error
                time.sleep(1.5)


def publish(names=('AgentBox_App','AgentBox_Clean')):
    runtime=ROOT/'.build/app/win-unpacked'
    if not (runtime/'AgentBox.exe').is_file():
        raise RuntimeError('Сначала соберите готовую папку Electron.')
    forbidden={'data','.env','config.json','state.sqlite3','electron-profile'}
    if any(set(file.relative_to(runtime).parts)&forbidden for file in runtime.rglob('*')):
        raise RuntimeError('В исходной сборке найдены личные данные.')
    clean=PROJECT/'AgentBox_Clean'
    if clean.exists() and any(set(file.relative_to(clean).parts)&forbidden for file in clean.rglob('*')):
        raise RuntimeError('В AgentBox_Clean есть локальные данные. Сохраните их отдельно перед обновлением чистой версии.')
    version=json.loads((ROOT/'electron/package.json').read_text(encoding='utf-8'))['version']
    for name in names:
        destination=PROJECT/name
        # Updating program files must never remove the owner's data directory.
        copy_program(runtime,destination)
        if name=='AgentBox_Clean':
            # One-click preparation of another PC: tunnel and sign-in, Chromium, Blender add-on, shortcuts.
            (destination/'resources/setup').mkdir(parents=True,exist_ok=True)
            shutil.copy2(ROOT/'installer/SETUP.bat',destination/'SETUP.bat')
            shutil.copy2(ROOT/'installer/setup.ps1',destination/'resources/setup/setup.ps1')
        (destination/'README.txt').write_text(
            f'AgentBox {version} — Electron\n\nОткройте AgentBox.exe. Python и Node.js не нужны.\n'
            'Храните EXE вместе с остальными файлами этой папки.\n'
            + ('Ваша личная версия. Настройки и история находятся в data.\nНе передавайте эту папку другим.\n'
               if name=='AgentBox_App' else
               'Чистая версия для другого ПК. Распакуйте весь архив и запустите SETUP.bat:\n'
               'он поставит туннель (Tailscale или ngrok) и откроет вход в аккаунт, скачает Chromium,\n'
               'подготовит Blender с аддоном MCP, создаст ярлыки и откроет AgentBox.\n'
               'SETUP.bat можно запускать повторно: готовые пункты пропускаются.\n'
               'При первом запуске выберите рабочую папку. Настройки и токены создаются заново.\n'),encoding='utf-8')
    if 'AgentBox_Clean' not in names:
        print('Ready:',PROJECT/'AgentBox_App/AgentBox.exe')
        return
    temporary=PROJECT/'AgentBox_Clean.zip.tmp'
    with zipfile.ZipFile(temporary,'w',zipfile.ZIP_DEFLATED,compresslevel=3) as archive:
        for file in sorted(clean.rglob('*')):
            if file.is_file(): archive.write(file,file.relative_to(PROJECT))
    temporary.replace(PROJECT/'AgentBox_Clean.zip')
    print('Ready:',PROJECT/'AgentBox_App/AgentBox.exe')
    print('Share:',PROJECT/'AgentBox_Clean.zip')


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--backend-only',action='store_true');parser.add_argument('--skip-backend',action='store_true');parser.add_argument('--publish-only',action='store_true');parser.add_argument('--publish-clean-only',action='store_true');args=parser.parse_args()
    if args.publish_clean_only:
        # Safe while the personal app is running: only AgentBox_Clean and its zip are rewritten.
        publish(('AgentBox_Clean',));return
    if args.publish_only:
        publish();return
    if not args.skip_backend:
        environment=os.environ.copy();windows=Path(environment.get('WINDIR','C:/Windows'))
        environment['PATH']=os.pathsep.join((str(Path(sys.executable).parent),str(windows/'System32'),str(windows)))
        subprocess.run([sys.executable,'-m','PyInstaller','--noconfirm','--clean','--distpath',str(ROOT/'.build'),
            '--workpath',str(ROOT/'.build/work'),str(ROOT/'AgentBoxServer.spec')],cwd=ROOT,env=environment,check=True)
        backend=ROOT/'.build/backend'
        (backend/'bin').mkdir(exist_ok=True)
        for original,name in ((ROOT/'bin/ngrok.exe','ngrok.exe'),(ROOT/'bin/cloudflared.exe','cloudflared.exe')):
            if original.exists(): shutil.copy2(original,backend/'bin'/name)
        intelligence=backend/'bin/code-intelligence';intelligence.mkdir(exist_ok=True)
        for name in ('analyze.cjs','node.exe','NODE-LICENSE.txt','package.json','package-lock.json'):
            original=ROOT/'bin/code-intelligence'/name
            if original.exists():shutil.copy2(original,intelligence/name)
        shutil.copytree(ROOT/'bin/code-intelligence/node_modules/typescript',intelligence/'node_modules/typescript',dirs_exist_ok=True)
        shutil.copy2(ROOT/'assets/agentbox.ico',backend/'agentbox.ico')
        shutil.copy2(ROOT/'README.md',backend/'README.md')
    if not args.backend_only:
        npm=shutil.which('npm.cmd') or shutil.which('npm')
        subprocess.run([npm,'run','pack'],cwd=ROOT/'electron',check=True)
        publish()


if __name__=='__main__':main()
