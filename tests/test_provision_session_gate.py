"""升级会话门禁回归：不连接VM，不发送输入。"""
import base64
import contextlib
import io
import json
from pathlib import Path
import re
import sys
import types
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tools'))
import provision
from guest_bootstrap import unique_active_session


class SessionGateTests(unittest.TestCase):
    def sessions(self, rows):
        return types.SimpleNamespace(WTSActive=0, WTSUserName=5,
            WTSEnumerateSessions=lambda: [{'SessionId': n, 'State': state} for n,state,user in rows],
            WTSQuerySessionInformation=lambda _, n, kind: next(user for sid,state,user in rows if sid==n))

    def test_disconnected_missing_duplicate_and_normal(self):
        for rows in ([(1,4,'private-user')], [], [(1,0,'private-user'),(3,0,'private-user')], [(3,0,'other')]):
            with self.subTest(rows=rows), self.assertRaises(RuntimeError) as caught:
                unique_active_session('private-user', self.sessions(rows))
            self.assertNotIn('private-user', str(caught.exception))
        self.assertEqual(unique_active_session('PRIVATE-user', self.sessions([(1,0,'private-user'),(3,4,'private-user')])),1)

    def test_guest_script_has_sanitized_failure(self):
        code=provision.session_preflight_code('C:/GA-Windows-MCP','C:/seed','private-user')
        script=base64.b64decode(re.search(r"FromBase64String\('([^']+)'\)",code).group(1)).decode('utf-8')
        for sessions in (self.sessions([(1,4,'private-user')]), Mock(WTSEnumerateSessions=Mock(side_effect=RuntimeError('private-user')))):
            stderr=io.StringIO()
            with patch.dict(sys.modules, {'win32ts':sessions}), contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit) as caught:
                exec(script,{})
            self.assertEqual(caught.exception.code,1)
            self.assertEqual(stderr.getvalue(),'session_preflight_rejected\n')
        with patch.dict(sys.modules, {'win32ts':self.sessions([(1,0,'private-user')])}):
            exec(script,{})

    def test_deploy_gate_before_upload_and_switch(self):
        connection={'vm_id':'vm','service_id':'service','session_timeout_s':30}
        settings={'guest_root':r'C:\GA-Windows-MCP','python_seed':r'C:\seed','management_channel':'unused','expected_user':'private-user','expected_computer':'vm'}
        channel=Mock();channel.command.side_effect=RuntimeError('rejected')
        with patch.object(provision,'Management',return_value=channel),self.assertRaises(RuntimeError):
            provision.deploy(connection,settings,idle_worker_pid=123)
        channel.upload.assert_not_called()
        channel=Mock();channel.command.side_effect=['',json.dumps({'ok':True})]
        with patch.object(provision,'Management',return_value=channel),patch.object(provision,'atomic_json'):
            provision.deploy(connection,settings,idle_worker_pid=123)
        initial=channel.command.call_args_list[0].args[0]
        staged=channel.command.call_args_list[1].args[0]
        self.assertIn(initial,staged)
        self.assertLess(staged.index(initial),staged.index('Stop-Process'))
        self.assertLess(staged.index(initial),staged.index('Copy-Item'))
        self.assertLess(staged.index(initial),staged.index('Register-ScheduledTask'))


if __name__=='__main__':unittest.main()
