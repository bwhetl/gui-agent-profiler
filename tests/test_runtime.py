"""独立运行时边界与并发验收；此文件不向桌面发送输入。"""
import copy
from http.server import ThreadingHTTPServer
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

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'runtime/app'))
from desktop_backend import DesktopControl, DesktopError, DesktopBackend, DesktopPaused
from system_desktop import SystemDesktopBackend
from plugin_controller import Controller, handler
from plugin_guest import Guest
from runtime_config import RUNTIME_KIND, validate_config
from vm_lease import VmLease, VmBusy

VM = 'df94ddb9-6868-447f-8520-0fdf8dcaff02'
CLEAN = {'system_session_id': None, 'paused': True, 'hooks_active': False,
         'owned_inputs': {'keys': [], 'buttons': []}, 'model': 'Virtual Machine',
         'vm_id': VM, 'runtime_kind': RUNTIME_KIND}


class RuntimeCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.config = {'vm_id': VM, 'service_id': str(uuid.uuid4()), 'controller_url': 'http://127.0.0.1:18771',
                       'controller_token': 'x'*64, 'records_root': str(self.folder/'runs'),
                       'lease_root': str(self.folder/'locks'), 'session_timeout_s': 6}

    def controller(self):
        with patch('plugin_controller.facts', return_value={'pid': 123}):
            value = Controller(self.config, self.folder/uuid.uuid4().hex)
        self.addCleanup(value.lease.release)
        value.guest_rpc = Mock(side_effect=lambda method, *a, **k: copy.deepcopy(CLEAN) if method in ('status','system_close') else {})
        return value


