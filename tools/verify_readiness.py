"""从未启动控制器的 MCP 入口验收自动准备；只截图并释放会话。"""
import asyncio
import base64
import io
import json
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace

from PIL import Image
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT));sys.path.insert(0,str(ROOT/'runtime/app'))
from tools.runtime import configuration,status,start
from record_storage import atomic_json
from workbench.vm_connection import VmConnector


async def run():
    config=configuration();report={'started_at':time.time()}
    params=StdioServerParameters(command=str(ROOT/'.venv/Scripts/python.exe'),
        args=['-B','-X','utf8',str(ROOT/'server/server.py'),'--config',str(ROOT/'state/runtime.json')],cwd=str(ROOT))
    async with stdio_client(params) as (reader,writer):
        async with ClientSession(reader,writer) as client:
            await client.initialize()
            initial=await client.call_tool('ga_status',{})
            report['initial_status_error']=bool(initial.is_error)
            try:
                observed=await asyncio.wait_for(client.call_tool('ga_observe',{}),timeout=210)
                if observed.is_error:raise RuntimeError(str(observed.content))
                receipt=json.loads(next(v.text for v in observed.content if v.type=='text'))
                picture=next(v for v in observed.content if v.type=='image')
                with Image.open(io.BytesIO(base64.b64decode(picture.data))) as image:
                    report['image_size']=list(image.size)
                report['frame_id']=receipt['frame']['frame_id']
                report['controller_after_observe']=status(config)
            finally:
                closed=await client.call_tool('ga_control',{'action':'close'})
                if closed.is_error:raise RuntimeError('会话释放失败')
    first=status(config);pid=first['process']['pid']
    cli=start(config)
    connector=VmConnector(ROOT,SimpleNamespace(config={'vm_id':config['vm_id']},lock=threading.Lock()))
    web=connector.ensure_executor(config)
    assert cli['process']['pid']==web['process']['pid']==pid
    final=status(config)
    assert not final['session_id'] and not final['lease']['occupied'] and not final['guest']['hooks_active']
    assert final['guest']['input_events']==first['guest']['input_events']
    assert final['channel_phase']=='connected'
    report.update(shared_controller_pid=pid,cli_and_workbench_reused=True,final=final,passed=True)
    atomic_json(ROOT/'state/readiness-verification.json',report)
    print(json.dumps({k:report[k] for k in ('passed','initial_status_error','frame_id','image_size','shared_controller_pid','cli_and_workbench_reused')},ensure_ascii=False))


if __name__=='__main__':asyncio.run(run())
