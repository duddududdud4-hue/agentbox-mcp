"""UTF-8 streams and tunnel startup regressions retained from the old GUI suite."""
import asyncio
import io
import logging
import sys
from pathlib import Path
from types import SimpleNamespace
import httpx
import pytest
import tunnel


def test_ansi_logging_stream_is_reconfigured(monkeypatch):
    from app import configure_utf8_streams
    stdout_buffer=io.BytesIO(); stderr_buffer=io.BytesIO()
    stdout=io.TextIOWrapper(stdout_buffer,encoding='cp1252'); stderr=io.TextIOWrapper(stderr_buffer,encoding='cp1252')
    monkeypatch.setattr(sys,'stdout',stdout); monkeypatch.setattr(sys,'stderr',stderr)
    configure_utf8_streams()
    logger=logging.Logger('encoding-regression'); logger.addHandler(logging.StreamHandler(stdout))
    logger.warning('Открывается туннель. Ошибка соединения.'); stdout.flush()
    assert stdout.encoding=='utf-8' and stderr.encoding=='utf-8'
    assert 'Открывается' in stdout_buffer.getvalue().decode('utf-8')
    assert not stderr_buffer.getvalue()


def test_utf8_input_is_read_without_ansi_surrogates(monkeypatch):
    from app import configure_utf8_streams
    raw=io.BytesIO('{"name":"Второй сервис"}\n'.encode('utf-8'))
    incoming=io.TextIOWrapper(raw,encoding='cp1252',errors='surrogateescape')
    monkeypatch.setattr(sys,'stdin',incoming)
    configure_utf8_streams()
    import json
    assert json.loads(incoming.readline())['name']=='Второй сервис'


def _mock_ngrok_api(monkeypatch,record):
    connection=SimpleNamespace(status=tunnel.psutil.CONN_LISTEN,laddr=SimpleNamespace(ip='127.0.0.1',port=4040),pid=12345)
    monkeypatch.setattr(tunnel.psutil,'net_connections',lambda **_: [connection])
    monkeypatch.setattr(tunnel.psutil,'Process',lambda _:SimpleNamespace(name=lambda:'ngrok.exe'))
    client=httpx.AsyncClient
    def make_client(**kwargs):
        assert kwargs['trust_env'] is False
        return client(transport=httpx.MockTransport(lambda request:httpx.Response(200,json={'tunnels':[record]})),**kwargs)
    monkeypatch.setattr(tunnel.httpx,'AsyncClient',make_client)


def test_reuse_existing_tunnel_without_spawning_or_stopping_it(tmp_path,monkeypatch):
    monkeypatch.setenv('AGENTBOX_DATA_DIR',str(tmp_path))
    _mock_ngrok_api(monkeypatch,{'public_url':'https://agent.example','config':{'addr':'http://localhost:8765'}})
    monkeypatch.setattr(tunnel.subprocess,'Popen',lambda *a,**k:pytest.fail('Do not launch a duplicate ngrok'))
    instance=tunnel.NgrokTunnel(8765,domain='agent.example')
    assert asyncio.run(instance.start())=='https://agent.example' and instance.reused
    log=Path(instance.log_file); log.write_text('existing tunnel log'); instance.stop()
    assert log.exists()


@pytest.mark.parametrize('url,addr',[('https://other.example','http://localhost:8765'),
    ('https://agent.example','http://localhost:9999'),('http://agent.example','http://localhost:8765'),
    ('https://agent.example','http://remote.example:8765')])
def test_cannot_reuse_mismatched_tunnel(tmp_path,monkeypatch,url,addr):
    monkeypatch.setenv('AGENTBOX_DATA_DIR',str(tmp_path))
    _mock_ngrok_api(monkeypatch,{'public_url':url,'config':{'addr':addr}})
    assert asyncio.run(tunnel.NgrokTunnel(8765,domain='agent.example')._existing_tunnel()) is None


def test_ngrok_domain_is_not_assumed_online_after_timeout(tmp_path,monkeypatch):
    monkeypatch.setenv('AGENTBOX_DATA_DIR',str(tmp_path))
    monkeypatch.setattr(tunnel.psutil,'net_connections',lambda **_: [])
    monkeypatch.setattr(tunnel.NgrokTunnel,'get_binary_path',staticmethod(lambda:'ngrok.exe'))
    monkeypatch.setattr(tunnel.subprocess,'Popen',lambda *a,**k:SimpleNamespace(poll=lambda:None,terminate=lambda:None,kill=lambda:None))
    with pytest.raises(TimeoutError): asyncio.run(tunnel.NgrokTunnel(8765,domain='agent.example').start(timeout=0))


