"""取证窗的纯像素、接管与正式 stdio 回归；相机和 SendInput 均为测试替身。"""
import base64
import contextlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import uuid

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'runtime/app'))
import pixel_window
from action_schema import validate_act_arguments
from desktop_backend import DesktopControl
from host.driver import HostDriver
from plugin_controller import Controller
from plugin_guest import Guest
from system_desktop import SystemSession
from visual_feedback import signature


BOX = {'box_px': [20, 15, 60, 45], 'duration_ms': 440}
SIZE = (80, 60)
WINDOW = {'id': 42, 'pid': 77, 'title': '模拟窗口'}
FRAME = {'size': list(SIZE), 'capture_origin': [0, 0], 'window': WINDOW}
ACTION = {'action': 'press_key', 'key': 'Enter'}


def scene(color):
    picture = Image.new('RGB', SIZE, '#dddddd')
    picture.paste(color, (20, 15, 60, 45))
    return picture


class SelectionTests(unittest.TestCase):
    def run_samples(self, colors, windows=None):
        sampler = pixel_window.PixelWindow(FRAME, BOX, scene('black'))
        sampler.input_mono, sampler.input_unix = 1., 100.
        for i, color in enumerate(colors):
            dt = i * .060
            if sampler.sample(scene(color), (windows or [WINDOW] * len(colors))[i],
                              True, (0, 0), 100 + dt, 1 + dt):
                break
        return sampler.result()

    def test_transient_stable_roi_has_exact_pixels_and_no_identity(self):
        value = self.run_samples(['black'] + ['red'] * 5 + ['blue'] * 5)
        meta = value['pixel_observation']['historical']
        self.assertEqual(meta['source_box_px_ltrb'], [20, 15, 60, 45])
        self.assertNotIn('frame_id', meta)
        self.assertFalse(meta['actionable'])
        self.assertLess(meta['after_input_ms'], value['pixel_observation']['latest_sample_after_input_ms'])
        with Image.open(io.BytesIO(base64.b64decode(value['history_png_base64']))) as crop:
            self.assertEqual(crop.tobytes(), Image.new('RGB', (40, 30), 'red').tobytes())

    def test_persistent_noise_window_change_and_byte_limit_suppress_history(self):
        for colors in (['black'] * 10, ['red'] * 10, ['red', 'blue'] * 5):
            value = self.run_samples(colors)
            self.assertNotIn('history_png_base64', value)
        value = self.run_samples(['red'] * 5 + ['blue'] * 5,
                                 [WINDOW] * 5 + [{'id': 99}] + [WINDOW] * 4)
        self.assertEqual(value['pixel_observation']['history_omitted'], 'window_or_geometry_changed')
        with patch('pixel_window.MAX_BYTES', 1):
            value = self.run_samples(['red'] * 5 + ['blue'] * 5)
        self.assertEqual(value['pixel_observation']['history_omitted'], 'historical_png_exceeds_limit')

    def test_incompatible_requests_and_large_region_fail_before_action(self):
        args = {'frame_id': 'f', 'evidence_window': BOX, 'actions': [ACTION]}
        for extra in ({'actions': [ACTION, ACTION]}, {'actions': [dict(ACTION, expect_window='另存为')]},
                      {'settle_s': 0}, {'target_window': {'app': 'App.exe'}},
                      {'evidence_window': dict(BOX, duration_ms=True)}, {'actions': [{'action': 'wait'}]},
                      {'actions': [{'action': 'click', 'point_px': [0, 0], 'click_count': 2}]}):
            with self.subTest(extra=extra), self.assertRaisesRegex(ValueError, '未发送输入'):
                validate_act_arguments({**args, **extra})
        session = SystemSession.__new__(SystemSession)
        session.id = 's'
        session.guest = Mock()
        session.backend = Mock()
        session.frames = {'f': dict(FRAME, size=[4096, 4096], frame_id='f')}
        session.last_frame_id = 'f'
        with self.assertRaisesRegex(ValueError, '缩小 ROI'):
            session.invoke('system_act', dict(args, session_id='s', epoch=0, evidence_window=dict(BOX, box_px=[0, 0, 2000, 2000])))
        self.assertIn('f', session.frames)
        session.backend.execute.assert_not_called()