class LeaseTests(RuntimeCase):
    def test_two_implementations_cannot_hold_same_vm(self):
        one = VmLease(self.config['lease_root'], VM)
        two = VmLease(self.config['lease_root'], VM)
        one.acquire('one')
        self.addCleanup(one.release)
        with self.assertRaises(VmBusy):
            two.acquire('two')
        self.assertTrue(two.snapshot()['occupied'])
        self.assertFalse(two.snapshot()['held'])
        one.release()
        two.acquire('two')
        two.release()
        self.assertFalse(two.snapshot()['occupied'])
        self.assertFalse(two.metadata_path.exists())

    def test_different_vm_can_run_in_parallel(self):
        one = VmLease(self.config['lease_root'], VM)
        two = VmLease(self.config['lease_root'], str(uuid.uuid4()))
        one.acquire('one'); two.acquire('two')
        one.release(); two.release()

    def test_process_exit_releases_os_lock(self):
        ready = self.folder/'ready'
        code = ("import msvcrt,time,pathlib,sys; p=pathlib.Path(sys.argv[1]);p.parent.mkdir(exist_ok=True);"
                "s=p.open('a+b');s.write(b'0');s.flush();s.seek(0);msvcrt.locking(s.fileno(),msvcrt.LK_NBLCK,1);"
                "pathlib.Path(sys.argv[2]).write_text('ready');time.sleep(30)")
        lease = VmLease(self.config['lease_root'], VM)
        # Windows venv 的 python.exe 会再启动真正的解释器，测试必须结束实际持锁者。
        child = subprocess.Popen([sys._base_executable,'-c',code,str(lease.path),str(ready)], creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            deadline = time.monotonic()+20
            while not ready.exists() and time.monotonic()<deadline:
                time.sleep(.02)
            self.assertTrue(ready.exists())
            with self.assertRaises(VmBusy): lease.acquire('new')
        finally:
            child.terminate(); child.wait(5)
        lease.acquire('new'); lease.release()


class ControllerTests(RuntimeCase):
    def test_busy_never_calls_guest(self):
        outside = VmLease(self.config['lease_root'], VM); outside.acquire('desktop')
        self.addCleanup(outside.release)
        controller = self.controller()
        with self.assertRaises(VmBusy): controller.open(uuid.uuid4().hex)
        controller.guest_rpc.assert_not_called()

    def test_session_owner_enforced_for_control_and_actions(self):
        controller = self.controller(); owner = uuid.uuid4().hex
        controller.open(owner)
        controller.guest_rpc.reset_mock()
        with self.assertRaises(VmBusy): controller.control(uuid.uuid4().hex, 'takeover')
        with self.assertRaises(VmBusy): controller.rpc('system_act', {'session_id': uuid.uuid4().hex})
        controller.guest_rpc.assert_not_called()
        controller.close(owner)

    def test_pause_does_not_release_shared_lease(self):
        controller = self.controller(); owner = uuid.uuid4().hex; controller.open(owner)
        controller.control(owner,'pause')
        outside = VmLease(self.config['lease_root'], VM)
        with self.assertRaises(VmBusy): outside.acquire('other')
        controller.close(owner)
        outside.acquire('other');outside.release()

    def test_close_preempts_serial_operation_lock(self):
        controller=self.controller();owner=uuid.uuid4().hex;controller.open(owner)
        ready=threading.Event();release=threading.Event();closed=threading.Event()
        def operation():
            with controller.rpc_lock:
                ready.set();release.wait(5)
        def close():
            controller.rpc('system_close',{'session_id':owner});closed.set()
        busy=threading.Thread(target=operation);busy.start();self.assertTrue(ready.wait(2))
        closer=threading.Thread(target=close);closer.start()
        try:self.assertTrue(closed.wait(2),'结束请求被运行中的动作阻塞')
        finally:release.set();busy.join(3);closer.join(3)

    def test_unknown_cleanup_keeps_lock(self):
        controller = self.controller(); owner = uuid.uuid4().hex; controller.open(owner)
        controller.guest_rpc.side_effect = TimeoutError('结果未知')
        with self.assertRaises(TimeoutError): controller.close(owner)
        outside = VmLease(self.config['lease_root'], VM)
        with self.assertRaises(VmBusy): outside.acquire('other')
        controller.guest_rpc.side_effect = None
        controller.guest_rpc.return_value = copy.deepcopy(CLEAN)
        controller.close(owner)

    def test_partial_cleanup_not_reported_as_clean(self):
        for change in ({'hooks_active':True},{'paused':False},{'system_session_id':'x'},
                       {'owned_inputs':{'keys':[17],'buttons':[]}}):
            self.assertFalse(Controller.clean({**CLEAN,**change}))

    def test_late_close_reply_does_not_release_new_owner(self):
        controller=self.controller();old=uuid.uuid4().hex;new=uuid.uuid4().hex
        controller.open(old)
        def late(*args,**kwargs):
            controller.session=new
            return copy.deepcopy(CLEAN)
        controller.guest_rpc.side_effect=late
        with self.assertRaises(VmBusy):controller.close(old)
        self.assertEqual(controller.session,new)
        self.assertIsNotNone(controller.lease.stream)

    def test_open_timeout_cleanup_confirmed_without_replaying_open(self):
        controller = self.controller(); owner = uuid.uuid4().hex
        def rpc(method, *args, **kwargs):
            if method == 'system_open': raise TimeoutError('result unknown')
            return copy.deepcopy(CLEAN)
        controller.guest_rpc.side_effect = rpc
        with self.assertRaises(TimeoutError): controller.open(owner)
        self.assertIsNone(controller.session)
        self.assertEqual(sum(v.args[0]=='system_open' for v in controller.guest_rpc.call_args_list),1)

    def test_watchdog_release_only_after_guest_clean(self):
        controller = self.controller(); owner = uuid.uuid4().hex;controller.open(owner)
        controller.deadline = 0
        controller.connected = Mock(return_value=True)
        thread = threading.Thread(target=controller.watchdog)
        thread.start()
        try:
            deadline=time.monotonic()+3
            while controller.session and time.monotonic()<deadline:time.sleep(.02)
            self.assertIsNone(controller.session)
            self.assertIsNone(controller.lease.stream)
        finally:
            controller.done.set();thread.join(3)

    def test_no_arbitrary_legacy_rpc(self):
        controller = self.controller()
        for method in ('run_powershell','bind','execute','record_start','profile_asset_begin'):
            with self.assertRaises(ValueError):controller.rpc(method,{})
        controller.guest_rpc.assert_not_called()


class HttpTests(RuntimeCase):
    def test_token_and_browser_origin_boundary(self):
        controller=self.controller();controller.status=Mock(return_value={'ok':True})
        server=ThreadingHTTPServer(('127.0.0.1',0),handler(controller))
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        http=requests.Session();http.trust_env=False
        try:
            url='http://127.0.0.1:'+str(server.server_address[1])+'/api/status'
            self.assertEqual(http.get(url,timeout=3).status_code,403)
            headers={'Authorization':'Bearer '+self.config['controller_token']}
            self.assertEqual(http.get(url,headers=headers,timeout=3).status_code,200)
            headers['Origin']='http://example.com'
            self.assertEqual(http.get(url,headers=headers,timeout=3).status_code,403)
        finally:
            http.close();server.shutdown();server.server_close();thread.join(3)


class GuestTests(RuntimeCase):
    def guest(self):
        config={**self.config,'guest_results':str(self.folder/'guest')}
        with patch('plugin_guest.environment',return_value={'model':'Virtual Machine'}),patch('plugin_guest.initialize_dpi'):
            guest=Guest(config)
        self.addCleanup(guest.close)
        return guest

    def test_idle_guest_has_no_hooks_or_overlay(self):
        guest=self.guest()
        with patch('plugin_guest.input_desktop',return_value='Default'):
            state=guest.status()
        self.assertFalse(state['hooks_active'])
        self.assertIsNone(guest.action_overlay)
        self.assertEqual(state['input_gate']['owner'],'human')

    def test_cleanup_releases_inputs_before_removing_hooks(self):
        guest=self.guest();calls=[]
        backend=Mock();backend.pressed_keys=set();backend.pressed_buttons=set()
        backend.release_owned_inputs.side_effect=lambda:calls.append('release')
        guest.system=Mock(id=uuid.uuid4().hex,backend=backend)
        guest.monitor=Mock();guest.monitor.thread.is_alive.return_value=False
        guest.monitor.__exit__=Mock(side_effect=lambda:calls.append('unhook'))
        with patch('plugin_guest.input_desktop',return_value='Default'):
            result=guest.cleanup('test')
        self.assertEqual(calls,['release','unhook'])
        self.assertFalse(result['hooks_active']);self.assertIsNone(result['system_session_id'])

    def test_release_failure_preserves_session_for_recovery(self):
        guest=self.guest();guest.system=Mock(id=uuid.uuid4().hex)
        guest.system.backend.release_owned_inputs.side_effect=RuntimeError('cannot release')
        with self.assertRaises(RuntimeError):guest.cleanup('test')
        self.assertIsNotNone(guest.system)
        self.assertIn('cannot release',guest.cleanup_error)
        guest.system=None

    def test_cleanup_partial_send_does_not_clear_owned_keys(self):
        backend=DesktopBackend.__new__(DesktopBackend)
        backend.pressed_keys={17};backend.pressed_buttons=set();backend.input_events=0
        backend.u=Mock();backend.u.SendInput.return_value=0
        with self.assertRaises(DesktopError):backend.release_owned_inputs()
        self.assertEqual(backend.pressed_keys,{17})

    def test_letter_held_before_hook_install_is_rejected(self):
        backend=SystemDesktopBackend.__new__(SystemDesktopBackend)
        backend.u=Mock();backend.u.GetAsyncKeyState.side_effect=lambda key:0x8000 if key==65 else 0
        with self.assertRaises(DesktopPaused):backend._released_inputs()
        backend.u.SendInput.assert_not_called()


if __name__=='__main__':unittest.main()
