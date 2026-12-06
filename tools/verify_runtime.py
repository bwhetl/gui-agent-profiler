"""真实虚拟机隔离验收：只观察与切换门禁，不向应用发送键鼠动作。"""
import argparse
import asyncio
import base64
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

import requests
from PIL import Image

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'runtime/app'))
sys.path.insert(0,str(ROOT/'server'))
sys.path.insert(0,str(ROOT/'tools'))
from driver import Driver
from record_storage import atomic_json
from runtime import configuration, status
from vm_lease import VmLease, VmBusy


def peer_status(url):
    with requests.Session() as http:
        http.trust_env=False
        result=http.get(url+'/api/status',timeout=5)
        result.raise_for_status()
        value=result.json()
        return {'host_pid':value['process']['pid'],'guest_pid':value['guest']['pid'],
                'task_id':value['guest']['task_id'],'actions':value['guest']['actions'],
                'paused':value['guest']['paused'],'source':'read-only API'}


async def mcp_roundtrip(report):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    parameters=StdioServerParameters(command=str(ROOT/'.venv/Scripts/python.exe'),
        args=['-B','-X','utf8',str(ROOT/'server/server.py'),'--config',str(ROOT/'state/runtime.json')])
    async with stdio_client(parameters) as (reader,writer):
        async with ClientSession(reader,writer) as client:
            await client.initialize()
            tools=await client.list_tools()
            names=[v.name for v in tools.tools]
            assert set(names)=={'ga_recall','ga_status','ga_capabilities','ga_observe','ga_inspect','ga_windows','ga_window','ga_act','ga_control','ga_exec'}
            result=await client.call_tool('ga_status',{})
            assert not result.is_error
            observed=await client.call_tool('ga_observe',{})
            assert not observed.is_error
            text=json.loads(next(v.text for v in observed.content if v.type=='text'))
            picture=next(v for v in observed.content if v.type=='image')
            with Image.open(io.BytesIO(base64.b64decode(picture.data))) as image:
                assert list(image.size)==text['frame']['image_size']
            old_frame=text['frame']['frame_id']
            assert not (await client.call_tool('ga_windows',{})).is_error
            assert not (await client.call_tool('ga_control',{'action':'pause'})).is_error
            assert not (await client.call_tool('ga_control',{'action':'resume'})).is_error
            stale=await client.call_tool('ga_act',{'frame_id':old_frame,'actions':[{'action':'wait'}]})
            assert stale.is_error
            assert not (await client.call_tool('ga_observe',{})).is_error
            assert not (await client.call_tool('ga_control',{'action':'close'})).is_error
            report['mcp']={'tools':names,'image_size':text['frame']['image_size'],'capture_size':text['frame'].get('size', text['frame']['image_size']),
                           'stale_frame_rejected':True,'passed':True}


def crash_client(config,report):
    with tempfile.TemporaryDirectory(dir=ROOT/'state') as folder:
        ready=Path(folder)/'ready.json'
        code=("import sys,os,json,time;from pathlib import Path;sys.path.insert(0,str(Path(sys.argv[1])/'server'));"
              "from driver import Driver;d=Driver(Path(sys.argv[1])/'state/runtime.json');d.open();"
              "Path(sys.argv[2]).write_text(json.dumps({'session':d.id,'pid':os.getpid()}));os._exit(0)")
        process=subprocess.Popen([sys.executable,'-B','-c',code,str(ROOT),str(ready)],
                                 creationflags=subprocess.CREATE_NO_WINDOW)
        process.wait(timeout=25)
        assert process.returncode==0 and ready.is_file()
        dead=json.loads(ready.read_text(encoding='utf-8'))
        initial=status(config)
        assert initial['lease']['held'] and initial['session_id']==dead['session']
        before=time.monotonic()
        while time.monotonic()-before<config['session_timeout_s']+8:
            current=status(config)
            if not current['lease']['held'] and not current['guest']['hooks_active']:
                assert current['guest']['input_gate']['owner']=='human'
                report['client_crash']={'passed':True,'cleanup_wait_s':time.monotonic()-before,
                                        'lease_held_until_cleanup':True,'guest_inputs':current['guest']['owned_inputs']}
                return
            time.sleep(.25)
        raise AssertionError('客户端退出后，输入门禁或共享锁未清理')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--peer-url')
    args=parser.parse_args()
    config=configuration()
    before=status(config)
    assert before['connected'] and before['guest']['hooks_active'] is False
    report={'started_at':time.time(),'runtime_before':before,'host_input_injection':False}
    peer_before=peer_status(args.peer_url) if args.peer_url else None
    outside=VmLease(config['lease_root'],config['vm_id'])
    outside.acquire('another-execution-party')
    driver=Driver(ROOT/'state/runtime.json')
    try:
        try:driver.open()
        except RuntimeError as error:
            assert '占用' in str(error)
        else:raise AssertionError('未阻断其他执行方的占用')
    finally:
        outside.release();driver.dispose()
    report['external_owner_blocks_plugin']=True
    one,two=Driver(ROOT/'state/runtime.json'),Driver(ROOT/'state/runtime.json')
    try:
        one.open()
        one.invoke('ga_control',{'action':'takeover'})
        assert status(config)['lease']['held']
        try:two.open()
        except RuntimeError:pass
        else:raise AssertionError('接管时不应允许其他客户端抢入')
        one.invoke('ga_control',{'action':'resume'})
    finally:
        one.dispose();two.dispose()
    report['takeover_keeps_lease']=True
    asyncio.run(mcp_roundtrip(report))
    crash_client(config,report)
    after=status(config)
    assert after['process']['console_window']==0 and after['process']['console_process_count']==0
    assert after['process']['visible_windows']==[] and after['guest']['process']['visible_windows']==[]
    assert after['guest']['actions']==before['guest']['actions']
    if args.peer_url:
        peer_after=peer_status(args.peer_url)
        assert peer_before==peer_after,(peer_before,peer_after)
        report['peer_unchanged']={'before':peer_before,'after':peer_after}
    report.update(passed=True,finished_at=time.time(),runtime_after=after)
    atomic_json(ROOT/'results/runtime_acceptance.json',report)
    print(json.dumps({key:value for key,value in report.items() if key not in ('runtime_before','runtime_after')},ensure_ascii=False))


if __name__=='__main__':main()