def test_ngrok_conflict_has_short_actionable_error():
    result=tunnel._tunnel_failure('ngrok','{"lvl":"eror","err":"already online ERR_NGROK_334"}\n'*30)
    assert 'ERR_NGROK_334' in str(result) and 'настройках' in str(result) and len(str(result))<300


def test_ngrok_session_limit_is_not_reported_as_bad_token():
    result=tunnel._tunnel_failure('ngrok','{"lvl":"eror","err":"ERR_NGROK_108"}')
    assert 'лимит' in str(result) and 'Проверьте токен' not in str(result)


def _mock_tailscale(monkeypatch,output,state='Running'):
    monkeypatch.setattr(tunnel.TailscaleFunnel,'get_binary_path',staticmethod(lambda:'tailscale.exe'))
    monkeypatch.setattr(tunnel.TailscaleFunnel,'_status',lambda self,binary:{'BackendState':state,'Self':{'DNSName':'pc.tail1.ts.net.'}})
    launched=[]
    def popen(command,stdout,**_):
        launched.append(command); stdout.write(output.encode())
        return SimpleNamespace(poll=lambda:None,terminate=lambda:None,kill=lambda:None)
    monkeypatch.setattr(tunnel.subprocess,'Popen',popen)
    return launched


def test_tailscale_funnel_returns_permanent_ts_net_url(tmp_path,monkeypatch):
    monkeypatch.setenv('AGENTBOX_DATA_DIR',str(tmp_path))
    launched=_mock_tailscale(monkeypatch,'Available on the internet:\n\nhttps://pc.tail1.ts.net/\n|-- / proxy http://127.0.0.1:8765\n')
    assert tunnel.create_tunnel(8765,'tailscale').__class__ is tunnel.TailscaleFunnel
    assert asyncio.run(tunnel.TailscaleFunnel(8765).start(timeout=2))=='https://pc.tail1.ts.net'
    assert launched==[['tailscale.exe','funnel','8765']]


def test_tailscale_funnel_consent_link_is_shown(tmp_path,monkeypatch):
    monkeypatch.setenv('AGENTBOX_DATA_DIR',str(tmp_path))
    _mock_tailscale(monkeypatch,'Funnel is not enabled on your tailnet.\nTo enable, visit:\n\n         https://login.tailscale.com/f/funnel?node=abc\n')
    with pytest.raises(RuntimeError,match=r'https://login\.tailscale\.com/f/funnel\?node=abc'):
        asyncio.run(tunnel.TailscaleFunnel(8765).start(timeout=2))


def test_tailscale_needs_login_before_spawning(tmp_path,monkeypatch):
    monkeypatch.setenv('AGENTBOX_DATA_DIR',str(tmp_path))
    launched=_mock_tailscale(monkeypatch,'',state='NeedsLogin')
    with pytest.raises(RuntimeError,match='Войдите в Tailscale'):
        asyncio.run(tunnel.TailscaleFunnel(8765).start(timeout=2))
    assert not launched


def test_tailscale_nostate_starts_tray_and_waits(tmp_path,monkeypatch):
    monkeypatch.setenv('AGENTBOX_DATA_DIR',str(tmp_path))
    launched=_mock_tailscale(monkeypatch,'Available on the internet:\n\nhttps://pc.tail1.ts.net/\n')
    states=iter(['NoState','NoState','Running'])
    monkeypatch.setattr(tunnel.TailscaleFunnel,'_status',lambda self,binary:{'BackendState':next(states),'Self':{'DNSName':'pc.tail1.ts.net.'}})
    trays=[]
    monkeypatch.setattr(tunnel.TailscaleFunnel,'_launch_tray',staticmethod(lambda binary:trays.append(binary) or True))
    assert asyncio.run(tunnel.TailscaleFunnel(8765).start(timeout=5))=='https://pc.tail1.ts.net'
    assert trays==['tailscale.exe'] and launched==[['tailscale.exe','funnel','8765']]


class _FakeTunnel:
    def __init__(self,results):
        self.results=list(results); self.starts=0; self.stops=0; self.process=None
    async def start(self,timeout=25):
        self.starts+=1; result=self.results.pop(0)
        if isinstance(result,Exception): raise result
        return result
    def stop(self): self.stops+=1


def _run_watchdog(watchdog,seconds):
    async def go():
        task=asyncio.create_task(watchdog.run())
        await asyncio.sleep(seconds); task.cancel()
        with pytest.raises(asyncio.CancelledError): await task
    asyncio.run(go())


