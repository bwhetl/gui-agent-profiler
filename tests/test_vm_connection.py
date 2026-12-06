import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock,patch
from types import SimpleNamespace
from workbench.vm_connection import VmConnector


class VmConnectionTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);(self.root/'config').mkdir();(self.root/'state').mkdir()
        self.vm='df94ddb9-6868-447f-8520-0fdf8dcaff02'
        (self.root/'config/connection.json').write_text(json.dumps({'vm_id':self.vm,'lease_root':str(self.root/'locks')}),encoding='utf-8')
        hub=SimpleNamespace(lock=threading.Lock(),config={'vm_id':self.vm,'vnc_port':5907,'vnc_host':'old'})
        self.job=VmConnector(self.root,hub);self.job.ensure_executor=Mock()

    def socket(self):
        context=Mock();stream=Mock();stream.recv.return_value=b'RFB 003.008\n'
        context.__enter__=Mock(return_value=stream);context.__exit__=Mock(return_value=False)
        return context

    def test_running_reuses_vm_and_refreshes_target(self):
        self.job.inspect=Mock(return_value={'state':'Running','name':'test','addresses':['172.29.1.2']})
        with patch('workbench.vm_connection.socket.create_connection',return_value=self.socket()):self.job.run()
        self.assertTrue(self.job.status()['ready']);self.job.ensure_executor.assert_called_once()
        self.assertEqual(json.loads((self.root/'state/live.json').read_text())['vnc_host'],'172.29.1.2')

    def test_live_probe_happens_after_shared_ga_preparation(self):
        self.job.inspect=Mock(side_effect=lambda _: (self.job.ensure_executor.assert_called_once() or {'state':'Running','name':'test','addresses':['172.29.1.2']}))
        with patch('workbench.vm_connection.socket.create_connection',return_value=self.socket()):self.job.run()
        self.assertTrue(self.job.status()['ready']);self.assertTrue(self.job.status()['ga_ready'])

    def test_wrong_vm_identity_blocks_start(self):
        self.job.hub.config['vm_id']='other'
        self.job.run();self.assertFalse(self.job.status()['ready'])
        self.job.ensure_executor.assert_not_called()


if __name__=='__main__':unittest.main()
