"""纯执行协议与 VM 限制：测试不发送真实桌面输入。"""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'runtime/app'))
sys.path.insert(0,str(ROOT/'server'))
from system_contract import key_codes, validate_action
from driver import Driver
from system_desktop import SystemDesktopBackend, SystemSession
from desktop_backend import DesktopPaused


class ContractTests(unittest.TestCase):
    def test_target_window_ambiguity_blocks_activation(self):
        s=SystemSession.__new__(SystemSession)
        s.backend=Mock()
        candidates=[{'app':r'C:\Windows\notepad.exe','title':'同名文件','id':i} for i in [1,2]]
        with patch('system_desktop.windows',return_value=candidates), self.assertRaisesRegex(DesktopPaused,'2 个'):
            s.target_frame({}, {'app':'notepad.exe'},1)
        s.backend.window_action.assert_not_called()

    def test_target_window_rechecks_identity_after_activation(self):
        s=SystemSession.__new__(SystemSession);s.backend=Mock();s.guest=Mock()
        target={'id':1,'pid':2,'app':r'C:\Windows\notepad.exe','process_created':3,
                'title':'A - Notepad','foreground':False}
        s.backend.observe.return_value=('path',{'window':{**target,'pid':99}})
        with patch('system_desktop.windows',return_value=[target]), self.assertRaisesRegex(DesktopPaused,'身份'):
            s.target_frame({}, {'app':'notepad.exe','title':'A -'},1)
        s.backend.execute.assert_not_called()

    def test_navigation_down_and_up_identify_the_same_extended_key(self):
        backend = SystemDesktopBackend.__new__(SystemDesktopBackend)
        for name, scan in [('Left',0x4B),('Up',0x48),('Right',0x4D),('Down',0x50)]:
            plain = key_codes(name)
            self.assertEqual(key_codes('Shift+Arrow'+name), [0x10,*plain])
            down, up = [backend._key(vk=plain[0],flags=f).ki for f in (0,2)]
            self.assertEqual((down.wScan,down.dwFlags,up.wScan,up.dwFlags),(scan,1,scan,3))

    def test_window_guard_stops_dependent_input_and_keeps_observed_frame(self):
        session=SystemSession.__new__(SystemSession)
        session.id='t';session.guest=Mock();session.guest.actions=0;session.guest.image.return_value={}
        session.backend=Mock();session.backend.last_capture_ms={'observation_ms':5.0,'save_ms':2.0};session.backend.execute.return_value={'action':'press_key'}
        session.backend.feedback_baseline.return_value=(Mock(),False)
        session.backend.observe_after.return_value=('path',{'frame_id':'last','visual_feedback':{'window_ready':False}})
        session.frames={'f':{'frame_id':'f'}};session.last_frame_id='f'
        out=session.invoke('system_act',{'session_id':'t','epoch':1,'frame_id':'f','actions':[
            {'action':'press_key','key':'Ctrl+S','expect_window':'另存为'},{'action':'type_text','text':'不可提前写入'}]})
        self.assertEqual(out['error']['unsent_actions'],1)
        self.assertEqual(session.backend.execute.call_count,1)
        self.assertEqual(session.last_frame_id,'last')
        session.backend.observe.assert_not_called()

    def test_general_shortcuts(self):
        for value in ('Alt+Tab','Win+E','Ctrl+Shift+S','Ctrl+Alt+Delete','F12','PageDown','Ctrl+Tab'):
            self.assertTrue(key_codes(value))
        for value in ('Foo','A+B','Ctrl+Ctrl+A','Ctrl++A','中文',None):
            with self.assertRaises(ValueError):key_codes(value)

    def test_bad_batch_rejected_before_input(self):
        for value in ({'action':'click'},{'action':'click','point':[-1,100]},
                      {'action':'type_text','text':'abc\0'}, {'action':'scroll','point':[1,1],'steps':True},
                      {'action':'wait','duration_s':float('nan')},{'action':'wait','python':'print(1)'}):
            with self.assertRaises(ValueError):validate_action(value)

    def test_multiline_and_modifiers(self):
        self.assertEqual(validate_action({'action':'type_text','text':'一行\n二行\t😀'})['text'],'一行\n二行\t😀')
        self.assertEqual(validate_action({'action':'scroll','point':[500,500],'modifiers':['Shift']})['modifiers'],['Shift'])