def test_watchdog_restarts_tunnel_when_public_route_is_dead():
    fake=_FakeTunnel(['https://pc.tail1.ts.net']); reports=[]; answers=[True,False,False,True,True,True,True]
    watchdog=tunnel.TunnelWatchdog(fake,lambda url,error:reports.append((url,error)),'https://pc.tail1.ts.net',
        interval=.02,settle=.01,grace=.02,tick=.01,recheck=.01,probe=lambda url:answers.pop(0) if answers else True,fingerprint=lambda:())
    _run_watchdog(watchdog,.5)
    assert fake.stops==1 and fake.starts==1
    assert reports[0][0]=='https://pc.tail1.ts.net' and 'переподключается' in reports[0][1]
    assert reports[-1]==('https://pc.tail1.ts.net','')


def test_watchdog_does_not_restart_without_internet():
    fake=_FakeTunnel([])
    watchdog=tunnel.TunnelWatchdog(fake,lambda *a:None,'https://pc.tail1.ts.net',interval=.01,settle=.01,grace=.01,
        tick=.01,probe=lambda url:None,fingerprint=lambda:())
    _run_watchdog(watchdog,.2)
    assert fake.starts==0 and fake.stops==0


def test_watchdog_retries_a_tunnel_that_failed_at_startup(monkeypatch):
    fake=_FakeTunnel([RuntimeError('Tailscale не подключён'),'https://pc.tail1.ts.net']); reports=[]
    watchdog=tunnel.TunnelWatchdog(fake,lambda url,error:reports.append((url,error)),'',
        interval=1,settle=1,grace=1,tick=.01,probe=lambda url:True,fingerprint=lambda:())
    loop_time=[0.0]
    async def go():
        loop=asyncio.get_running_loop(); real=loop.time
        loop.time=lambda:real()+loop_time[0]
        task=asyncio.create_task(watchdog.run())
        for _ in range(40):
            loop_time[0]+=10; await asyncio.sleep(.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError): await task
    asyncio.run(go())
    assert fake.starts==2 and watchdog.public_url=='https://pc.tail1.ts.net'
    assert ('', 'Tailscale не подключён') in reports and reports[-1]==('https://pc.tail1.ts.net','')


def test_watchdog_checks_soon_after_network_change():
    fake=_FakeTunnel([]); probes=[]; networks=iter([('wifi',)]*3+[('phone',)]*1000)
    watchdog=tunnel.TunnelWatchdog(fake,lambda *a:None,'https://pc.tail1.ts.net',interval=60,settle=.01,grace=60,
        tick=.01,probe=lambda url:probes.append(url) or True,fingerprint=lambda:next(networks))
    _run_watchdog(watchdog,.2)
    assert probes


def test_restarted_tailscale_funnel_stops_stale_funnel_for_same_port(tmp_path,monkeypatch):
    monkeypatch.setenv('AGENTBOX_DATA_DIR',str(tmp_path))
    killed=[]
    def proc(pid,command,name='tailscale.exe'):
        return SimpleNamespace(info={'pid':pid,'name':name,'cmdline':command},kill=lambda:killed.append(pid))
    monkeypatch.setattr(tunnel.psutil,'process_iter',lambda attrs:[
        proc(1,[r'C:\Program Files\Tailscale\tailscale.EXE','funnel','8765']),
        proc(2,[r'C:\Program Files\Tailscale\tailscale.EXE','funnel','9000']),
        proc(3,['python.exe','funnel','8765'],'python.exe')])
    tunnel.TailscaleFunnel(8765)._stop_stale_funnels()
    assert killed==[1]


def _fake_cloudflared(monkeypatch,killed):
    process=SimpleNamespace(pid=42,create_time=lambda:100.0,name=lambda:'cloudflared.exe',
        cmdline=lambda:['cloudflared.exe','tunnel','--url','http://127.0.0.1:8765'],is_running=lambda:True,
        status=lambda:'running',kill=lambda:killed.append(42),terminate=lambda:None,wait=lambda timeout=None:0)
    monkeypatch.setattr(tunnel.psutil,'Process',lambda pid:process)
    return process