class SimulatedDesktop:
    """运行原始动作与截图循环，仅将设备、前台、相机接到内存图像。"""
    def __init__(self, root):
        self.control = DesktopControl()
        self.actions = 0
        self.log = Mock()
        self.directory = root
        self.desktop_check = Mock()
        self.action_overlay = Mock()
        self.action_overlay.capture.side_effect = contextlib.nullcontext
        self.message = 'red'
        self.samples_after_input = 0
        self.cancel_at = None
        with patch('system_desktop.initialize_dpi'), patch('system_desktop.apis', return_value=(Mock(), None, None)):
            self.session = SystemSession(self, 'test')
        backend = self.session.backend
        backend.u.GetAsyncKeyState.return_value = 0
        backend.u.SendInput.side_effect = lambda n, *_: n
        backend.foreground = Mock(return_value=WINDOW)
        self.camera = Mock()
        self.camera.monitors = [{'left': 0, 'top': 0, 'width': SIZE[0], 'height': SIZE[1]}] * 2
        self.camera.grab.side_effect = self.grab
        self.session.backend.monitors = Mock(return_value=self.camera.monitors)

    image = Guest.image

    def grab(self, selected):
        color = 'black'
        if self.session.backend.input_events:
            self.samples_after_input += 1
            if self.cancel_at == self.samples_after_input:
                self.control.stop('测试人工接管')
            color = self.message if self.samples_after_input <= 5 else 'blue'
        return SimpleNamespace(size=SIZE, bgra=scene(color).tobytes('raw', 'BGRX'))

    def call(self, method, params):
        with patch('mss.MSS', side_effect=lambda: contextlib.nullcontext(self.camera)):
            return self.session.invoke(method, dict(params, coordinate_space='source_px', session_id='test', epoch=0))


