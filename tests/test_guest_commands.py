import subprocess
import sys
from pathlib import Path
import unittest
from unittest.mock import Mock,patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'runtime/app'))
from guest_commands import execute
from tests.test_runtime import RuntimeCase,CLEAN
from vm_lease import VmLease,VmBusy


class GuestCommandTests(unittest.TestCase):
    def test_unprivileged_never_starts_command(self):
        with patch('guest_commands.ctypes.windll.shell32.IsUserAnAdmin',return_value=0),patch('guest_commands.subprocess.Popen') as launch:
            with self.assertRaises(PermissionError):execute('whoami')
            launch.assert_not_called()

    def test_timeout_is_explicitly_unknown_and_not_retried(self):
        process=Mock(pid=123,returncode=-1)
        process.wait.side_effect=[subprocess.TimeoutExpired('test',1),0]
        with patch('guest_commands.ctypes.windll.shell32.IsUserAnAdmin',return_value=1),patch('guest_commands.subprocess.Popen',return_value=process) as launch:
            result=execute('Start-Sleep 60',timeout_s=1)
            self.assertTrue(result['outcome_unknown']);self.assertTrue(result['timed_out'])
            self.assertFalse(result['host_execution']);launch.assert_called_once();process.kill.assert_called_once()


class AdminControllerTests(RuntimeCase):
    def test_task_and_unprivileged_guest_cannot_execute(self):
        controller=self.controller();controller.session='other'
        with self.assertRaises(VmBusy):controller.execute({'script':'whoami'})
        controller.guest_rpc.assert_not_called();controller.session=None
        with self.assertRaises(PermissionError):controller.execute({'script':'whoami'})
        self.assertFalse(controller.lease.snapshot()['occupied'])

    def test_locked_admin_maintenance_holds_and_releases_lease(self):
        controller=self.controller();observer=VmLease(self.config['lease_root'],self.config['vm_id'])
        def rpc(method,*args,**kwargs):
            self.assertTrue(observer.snapshot()['occupied'])
            if method=='status':return {**CLEAN,'administrator':True,'desktop_error':'locked'}
            self.assertEqual(method,'admin_exec');return {'returncode':0,'host_execution':False}
        controller.guest_rpc=Mock(side_effect=rpc)
        result=controller.execute({'script':'whoami'})
        self.assertEqual(result['returncode'],0);self.assertFalse(observer.snapshot()['occupied'])


if __name__=='__main__':unittest.main()
