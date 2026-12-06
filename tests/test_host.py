"""本机门禁与生命周期的离线测试；不装真实钩子、不发送键鼠。"""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch, MagicMock

from host.gate import HostInputGate, AGENT_INPUT_TAG
from host.driver import HostDriver


class GateCase(unittest.TestCase):
    def test_hold_escape_once_and_release_cancels_short_hold(self):
        now = [0.0]; calls = []
        gate = HostInputGate(calls.append, clock=lambda: now[0])
        gate.transition('agent')
        self.assertTrue(gate.keyboard(0x100, 27, 0, 0))
        now[0] = .9; gate.poll(); self.assertEqual(calls, [])
        gate.keyboard(0x101, 27, 0, 0)
        now[0] = 2; gate.poll(); self.assertEqual(calls, [])
        gate.keyboard(0x100, 27, 0, 0)
        now[0] = 2.8; gate.keyboard(0x100, 27, 0, 0)  # autorepeat 不重置计时
        now[0] = 3.3; gate.poll(); gate.poll()
        self.assertEqual(len(calls), 1)

    def test_only_tagged_agent_input_passes_and_injected_escape_does_not_take_over(self):
        now = [0.0]; calls = []
        gate = HostInputGate(calls.append, clock=lambda: now[0]); gate.transition('agent')
        self.assertTrue(gate.keyboard(0x100, 65, 0, 0))
        self.assertTrue(gate.mouse(0x200, (100, 100), 0, 0))
        self.assertFalse(gate.keyboard(0x100, 65, 0x10, AGENT_INPUT_TAG))
        self.assertFalse(gate.mouse(0x201, (100, 100), 1, AGENT_INPUT_TAG))
        gate.keyboard(0x100, 27, 0x10, 0); now[0] = 3; gate.poll()
        self.assertEqual(calls, [])
        gate.keyboard(0x100, 27, 0, 0)
        gate.keyboard(0x101, 27, 0x10, 0)  # 其他程序伪造的key-up不能打断真实长按
        now[0] = 4.3; gate.poll()
        self.assertEqual(len(calls), 1)


class LifecycleCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        config = self.folder / 'host.json'
        config.write_text(json.dumps({'target': 'host', 'runtime_kind': 'ga-windows-host',
            'records_root': str(self.folder / 'runs')}), encoding='utf-8')
        self.patches = [patch('host.driver.interactive_session', return_value=123),
                        patch('host.driver.VmLease'), patch('host.driver.HostDriver.watch')]
        for p in self.patches: p.start(); self.addCleanup(p.stop)
        self.driver = HostDriver(config)
        self.driver.lease.snapshot.return_value = {'held': False, 'occupied': False}
        self.addCleanup(self.driver.dispose)

    def test_cancelled_consent_never_installs_hook_or_executes_input(self):
        with patch('host.driver.desktop_check'), patch('host.driver.HostUI') as ui, patch('host.driver.DesktopMonitor') as monitor:
            ui.return_value.confirm.return_value = False
            with self.assertRaises(Exception): self.driver.open()
            monitor.assert_not_called()
            self.assertFalse(self.driver.opened)
            self.driver.lease.release.assert_called()

    def test_status_has_explicit_host_target_without_prompt_or_capture(self):
        with patch('host.driver.HostUI') as ui:
            result = self.driver.invoke('ga_status', {})
            ui.assert_not_called()
        payload = json.loads(result['content'][0]['text'])
        self.assertEqual(payload['target'], 'host')
        self.assertTrue(payload['host_input_injection'])
        self.assertFalse(payload['session_open'])

    def test_takeover_stops_before_restoring_user_and_does_not_reopen(self):
        self.driver.control = MagicMock(); self.driver.input_gate = MagicMock()
        self.driver.system = MagicMock(); order = []
        self.driver.control.stop.side_effect = lambda _: order.append('stop')
        self.driver.system.backend.release_owned_inputs.side_effect = lambda: order.append('release')
        self.driver.input_gate.transition.side_effect = lambda _: order.append('human')
        self.driver.cancel('用户接管')
        self.assertEqual(order, ['stop', 'release', 'human'])
        with patch('host.driver.HostUI') as ui:
            with self.assertRaises(Exception): self.driver.open()
            ui.assert_not_called()

    def test_vm_configuration_cannot_enable_host(self):
        file = self.folder / 'vm.json'; file.write_text('{"target":"vm"}', encoding='utf-8')
        with self.assertRaises(ValueError): HostDriver(file)

    def test_failed_release_retains_lease_and_input_state(self):
        self.driver.control = MagicMock(); self.driver.input_gate = MagicMock()
        system = self.driver.system = MagicMock()
        system.backend.release_owned_inputs.side_effect = RuntimeError('释放未确认')
        with self.assertRaises(RuntimeError): self.driver.cleanup()
        self.driver.lease.release.assert_not_called()
        self.assertIs(self.driver.system, system)
        self.assertIsNotNone(self.driver.cleanup_error)
        system.backend.release_owned_inputs.side_effect = None
        self.driver.cleanup()
        self.driver.lease.release.assert_called_once()

    def test_resume_requires_new_consent(self):
        self.driver.cancelled_reason = '长按 Esc，用户接管本机'
        with patch.object(self.driver, 'open') as opening:
            self.driver.invoke('ga_control', {'action': 'resume'})
            opening.assert_called_once()
        self.assertIsNone(self.driver.cancelled_reason)


if __name__ == '__main__': unittest.main()