class SimulatedBackendTests(unittest.TestCase):
    def test_default_act_never_constructs_window_or_returns_history(self):
        with tempfile.TemporaryDirectory() as directory:
            desktop = SimulatedDesktop(Path(directory))
            before = desktop.call('system_observe', {})['frame']['frame_id']
            with patch('pixel_window.PixelWindow', side_effect=AssertionError('进入了取证窗')):
                result = desktop.call('system_act', {'frame_id': before, 'actions': [ACTION]})
            self.assertIsNone(result['error'])
            self.assertNotIn('pixel_observation', result)
            self.assertNotIn('history_png_base64', result)
            self.assertEqual(result['receipts'][0]['feedback']['state'], 'settled')
            self.assertFalse(hasattr(desktop.session.backend, 'submission_tracker'))

    def test_early_change_outside_roi_has_no_history_and_final_can_be_used(self):
        with tempfile.TemporaryDirectory() as directory:
            desktop = SimulatedDesktop(Path(directory))
            before = desktop.call('system_observe', {})['frame']['frame_id']
            options = dict(BOX, box_px=[0, 0, 10, 8])
            result = desktop.call('system_act', {'frame_id': before, 'actions': [ACTION], 'evidence_window': options})
            self.assertIsNone(result['error'])
            self.assertNotIn('history_png_base64', result)
            self.assertEqual(result['pixel_observation']['history_omitted'], 'no_distinct_stable_pixels')
            self.assertLessEqual(result['pixel_observation']['samples'], pixel_window.MAX_SAMPLES)
            latest = result['frame']['frame_id']
            desktop.session.backend.validate_frame(desktop.session.frames[latest])
            executed = desktop.call('system_act', {'frame_id': latest, 'actions': [ACTION], 'settle_s': 0})
            self.assertIsNone(executed['error'])
            self.assertEqual(desktop.session.backend.u.SendInput.call_count, 2)

    def test_host_history_first_current_last_and_latest_signature_is_current(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            desktop = SimulatedDesktop(root)
            host = HostDriver.__new__(HostDriver)
            host.directory = root / 'host'
            desktop.image = host.image
            before = desktop.call('system_observe', {})['frame']['frame_id']
            value = desktop.call('system_act', {'frame_id': before, 'actions': [ACTION], 'evidence_window': BOX})
            response = host.result(value)
            self.assertEqual([b['type'] for b in response['content']], ['text', 'image', 'image'])
            self.assertEqual(desktop.session.backend.u.SendInput.call_count, 1)
            self.assertEqual(set(desktop.session.frames), {value['frame']['frame_id']})
            self.assertEqual(desktop.session.backend.signature.tobytes(), signature(scene('blue')).tobytes())
            self.assertNotIn('history_png_base64', value)
            self.assertIn('driver_images_prepared_unix', value['pixel_observation'])
            final_path = Path(value['frame']['image'])
            self.assertTrue((final_path.parent / 'historical_pixels.png').is_file())

    def test_takeover_during_sampling_drops_history_and_stops(self):
        with tempfile.TemporaryDirectory() as directory:
            desktop = SimulatedDesktop(Path(directory))
            before = desktop.call('system_observe', {})['frame']['frame_id']
            desktop.cancel_at = 4
            result = desktop.call('system_act', {'frame_id': before, 'actions': [ACTION], 'evidence_window': BOX})
            self.assertIn('接管', result['error']['message'])
            self.assertNotIn('pixel_observation', result)
            self.assertNotIn('frame', result)
            self.assertEqual(desktop.session.backend.u.SendInput.call_count, 1)
            self.assertEqual(desktop.session.frames, {})
            self.assertIsNone(desktop.session.backend.submission_tracker)

    def test_host_preflight_after_takeover_never_reopens_or_renews_control(self):
        host = HostDriver.__new__(HostDriver)
        host.operation_lock = threading.RLock()
        host.opened = False
        host.cancelled_reason = '测试接管'
        host.last_use = 1
        host.open = Mock()
        host.save = Mock()
        host.record = {'steps': []}
        host.cancel, host.cleanup = Mock(), Mock()
        with self.assertRaises(pixel_window.EvidencePreflightError):
            host.invoke('ga_act', {'frame_id': 'old', 'actions': [ACTION], 'evidence_window': BOX})
        host.open.assert_not_called()
        host.cancel.assert_not_called()
        host.cleanup.assert_not_called()
        self.assertEqual(host.last_use, 1)


class EvidenceStdioTests(unittest.IsolatedAsyncioTestCase):
    async def test_vm_stdio_with_simulated_guest_and_controller_frame_archive(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            vm_id, service_id = str(uuid.uuid4()), str(uuid.uuid4())
            desktop = SimulatedDesktop(root / 'guest')
            controller = Controller.__new__(Controller)
            controller.config = {'vm_id': vm_id}
            controller.directory = root / 'controller'
            supported = [False]
            calls = []

            class Handler(BaseHTTPRequestHandler):
                def log_message(self, *args):
                    pass

                def reply(self, body):
                    raw = json.dumps(body).encode()
                    self.send_response(200)
                    self.send_header('Content-Length', str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)

                def do_GET(self):
                    runtime = 'ga-windows-independent'
                    proto = pixel_window.PROTOCOL if supported[0] else None
                    self.reply({'vm_id': vm_id, 'service_id': service_id, 'runtime_kind': runtime,
                                'connected': True, 'pixel_window_protocol': proto, 'guest': {
                                    'vm_id': vm_id, 'model': 'Virtual Machine', 'runtime_kind': runtime,
                                    'pixel_window_protocol': proto, 'paused': True, 'epoch': 0}})

                def do_POST(self):
                    request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                    method = request.get('method')
                    if method in ('system_observe', 'system_act'):
                        calls.append(method)
                        params = request['params']
                        value = desktop.call(method, params)
                        return self.reply(controller.store_frame(value, params['session_id']))
                    self.reply({})

            server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
            self.addCleanup(server.server_close)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.shutdown)
            config = root / 'config.json'
            config.write_text(json.dumps({'vm_id': vm_id, 'service_id': service_id, 'controller_token': 't' * 32,
                'controller_url': f'http://127.0.0.1:{server.server_port}', 'lease_root': str(root / 'locks'),
                'records_root': str(root / 'records')}), encoding='utf-8')
            process = StdioServerParameters(command=sys.executable, args=[
                '-B', '-X', 'utf8', str(ROOT / 'server/server.py'), '--config', str(config)])
            async with stdio_client(process) as (reader, writer), ClientSession(reader, writer) as client:
                await client.initialize()
                spec = next(t for t in (await client.list_tools()).tools if t.name == 'ga_act')
                self.assertIn('evidence_window', spec.model_dump(by_alias=True)['inputSchema']['properties'])
                observation = await client.call_tool('ga_observe', {})
                frame = json.loads(observation.content[0].text)['frame']
                args = {'frame_id': frame['frame_id'], 'actions': [ACTION], 'evidence_window': BOX}
                denied = await client.call_tool('ga_act', args)
                self.assertTrue(denied.is_error)
                self.assertIn('未发送输入', denied.content[0].text)
                self.assertEqual(calls, ['system_observe'])
                supported[0] = True
                result = await client.call_tool('ga_act', args)
                self.assertFalse(result.is_error, result.content[0].text)
                self.assertEqual([b.type for b in result.content], ['text', 'image', 'image'])
                value = json.loads(result.content[0].text)
                self.assertNotEqual(frame['frame_id'], value['frame']['frame_id'])
                self.assertNotIn('frame_id', value['pixel_observation']['historical'])
                self.assertGreater(value['pixel_observation']['latest_sample_after_input_ms'],
                                   value['pixel_observation']['historical']['after_input_ms'])
                for part, size, pixel in zip(result.content[1:], [(40, 30), SIZE], [(255, 0, 0), (0, 0, 255)]):
                    with Image.open(io.BytesIO(base64.b64decode(part.data))) as image:
                        self.assertEqual(image.size, size)
                        self.assertEqual(image.getpixel((size[0] // 2, size[1] // 2)), pixel)
                for filename in (next(root.glob('records/*/session.json')),
                                 next(controller.directory.rglob('historical_pixels.png')).with_name('result.json')):
                    self.assertNotIn('history_png_base64', filename.read_text(encoding='utf-8'))
                self.assertEqual(calls, ['system_observe', 'system_act'])