def test_cloudflare_tunnel_outlives_a_server_restart(tmp_path,monkeypatch):
    monkeypatch.setenv('AGENTBOX_DATA_DIR',str(tmp_path))
    killed=[]; launched=[]; _fake_cloudflared(monkeypatch,killed)
    monkeypatch.setattr(tunnel.subprocess,'Popen',lambda command,**_:launched.append(command))
    monkeypatch.setattr(tunnel,'binary_path',lambda name:'cloudflared.exe')
    monkeypatch.setattr(tunnel,'probe_public_url',lambda url:True)
    first=tunnel.CloudflareTunnel(8765)
    first.process=SimpleNamespace(pid=42,poll=lambda:None); first.public_url='https://a-b.trycloudflare.com'
    first.release()
    state=tunnel.json.loads(first.state_file.read_text())
    assert state['release_at']>tunnel.time.time() and launched[0][0]=='powershell' and not killed
    second=tunnel.CloudflareTunnel(8765)
    assert asyncio.run(second.start())=='https://a-b.trycloudflare.com' and second.reused
    assert len(launched)==1 and tunnel.json.loads(second.state_file.read_text())['release_at'] is None
    second.stop()
    assert killed==[42] and not second.state_file.exists()


def test_expired_cloudflare_tunnel_is_not_reused(tmp_path,monkeypatch):
    monkeypatch.setenv('AGENTBOX_DATA_DIR',str(tmp_path))
    killed=[]; _fake_cloudflared(monkeypatch,killed)
    kept=tunnel.CloudflareTunnel(8765)
    kept.state_file.write_text(tunnel.json.dumps({'pid':42,'create_time':100.0,'url':'https://a-b.trycloudflare.com',
        'port':8765,'release_at':tunnel.time.time()-1}))
    assert kept._kept_process() is None and killed==[42] and not kept.state_file.exists()


def test_new_cloudflare_url_is_read_when_old_log_is_locked(tmp_path,monkeypatch):
    # 2026-11-09: the old log stayed locked, cloudflared appended to it, and the dead first URL was handed out.
    monkeypatch.setenv('AGENTBOX_DATA_DIR',str(tmp_path))
    monkeypatch.setattr(tunnel,'binary_path',lambda name:'cloudflared.exe')
    fresh=tunnel.CloudflareTunnel(8765)
    Path(fresh.log_file).parent.mkdir(parents=True,exist_ok=True)
    Path(fresh.log_file).write_text('{"message":"|  https://old-dead-url.trycloudflare.com  |"}\n',encoding='utf-8')
    monkeypatch.setattr(tunnel.os,'remove',lambda path:(_ for _ in ()).throw(PermissionError('locked')))
    def launch(command,**_):
        # ~/.cloudflared/config.yml of another named tunnel must not supply its ingress (catch-all 404).
        assert command[1:3]==['--config',str(fresh.config_file)] and command[3]=='tunnel'
        with open(fresh.log_file,'a',encoding='utf-8') as log:
            log.write('{"message":"|  https://new-live-url.trycloudflare.com  |"}\n')
        return SimpleNamespace(pid=7,poll=lambda:None)
    monkeypatch.setattr(tunnel.subprocess,'Popen',launch)
    monkeypatch.setattr(tunnel.psutil,'Process',lambda pid:(_ for _ in ()).throw(tunnel.psutil.NoSuchProcess(pid)))
    assert asyncio.run(fresh.start(timeout=3))=='https://new-live-url.trycloudflare.com'


def test_watchdog_waits_longer_before_replacing_a_cloudflare_url():
    fake=_FakeTunnel(['https://new.trycloudflare.com']); fake.restart_after_failures=8
    answers=[False]*5+[True]*100
    watchdog=tunnel.TunnelWatchdog(fake,lambda *a:None,'https://a-b.trycloudflare.com',interval=.01,settle=.01,grace=.01,
        tick=.01,recheck=.01,probe=lambda url:answers.pop(0),fingerprint=lambda:())
    _run_watchdog(watchdog,.3)
    assert fake.stops==0 and fake.starts==0


def test_public_probe_tells_offline_from_dead_route(monkeypatch):
    monkeypatch.setattr(tunnel.httpx,'get',lambda *a,**k:(_ for _ in ()).throw(httpx.ConnectError('offline')))
    assert tunnel.probe_public_url('https://pc.tail1.ts.net') is None
    monkeypatch.setattr(tunnel.httpx,'get',lambda *a,**k:SimpleNamespace(json=lambda:{'Answer':[{'type':1,'data':'203.0.113.5'}]}))
    monkeypatch.setattr(tunnel,'_answers_health',lambda host,address,timeout:False)
    assert tunnel.probe_public_url('https://pc.tail1.ts.net') is False
    monkeypatch.setattr(tunnel,'_answers_health',lambda host,address,timeout:address=='203.0.113.5')
    assert tunnel.probe_public_url('https://pc.tail1.ts.net') is True
