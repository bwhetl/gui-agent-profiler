"""参数错误保留 frame，未知执行结果丢弃 frame；全程不发送真实输入。"""
import threading
import unittest
from unittest.mock import Mock

from tests.test_executor import Driver
from action_schema import ACT_SCHEMA, validate_act_arguments
from host.driver import HostDriver
from jsonschema import Draft7Validator


class PreflightTests(unittest.TestCase):
    def test_cross_window_batch_rejects_coordinates_before_acquiring_control(self):
        args = {'frame_id':'f','target_window':{'app':'notepad.exe'},
                'actions':[{'action':'click','point_px':[100,200]}]}
        with self.assertRaisesRegex(ValueError,'跨窗口批次'):
            validate_act_arguments(args)
        args['actions']=[{'action':'press_key','key':'Shift+ArrowLeft','expect_window':{'app':'notepad.exe'}}]
        validate_act_arguments(args)

    def test_schema_and_multiple_indexed_errors(self):
        Draft7Validator.check_schema(ACT_SCHEMA)
        with self.assertRaises(ValueError) as caught:
            validate_act_arguments({'frame_id': 'frame', 'actions': [
                {'action': 'click'}, {'action': 'fill_text'},
                {'action': 'press_key', 'key': 'ESC', 'modifiers': ['Win']} ]})
        message = str(caught.exception)
        for field in ('actions[0].point', 'actions[1].point', 'actions[1].text', 'actions[2].key', 'modifiers'):
            self.assertIn(field, message)

    def test_valid_focus_keyboard_actions_need_no_point(self):
        validate_act_arguments({'frame_id': 'frame', 'actions': [
            {'action': 'press_key', 'key': 'Ctrl+L'}, {'action': 'type_text', 'text': '网址'},
            {'action': 'press_key', 'key': 'Enter'}]})
        for action in ([], None, {}, {'action': 'click', 'point': [500, 500]}, {'action': []}, {'action': 'press_key', 'key': 'Ctrl+Ctrl+A'},
                       {'action': 'wait', 'duration_s': float('nan')}):
            with self.subTest(action=action), self.assertRaises(ValueError):
                validate_act_arguments({'frame_id': 'frame', 'actions': [action]})

    def driver(self):
        driver = Driver.__new__(Driver)
        driver.operation_lock = threading.RLock()
        driver.open = Mock(); driver.status = Mock(return_value={'epoch': 1})
        driver.rpc = Mock(return_value={}); driver.image = Mock(return_value=None)
        driver.record = {'steps': []}; driver.save = Mock()
        driver.last_frame = {'frame_id': 'frame', 'sha256': 'mock', 'size': [1920, 1080]}
        from frame_inspection import FrameInspection
        driver.inspection = FrameInspection('.')
        driver.inspection.remember(driver.last_frame)
        return driver

    def test_vm_preflight_preserves_frame_and_corrected_call_reuses_it(self):
        driver = self.driver(); frame = driver.last_frame
        with self.assertRaises(ValueError):
            driver.invoke('ga_act', {'frame_id': 'frame', 'actions': [{'action': 'fill_text', 'text': 'abc'}]})
        self.assertIs(driver.last_frame, frame)
        driver.rpc.assert_not_called(); driver.open.assert_not_called()
        driver.invoke('ga_act', {'frame_id': 'frame', 'actions': [{'action': 'wait', 'duration_s': 0}]})
        driver.rpc.assert_called_once()
        self.assertIsNone(driver.last_frame)

    def test_unknown_execution_result_still_invalidates_frame(self):
        driver = self.driver(); driver.rpc.side_effect = RuntimeError('connection lost')
        with self.assertRaises(RuntimeError):
            driver.invoke('ga_act', {'frame_id': 'frame', 'actions': [{'action': 'wait'}]})
        self.assertIsNone(driver.last_frame)

    def test_host_preflight_does_not_cancel_existing_session(self):
        driver = HostDriver.__new__(HostDriver)
        driver.record = {'steps': []}; driver.save = Mock(); driver.cancel = Mock(); driver.cleanup = Mock()
        driver.system = Mock(); driver.system.frames = {'frame': {'frame_id': 'frame'}}
        with self.assertRaises(ValueError):
            driver.invoke('ga_act', {'frame_id': 'frame', 'actions': [{'action': 'press_key', 'key': 'ESC'}]})
        self.assertIn('frame', driver.system.frames)
        driver.cancel.assert_not_called(); driver.cleanup.assert_not_called()
        driver.system.invoke.assert_not_called()


if __name__ == '__main__':
    unittest.main()
