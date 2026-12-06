import asyncio
import json
from pathlib import Path
import tempfile
import time
import unittest
import uuid
import subprocess
import sys
from routing.store import RoutingStore
from routing.server import Router, reply


async def progress(*args):
    pass


class FakeBackend:
    owners = {}
    def __init__(self,machine):
        self.machine=machine
        self.closed=False
    async def call(self,name,args):
        if name=='ga_observe':
            key=self.machine['resource']
            assert key not in self.owners or self.owners[key] is self, 'overlapping input owners'
            self.owners[key]=self
        return reply({'machine':self.machine['id'],'tool':name})
    async def close(self):
        key=self.machine['resource']
        if self.owners.get(key) is self:
            del self.owners[key]
        self.closed=True


class RoutingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.store=RoutingStore(self.root/'queue.sqlite')
        for name,kind in [('a','vm'),('b','vm'),('local','host')]:
            config=self.root/(name+'.json')
            config.write_text(json.dumps({'vm_id':str(uuid.uuid4())}),encoding='utf8')
            self.store.register(name,name,kind,config)
        FakeBackend.owners={}
        self.routers=[]

    async def asyncTearDown(self):
        for router in self.routers:
            for sid in router.locks:
                await router.close(sid)

    async def session(self,machine):
        router=Router(self.store,FakeBackend);self.routers.append(router)
        result=await router.invoke('ga_session',{'action':'open','client':'desktop','label':'test','machine':machine},progress)
        return router,json.loads(result.content[0].text)['route_session']

    async def test_fifo_wait_returns_after_release(self):
        first,a=await self.session('a');second,b=await self.session('a');third,c=await self.session('a')
        await first.invoke('ga_observe',{'route_session':a},progress)
        waiting=asyncio.create_task(second.invoke('ga_observe',{'route_session':b},progress))
        await asyncio.sleep(.05)
        later=asyncio.create_task(third.invoke('ga_observe',{'route_session':c},progress))
        await asyncio.sleep(.05)
        self.assertFalse(waiting.done());self.assertFalse(later.done())
        await first.close(a)
        self.assertFalse((await asyncio.wait_for(waiting,2)).is_error)
        self.assertFalse(later.done())
        await second.close(b)
        self.assertFalse((await asyncio.wait_for(later,2)).is_error)

    async def test_three_machines_run_at_once(self):
        sessions=[await self.session(machine) for machine in ('a','b','local')]
        await asyncio.gather(*(r.invoke('ga_observe',{'route_session':s},progress) for r,s in sessions))
        self.assertEqual(len(FakeBackend.owners),3)

    async def test_cancel_does_not_touch_holder(self):
        first,a=await self.session('a');second,b=await self.session('a')
        await first.invoke('ga_observe',{'route_session':a},progress)
        waiting=asyncio.create_task(second.invoke('ga_observe',{'route_session':b},progress))
        await asyncio.sleep(.05);self.store.cancel(b)
        self.assertTrue((await asyncio.wait_for(waiting,2)).is_error)
        self.assertEqual(self.store.owned(a,first.gateway)['state'],'active')

    async def test_disconnect_cancels_wait(self):
        first,a=await self.session('a');second,b=await self.session('a')
        await first.invoke('ga_observe',{'route_session':a},progress)
        waiting=asyncio.create_task(second.invoke('ga_observe',{'route_session':b},progress))
        await asyncio.sleep(.05);waiting.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await waiting
        self.assertEqual(self.store.owned(b,second.gateway)['state'],'closed')

    async def test_status_and_observe_use_selected_machine(self):
        router,sid=await self.session('a')
        status=await router.invoke('ga_status',{'route_session':sid},progress)
        self.assertEqual(json.loads(status.content[0].text)['machine'],'a')
        backend=router.backends[sid]
        result=await router.invoke('ga_observe',{'route_session':sid},progress)
        self.assertIs(router.backends[sid],backend)
        self.assertEqual(json.loads(result.content[0].text)['machine'],'a')
        with self.assertRaises(ValueError):
            self.store.cancel(sid)

    async def test_expired_waiter_and_foreign_session(self):
        first,a=await self.session('a');second,b=await self.session('a')
        self.store.enqueue(a,first.gateway);self.store.enqueue(b,second.gateway)
        with self.store.connection() as db:
            db.execute('UPDATE sessions SET heartbeat=? WHERE id=?',(time.time()-60,a))
        self.assertTrue(self.store.reserve(b,second.gateway))
        with self.assertRaises(ValueError):
            await second.invoke('ga_status',{'route_session':a},progress)

    async def test_cancel_cannot_be_overwritten_by_acquire(self):
        router,sid=await self.session('a')
        self.store.enqueue(sid,router.gateway);self.store.reserve(sid,router.gateway)
        self.store.cancel(sid)
        self.assertFalse(self.store.activate(sid,router.gateway))

    async def test_same_vm_alias_rejected(self):
        machine=self.store.machine('a')
        import sqlite3
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.register('alias','alias','vm',machine['config'])

    async def test_two_processes_respect_first_ticket(self):
        first,a=await self.session('a');second,b=await self.session('a')
        self.store.enqueue(a,first.gateway);self.store.enqueue(b,second.gateway)
        script='from routing.store import RoutingStore;import sys;print(RoutingStore(sys.argv[1]).reserve(sys.argv[2],sys.argv[3]))'
        processes=[subprocess.Popen([sys.executable,'-c',script,str(self.store.path),sid,router.gateway],
                   cwd=Path(__file__).resolve().parents[1],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
                   for router,sid in [(second,b),(first,a)]]
        results=[process.communicate(timeout=10) for process in processes]
        self.assertEqual([p.returncode for p in processes],[0,0],results)
        self.assertEqual([result[0].strip() for result in results],['False','True'])

    async def test_external_busy_waits_but_consent_refusal_does_not_retry(self):
        from mcp.types import CallToolResult,TextContent
        class BusyOnce(FakeBackend):
            attempts=0
            async def call(self,name,args):
                self.attempts+=1
                if self.attempts==1:
                    return CallToolResult(content=[TextContent(type='text',text='独立控制器已有会话占用虚拟机')],isError=True)
                return await super().call(name,args)
        router,sid=await self.session('a');router.backend_factory=BusyOnce
        result=await asyncio.wait_for(router.invoke('ga_observe',{'route_session':sid},progress),2)
        self.assertFalse(result.is_error)
        self.assertEqual(router.backends[sid].attempts,2)
        class Refused(FakeBackend):
            attempts=0
            async def call(self,name,args):
                self.attempts+=1
                return reply('用户取消接管',True)
        second,b=await self.session('local');second.backend_factory=Refused
        result=await second.invoke('ga_observe',{'route_session':b},progress)
        self.assertTrue(result.is_error)
        self.assertEqual(self.store.owned(b,second.gateway)['state'],'closed')

    async def test_config_cannot_change_machine_behind_binding(self):
        row=self.store.machine('a')
        Path(row['config']).write_text(json.dumps({'vm_id':str(uuid.uuid4())}),encoding='utf8')
        with self.assertRaises(ValueError):
            self.store.machine('a')


if __name__=='__main__':
    unittest.main()


class DshSchemaTests(unittest.TestCase):
    def test_dsh_omits_and_rejects_fixed_wait_desktop_unchanged(self):
        from routing.server import tools_for_client
        from jsonschema import validate, ValidationError
        dsh = next(t for t in tools_for_client('dsh') if t['name']=='ga_act')['inputSchema']
        desktop = next(t for t in tools_for_client('desktop') if t['name']=='ga_act')['inputSchema']
        args = {'route_session':'a'*32,'frame_id':'b'*32,'actions':[{'action':'wait','duration_s':1}]}
        validate(args,dsh)
        with self.assertRaises(ValidationError): validate({**args,'settle_s':3},dsh)
        validate({**args,'settle_s':3},desktop)
        self.assertNotIn('settle_s',dsh['properties'])
        self.assertIn('settle_s',desktop['properties'])
