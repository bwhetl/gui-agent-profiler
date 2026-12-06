"""用离线的临时 PNG 验证历史证据的范围、像素和两个驱动的控制边界。"""
import base64
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
import uuid

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'server'))
from driver import Driver
from host.driver import HostDriver
from frame_inspection import FrameInspection


class InspectionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / 'input.png'
        self.picture = Image.frombytes('RGB', (17, 11), bytes(i % 251 for i in range(17 * 11 * 3)))
        self.picture.save(self.source)
        self.frame = {
            'frame_id': uuid.uuid4().hex, 'image': str(self.source), 'size': [17, 11],
            'monitor': 1, 'capture_origin': [55, 12], 'window': None, 'captured_unix': 123,
            'sha256': hashlib.sha256(self.source.read_bytes()).hexdigest(),
            'vm_id': 'test-vm', 'scope': 'host_desktop', 'target': 'host',
        }
        self.args = {'frame_id': self.frame['frame_id'], 'box_px': [2, 1, 17, 11]}

    def archive(self):
        directory = self.root / 'run'
        path = directory / 'frames' / self.frame['frame_id'] / 'screenshot.png'
        path.parent.mkdir(parents=True)
        path.write_bytes(self.source.read_bytes())
        inspector = FrameInspection(directory)
        inspector.remember(self.frame)
        return inspector, path

    def test_preview_pixels_map_for_actions_and_inspection(self):
        inspector, _ = self.archive()
        inspector.remember(self.frame, [9, 6])
        args = {'frame_id': self.frame['frame_id'], 'actions': [
            {'action': 'drag', 'point_px': [0, 0], 'end_point_px': [8, 5], 'watch_region': [3, 2, 9, 6]}]}
        mapped = inspector.action_arguments(args)['actions'][0]
        self.assertEqual(mapped['end_point'], [16, 10])
        self.assertEqual(mapped['watch_region'], [5, 3, 17, 11])
        self.assertEqual(inspector.inspect(self.frame['frame_id'], [3, 2, 9, 6])[0]['source_box_px_ltrb'], mapped['watch_region'])
        args['actions'].append({'action': 'click', 'point_px': [9, 2]})
        with self.assertRaisesRegex(ValueError, r'actions\[1\]'):
            inspector.action_arguments(args)

    def test_both_drivers_revisit_old_frame_without_acquiring_control_or_updating_latest(self):
        for cls in (HostDriver, Driver):
            with self.subTest(driver=cls.__name__):
                driver = cls.__new__(cls)
                driver.operation_lock = threading.RLock()
                driver.directory = self.root / cls.__name__
                driver.inspection = FrameInspection(driver.directory)
                driver.record = {'steps': []}
                driver.save = Mock()
                driver.open = Mock()
                driver.control = Mock()
                driver.system = Mock()
                driver.status = Mock(return_value={'epoch': 1})
                driver.rpc = Mock()
                driver.id = 'test'
                driver.vm_id = self.frame['vm_id']
                invoke_backend = driver.rpc if cls is Driver else driver.system.invoke
                new_id = uuid.uuid4().hex
                invoke_backend.side_effect = [
                    {'frame': dict(self.frame)},
                    {'frame': dict(self.frame, frame_id=new_id)},
                ]
                for _ in range(2):
                    driver.invoke('ga_observe', {})
                if cls is HostDriver:
                    # 模拟 A/B 两帧已返回后用户接管期间的桌面生命周期。
                    driver.system.last_frame_id = new_id
                    driver.last_use = 10
                    driver.cancelled_reason = '用户接管'
                    driver.opened = False
                driver.open.reset_mock()
                driver.status.reset_mock()
                invoke_backend.reset_mock()
                steps = len(driver.record['steps'])
                result = driver.invoke('ga_inspect', self.args)
                meta = json.loads(result['content'][0]['text'])
                self.assertFalse(result['isError'])
                self.assertFalse(meta['actionable'])
                self.assertNotIn('frame', meta)
                self.assertEqual(meta['source_frame_id'], self.frame['frame_id'])
                self.assertEqual(meta['source_size_px'], [17, 11])
                self.assertEqual(meta['source_box_px_ltrb'], [2, 1, 17, 11])
                with Image.open(io.BytesIO(base64.b64decode(result['content'][1]['data']))) as image:
                    self.assertEqual(image.size, (15, 10))
                    self.assertEqual(image.tobytes(), self.picture.crop((2, 1, 17, 11)).tobytes())
                with self.assertRaises(ValueError):
                    driver.invoke('ga_inspect', dict(self.args, frame_id='a' * 32))
                records = driver.record['steps'][steps:]
                self.assertEqual(len(records), 2)
                self.assertNotIn('source_sha256', meta)
                self.assertEqual(records[0]['result'], {**meta, 'source_sha256': self.frame['sha256']})
                self.assertIn('error', records[1])
                self.assertEqual(records[0]['arguments'], self.args)
                for entry in records:
                    self.assertEqual(entry['tool'], 'ga_inspect')
                    self.assertGreaterEqual(entry['elapsed_s'], 0)
                    self.assertGreater(entry['time'], 0)
                self.assertNotIn(result['content'][1]['data'], json.dumps(records))
                driver.open.assert_not_called()
                driver.status.assert_not_called()
                invoke_backend.assert_not_called()
                if cls is HostDriver:
                    self.assertEqual(driver.system.last_frame_id, new_id)
                    self.assertEqual(driver.last_use, 10)
                    self.assertEqual(driver.cancelled_reason, '用户接管')
                    self.assertFalse(driver.opened)
                else:
                    self.assertEqual(driver.last_frame['frame_id'], new_id)

    def test_rejects_cross_session_unreturned_paths_tampering_and_invalid_boxes(self):
        inspector, path = self.archive()
        # 即使指向同一个归档目录，新的 MCP 客户端也没有此前返回帧的内存索引。
        with self.assertRaises(ValueError):
            FrameInspection(self.root / 'run').inspect(**self.args)
        for frame_id in ('../other', str(path), 'f' * 32, self.frame['frame_id'] + '\n'):
            with self.subTest(frame_id=frame_id), self.assertRaises(ValueError):
                inspector.inspect(frame_id, [0, 0, 1, 1])
        for box in ([0, 0, 0, 8], [0, 1, 5, 0], [0, 0, 1001, 999], [-1, 0, 5, 5],
                    [False, 0, 5, 5], [0, 0, 1.5, 9], [0, 0, 3], None):
            with self.subTest(box=box), self.assertRaises(ValueError):
                inspector.inspect(self.frame['frame_id'], box)
        path.write_bytes(b'untrusted')
        with self.assertRaisesRegex(ValueError, '哈希'):
            inspector.inspect(**self.args)

    def test_rejects_redirected_archive_even_if_bytes_match(self):
        import _winapi
        inspector, path = self.archive()
        outside = self.root / 'other-session'
        path.parent.rename(outside)
        _winapi.CreateJunction(str(outside), str(path.parent))
        with self.assertRaisesRegex(ValueError, '重定向'):
            inspector.inspect(**self.args)

    def test_bounds_source_and_returned_crop(self):
        inspector, _ = self.archive()
        for bound in ('MAX_SOURCE_BYTES', 'MAX_SOURCE_EDGE', 'MAX_SOURCE_PIXELS',
                      'MAX_CROP_PIXELS', 'MAX_CROP_BYTES'):
            with self.subTest(bound=bound), patch('frame_inspection.' + bound, 1):
                with self.assertRaisesRegex(ValueError, '上限'):
                    inspector.inspect(**self.args)
