"""Verify explicit Electron resources contain no owner state or credentials."""
import json
from pathlib import Path
import argparse

ROOT=Path(__file__).resolve().parents[1]
parser=argparse.ArgumentParser();parser.add_argument('--folder',type=Path);args=parser.parse_args()
folder=args.folder.resolve() if args.folder else ROOT/'.build/app/win-unpacked'
assert (folder/'AgentBox.exe').is_file()
assert (folder/'resources/backend/AgentBoxServer.exe').is_file()
assert not (folder/'resources/backend/_internal/PySide6').exists()
forbidden={'data','.env','config.json','state.sqlite3','__pycache__','.git'}
secrets=[]
for path in (ROOT.parent/'AgentBox_App/data/config.json', ROOT.parent/'data/config.json'):
    if path.is_file():
        config=json.loads(path.read_text(encoding='utf-8'))
        secrets.extend(config[key].encode() for key in ('bearer_token','ngrok_token','ngrok_domain') if config.get(key))
        secrets.extend(profile['token'].encode() for profile in config.get('agent_profiles',[]) if profile.get('token'))
checked=0
for path in folder.rglob('*'):
    assert not set(path.relative_to(folder).parts)&forbidden, 'Owner state in distribution'
    if path.is_file():
        with path.open('rb') as stream:
            tail=b''
            while True:
                chunk=stream.read(1024*1024)
                if not chunk:break
                combined=tail+chunk
                assert not any(secret in combined for secret in secrets), f'Owner credential in {path.relative_to(folder)}'
                tail=combined[-max([len(secret) for secret in secrets]+[1]):]
        checked+=1
print(f'Electron distribution: {checked} files checked; no owner configuration, state, credentials or Qt runtime.')