class DriverTests(unittest.TestCase):
    def test_open_prepares_offline_vm_before_open_rpc(self):
        driver=self.make();self.addCleanup(driver.dispose)
        driver.status=Mock(side_effect=[RuntimeError('未连接'),{'paused':True}])
        driver.rpc=Mock(return_value={});driver.heartbeat=Mock()
        with patch('driver.ensure_ready') as prepare:driver.open()
        prepare.assert_called_once();self.assertTrue(driver.opened)
        self.assertEqual(driver.rpc.call_args.args[0],'system_open')

    def test_failed_preparation_sends_no_open_or_action(self):
        driver=self.make();self.addCleanup(driver.dispose);driver.status=Mock(side_effect=RuntimeError('未连接'));driver.rpc=Mock()
        with patch('driver.ensure_ready',side_effect=TimeoutError('等待执行器')):
            with self.assertRaises(TimeoutError):driver.open()
        driver.rpc.assert_not_called();self.assertFalse(driver.opened)

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.config={'vm_id':'df94ddb9-6868-447f-8520-0fdf8dcaff02','service_id':'f483532c-d074-43fd-9422-0afef20336e0',
                     'controller_url':'http://127.0.0.1:18771','controller_token':'t'*64,
                     'records_root':self.temp.name+'/records','lease_root':self.temp.name+'/locks'}

    def make(self):
        path=Path(self.temp.name)/'config.json';path.write_text(json.dumps(self.config),encoding='utf-8')
        return Driver(path)

    def test_reject_non_vm_endpoint(self):
        for url in ('http://localhost:18770','https://127.0.0.1:18770','http://127.0.0.1:18770/path','http://example.com'):
            self.config['controller_url']=url
            with self.assertRaises(ValueError):self.make()

    def test_identity_and_busy_guard(self):
        driver=self.make();self.addCleanup(driver.dispose)
        driver.call=Mock(return_value={'vm_id':'wrong'})
        with self.assertRaises(RuntimeError):driver.status()
        driver.status=Mock(return_value={'paused':False})
        with self.assertRaises(RuntimeError):driver.open()
        self.assertFalse(driver.opened)

    def test_lease_lifetime_delegated_to_controller(self):
        driver=self.make();self.addCleanup(driver.dispose)
        driver.status=Mock(return_value={'paused':True});driver.rpc=Mock(return_value={})
        driver.open();self.assertTrue(driver.opened)
        driver.rpc.assert_called_once_with('system_open')
        driver.close();self.assertFalse(driver.opened)
        driver.rpc.assert_called_with('system_close')

    def test_act_requires_latest_frame(self):
        driver=self.make();self.addCleanup(driver.dispose)
        driver.open=Mock();driver.status=Mock(return_value={'epoch':1});driver.rpc=Mock()
        with self.assertRaises(RuntimeError):driver.invoke('ga_act',{'frame_id':'old','actions':[{'action':'wait'}]})
        driver.rpc.assert_not_called()

    def test_file_sharing_lock_only_retries_save(self):
        driver=self.make();self.addCleanup(driver.dispose)
        driver.rpc=Mock();driver.record['verified']=True
        original=Path.replace;attempts=[]
        denial=PermissionError('sharing lock');denial.winerror=32
        def transient(path,target):
            attempts.append(str(target))
            if len(attempts)==1:raise denial
            return original(path,target)
        with patch.object(Path,'replace',transient):driver.save()
        self.assertEqual(len(attempts),2)
        self.assertTrue(json.loads((driver.directory/'session.json').read_text(encoding='utf-8'))['verified'])
        driver.rpc.assert_not_called()

    def test_tool_summary_keeps_raw_evidence_unchanged(self):
        raw={'rpc_timing':{'duration_s':1},'receipts':[{'components':[{'action':'type_text','text':'abc'}]}]}
        brief=Driver.public_result(raw)
        self.assertNotIn('rpc_timing',brief)
        self.assertNotIn('components',brief['receipts'][0])
        self.assertEqual(raw['receipts'][0]['components'][0]['text'],'abc')


class ExecutorTests(unittest.TestCase):
    def test_observation_retry_never_repeats_input(self):
        backend=SystemDesktopBackend.__new__(SystemDesktopBackend)
        backend.control=Mock()
        backend._capture=Mock(side_effect=[DesktopPaused('截图期间前台窗口变化，请重新观察'),('path',{'frame_id':'new'})])
        backend.execute=Mock()
        self.assertEqual(backend.observe(),('path',{'frame_id':'new'}))
        backend.execute.assert_not_called()
        self.assertEqual(backend._capture.call_count,2)

    def test_window_metadata_does_not_enter_identity_check(self):
        backend=SystemDesktopBackend.__new__(SystemDesktopBackend)
        backend.control=Mock();backend.desktop_check=Mock();backend.frame_root=Path('.')
        identity={'id':1,'pid':2,'app':'C:/notepad.exe','process_created':123,'title':'test'}
        item={**identity,'rect':[0,0,1000,800],'maximized':False}
        with patch('system_desktop.windows',return_value=[item]),patch('system_desktop.window_identity',return_value=identity),patch('system_desktop.DesktopBackend') as bound:
            backend.window_action(1,'maximize')
            self.assertEqual(bound.call_args.args[0],identity)
            bound.return_value.set_window_state.assert_called_once_with('maximize')

    def test_reused_window_handle_rejected(self):
        backend=SystemDesktopBackend.__new__(SystemDesktopBackend)
        backend.control=Mock();backend.desktop_check=Mock();backend.frame_root=Path('.')
        current={'id':1,'pid':2,'app':'C:/notepad.exe','process_created':123,'title':'test'}
        with patch('system_desktop.windows',return_value=[current]),patch('system_desktop.window_identity',return_value=current),patch('system_desktop.DesktopBackend') as bound:
            with self.assertRaises(DesktopPaused):backend.window_action(1,'activate',expected={**current,'process_created':122})
            bound.assert_not_called()

    def test_batch_validation_happens_before_execution(self):
        session=SystemSession.__new__(SystemSession)
        session.id='test';session.guest=Mock();session.backend=Mock();session.frames={'f':{'frame_id':'f'}};session.last_frame_id='f'
        with self.assertRaises(ValueError):session.invoke('system_act',{'session_id':'test','frame_id':'f','epoch':1,
            'actions':[{'action':'wait'},{'action':'click'}]})
        session.backend.execute.assert_not_called()

    def test_stale_epoch_does_not_inject(self):
        backend=SystemDesktopBackend.__new__(SystemDesktopBackend)
        backend.control=Mock();backend.control.checkpoint.side_effect=DesktopPaused('paused')
        backend.desktop_check=Mock()
        with self.assertRaises(DesktopPaused):backend.validate_frame({'observation_epoch':1})
        backend.desktop_check.assert_not_called()


if __name__=='__main__':unittest.main()
