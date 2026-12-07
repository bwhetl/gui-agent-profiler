"""准备顺序、跨入口合并和异常恢复；不修改真实虚拟机。"""
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from unittest.mock import Mock, patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'runtime/app'))
from vm_readiness import ensure_ready, ready_status
from runtime_config import RUNTIME_KIND
from vm_lease import VmLease, VmBusy
from plugin_controller import Controller


class Backend:
    def __init__(self,config,state='Saved'):
        self.config=config;self.state=state;self.calls=[];self.controller=False;self.late=0;self.timeout=False
    def status(self,config):
        if not self.controller:return None
        if self.late:
            self.late-=1;return {**self.value(),'connected':False,'guest':None}
        return self.value()
    def value(self):
        return {**{k:self.config[k] for k in ('vm_id','service_id')},'runtime_kind':RUNTIME_KIND,
                'hvsock_listening':True,'connected':True,'guest_error':None,
                'guest':{**{k:self.config[k] for k in ('vm_id','service_id')},'model':'Virtual Machine',
                         'runtime_kind':RUNTIME_KIND,'desktop':'Default','desktop_error':None,'stopped':False}}
    def inspect(self,config):self.calls.append('inspect');return {'state':self.state,'name':'测试虚拟机'}
    def start_vm(self,config):
        self.calls.append('start_vm');self.state='Running'
        if self.timeout:raise subprocess.TimeoutExpired('Start-VM',1)
    def start_controller(self,config):
        assert self.state=='Running'
        self.calls.append('controller');self.controller=True


class ReadyTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name)
        self.config={'vm_id':str(uuid.uuid4()),'service_id':str(uuid.uuid4()),'lease_root':str(self.root/'leases')}
        self.backend=Backend(self.config)
    def run_ready(self,**kw):
        return ensure_ready(self.config,backend=self.backend,root=self.root,timeout=5,**kw)
    def test_saved_is_running_before_controller(self):
        with patch('vm_readiness.time.sleep'):self.run_ready()
        self.assertEqual(self.backend.calls,['inspect','start_vm','inspect','controller'])
    def test_running_does_not_start_vm(self):
        self.backend.state='Running';self.run_ready()
        self.assertEqual(self.backend.calls,['inspect','controller'])
    def test_already_ready_skips_hyperv_and_startup(self):
        self.backend.controller=True;self.run_ready();self.assertEqual(self.backend.calls,[])
    def test_timeout_then_actual_running_does_not_repeat_start(self):
        self.backend.timeout=True
        with patch('vm_readiness.time.sleep'):self.run_ready()
        self.assertEqual(self.backend.calls.count('start_vm'),1)
        self.assertFalse(list((self.root/'state/readiness').glob('*.start.json')))
    def test_late_guest_is_waited_for(self):
        self.backend.late=2;progress=[]
        with patch('vm_readiness.time.sleep'):self.run_ready(notify=lambda **s:progress.append(s['phase']))
        self.assertIn('waiting_guest',progress);self.assertEqual(progress[-1],'ready')
    def test_wrong_identity_never_starts_anything(self):
        self.backend.controller=True;value=self.backend.value();value['vm_id']=str(uuid.uuid4())
        self.backend.status=Mock(return_value=value)
        with self.assertRaisesRegex(ValueError,'身份'):self.run_ready()
        self.assertEqual(self.backend.calls,[])
    def test_manual_pause_is_preserved(self):
        self.backend.state='Paused'
        with self.assertRaisesRegex(RuntimeError,'人工暂停'):self.run_ready()
        self.assertNotIn('start_vm',self.backend.calls)
    def test_occupied_vm_is_not_started(self):
        lease=VmLease(self.config['lease_root'],self.config['vm_id']);lease.acquire('other')
        try:
            with self.assertRaises(VmBusy):self.run_ready()
            self.assertNotIn('start_vm',self.backend.calls)
        finally:lease.release()
    def test_two_callers_share_one_start(self):
        entered=threading.Event();release=threading.Event();original=self.backend.start_vm;errors=[]
        def start(config):entered.set();release.wait(3);original(config)
        self.backend.start_vm=start
        def run():
            try:self.run_ready()
            except Exception as e:errors.append(e)
        first=threading.Thread(target=run);second=threading.Thread(target=run)
        first.start();self.assertTrue(entered.wait(2));second.start();time.sleep(.1);release.set()
        first.join(5);second.join(5)
        self.assertFalse(first.is_alive() or second.is_alive());self.assertEqual(errors,[])
        self.assertEqual(self.backend.calls.count('start_vm'),1)
        self.assertEqual(self.backend.calls.count('controller'),1)


class ListenerTests(unittest.TestCase):
    def controller(self,temp):
        c={'vm_id':str(uuid.uuid4()),'service_id':str(uuid.uuid4()),'controller_url':'http://127.0.0.1:18771',
           'controller_token':'x'*64,'records_root':str(Path(temp)/'runs'),'lease_root':str(Path(temp)/'locks')}
        with patch('plugin_controller.facts',return_value={}):return Controller(c,Path(temp)/'controller')
    def test_bind_temporary_failure_then_success(self):
        with tempfile.TemporaryDirectory() as temp:
            c=self.controller(temp);first=Mock();second=Mock();error=OSError('VM未运行');error.winerror=10049
            first.bind.side_effect=error
            def end():c.done.set();raise TimeoutError()
            second.accept.side_effect=end
            with patch('plugin_controller.hv_socket',side_effect=[first,second]):c.accept()
            first.close.assert_called_once();second.bind.assert_called_once()
            events=[json.loads(s) for s in (c.directory/'events.jsonl').read_text(encoding='utf-8').splitlines()]
            self.assertTrue(events[0]['retrying']);self.assertEqual(events[-1]['kind'],'listening')
    def test_permanent_bind_failure_is_reported_without_retry(self):
        with tempfile.TemporaryDirectory() as temp:
            c=self.controller(temp);listener=Mock();error=OSError('权限不足');error.winerror=10013;listener.bind.side_effect=error
            with patch('plugin_controller.hv_socket',return_value=listener) as create:c.accept()
            create.assert_called_once();self.assertEqual(c.channel_phase,'failed');self.assertFalse(c.listening)
    def test_disconnection_accepts_new_peer_without_replaying_rpc(self):
        with tempfile.TemporaryDirectory() as temp:
            c=self.controller(temp);listener=Mock();stream=Mock();p1=Mock();p2=Mock()
            p1.closed.wait.return_value=True;p2.closed.wait.side_effect=lambda *a:(c.done.set() or True)
            listener.accept.return_value=(stream,(c.config['vm_id'],))
            with patch('plugin_controller.hv_socket',return_value=listener),patch('plugin_controller.Peer',side_effect=[p1,p2]):c.accept()
            self.assertEqual(listener.accept.call_count,2)
            p1.request.assert_not_called();p2.request.assert_not_called();self.assertIsNone(c.peer)


if __name__=='__main__':unittest.main()
