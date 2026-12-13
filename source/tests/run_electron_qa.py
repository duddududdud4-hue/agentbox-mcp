"""Run the real Electron renderer, IPC, and server with isolated state."""
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
if hasattr(sys.stdout, 'reconfigure'): sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, str(ROOT))
from app_config import AppConfig, save_config
from state_store import StateStore


def run(executable=None, fresh=False, report_path=None, motion_preview=False):
    with tempfile.TemporaryDirectory(prefix='AgentBox_Electron_QA_') as temporary:
        folder=Path(temporary); data=folder/'data'; data.mkdir()
        workspace=folder/'workspaces/main'; workspace.mkdir(parents=True)
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0)); port=sock.getsockname()[1]
        save_config(AppConfig(workspace=str(workspace),setup_complete=not fresh,port=port,access_mode='full',bearer_token='electron-qa-token'),data/'config.json')
        store=StateStore(data)
        store.put('task',{'title':'Собрать сцену в Blender','brief':'Настроить свет и камеру','status':'complete'})
        store.put('task',{'title':'Проверить интерфейс проекта','brief':'Проверить компоновку и контраст','status':'active'})
        artifacts=data/'artifacts';artifacts.mkdir()
        fixtures=[('render','Свет и форма',800,500,'#151e37','#8bafff'),
                  ('reference','Палитра проекта',500,700,'#322b49','#cfb2f4'),
                  ('visualization','Орбитальная схема',900,500,'#16343a','#93d9cf'),
                  ('render','Композиция сцены',800,600,'#2d2944','#b4c3fc'),
                  ('browser','Макет страницы',1000,560,'#e3e9f7','#7e9bc5'),
                  ('reference','Исследование цвета',550,680,'#273044','#e7bf95')]
        for number,(purpose,title,width,height,background,accent) in enumerate(fixtures):
            image=artifacts/f'preview-{number}.png';canvas=Image.new('RGB',(width,height),background);draw=ImageDraw.Draw(canvas)
            cx,cy=width//2,height//2;radius=min(width,height)//3
            for offset in range(3):
                inset=radius+offset*26;draw.ellipse((cx-inset,cy-inset,cx+inset,cy+inset),outline=accent,width=2)
            draw.rounded_rectangle((cx-radius//2,cy-radius//2,cx+radius//2,cy+radius//2),radius=radius//5,fill=accent)
            draw.ellipse((cx-radius//3,cy-radius//3,cx+radius//3,cy+radius//3),fill=background)
            canvas.save(image)
            store.put('artifact',{'title':title,'purpose':purpose,'path':str(image),'mime_type':'image/png','width':width,'height':height})
        env=os.environ.copy();env['AGENTBOX_DATA_DIR']=str(data)
        env['AGENTBOX_PYTHON']=sys.executable
        command=[str(executable)] if executable else [str(ROOT/'electron/node_modules/electron/dist/electron.exe'),str(ROOT/'electron')]
        command+=['--smoke-test','--snapshot-dir',str(ROOT/'artifacts/electron-review')]
        if motion_preview: command.append('--motion-preview')
        result=subprocess.run(command,env=env,cwd=ROOT/'electron',capture_output=True,timeout=180,
                              creationflags=subprocess.CREATE_NO_WINDOW)
        report=data/'electron-smoke.json'
        if not report.exists(): raise RuntimeError(result.stderr.decode('utf-8',errors='replace')[-5000:])
        content=json.loads(report.read_text(encoding='utf-8'))
        if report_path: report_path.write_text(json.dumps(content,ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps(content,ensure_ascii=False,indent=2))
        assert result.returncode==0 and content['ok'], content
        assert json.loads((data/'runtime.json').read_text(encoding='utf-8'))['status']=='stopped'


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--exe',type=Path);parser.add_argument('--fresh',action='store_true');parser.add_argument('--report',type=Path);parser.add_argument('--motion-preview',action='store_true');args=parser.parse_args()
    run(args.exe.resolve() if args.exe else None,args.fresh,args.report,args.motion_preview)
