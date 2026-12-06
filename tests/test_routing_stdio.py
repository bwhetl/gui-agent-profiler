import asyncio
import json
from pathlib import Path
import sys
import tempfile
import unittest
import uuid
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from routing.store import RoutingStore

ROOT=Path(__file__).resolve().parents[1]


class StdioRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_pending_observe_progress_and_cancel(self):
        with tempfile.TemporaryDirectory() as folder:
            database=Path(folder)/'routing.sqlite'
            store=RoutingStore(database)
            config=Path(folder)/'vm.json'
            config.write_text(json.dumps({'vm_id':str(uuid.uuid4())}),encoding='utf-8')
            store.register('windows','Windows 虚拟机','vm',config)
            store.register('local','本机','host',config)
            holder=store.create('holder','desktop','占用测试','windows')
            store.enqueue(holder,'holder')
            self.assertTrue(store.reserve(holder,'holder'))
            params=StdioServerParameters(command=sys.executable,args=['-B',str(ROOT/'routing/server.py'),'--database',str(database)],cwd=str(ROOT))
            async with stdio_client(params) as (reader,writer):
                async with ClientSession(reader,writer) as client:
                    await client.initialize()
                    tools=await client.list_tools()
                    self.assertEqual(len(tools.tools),11)
                    listed=await client.call_tool('ga_session',{'action':'machines'})
                    devices={row['id']:row['kind'] for row in json.loads(listed.content[0].text)['machines']}
                    self.assertEqual(devices,{'windows':'vm','local':'host'})
                    open_args={'action':'open','client':'dsh','label':'等待测试'}
                    for extra in ({},{'machine':'missing'}):
                        self.assertTrue((await client.call_tool('ga_session',{**open_args,**extra})).is_error)
                    opened=await client.call_tool('ga_session',{**open_args,'machine':'windows'})
                    self.assertFalse(opened.is_error)
                    binding=json.loads(opened.content[0].text)
                    self.assertEqual(binding['machine'],'windows')
                    self.assertEqual(binding['state'],'idle')
                    sid=binding['route_session']
                    for action, field in [
                        ({"action": "click", "point_px": [10, 20], "expect_window": {"title": "属性"}}, "expect_window"),
                        ({"action": "click", "watch_region": [0, 0, 10, 20]}, "point_px")
                    ]:
                        bad = await client.call_tool("ga_act", {"route_session": sid, "frame_id": "a"*32,
                                                               "actions": [action]})
                        self.assertTrue(bad.is_error)
                        text = bad.content[0].text
                        self.assertIn(f"actions[0].{field}", text)
                        self.assertLess(len(text.encode()), 600)
                    seen=asyncio.Event()
                    async def progress(value,total,message):
                        seen.set()
                    pending=asyncio.create_task(client.call_tool('ga_observe',{'route_session':sid},read_timeout_seconds=10,progress_callback=progress))
                    await asyncio.sleep(.5)
                    if pending.done():
                        self.fail(str(pending.result()))
                    await asyncio.wait_for(seen.wait(),5)
                    self.assertFalse(pending.done())
                    closed=await client.call_tool('ga_session',{'action':'close','route_session':sid})
                    self.assertFalse(closed.is_error)
                    result=await asyncio.wait_for(pending,3)
                    self.assertTrue(result.is_error)
                    self.assertIn('cancelled',result.content[0].text)


if __name__=='__main__':
    unittest.main()
