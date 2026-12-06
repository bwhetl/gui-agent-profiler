"""走正式 stdio 入口，VM 控制器只使用回环临时端口和合成 PNG。"""
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
import uuid

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]


class StdioInspectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_host_stdio_unseen_frame_does_not_request_control(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / 'host.json'
            config.write_text(json.dumps({'target': 'host', 'runtime_kind': 'ga-windows-host',
                'records_root': str(root / 'records')}), encoding='utf-8')
            server = StdioServerParameters(command=sys.executable, args=[
                '-B', '-X', 'utf8', str(ROOT / 'host/mcp_server.py'), '--config', str(config)],
                env={'LOCALAPPDATA': str(root)})
            async with stdio_client(server) as (reader, writer), ClientSession(reader, writer) as client:
                await client.initialize()
                tool = next(t for t in (await client.list_tools()).tools if t.name == 'ga_inspect')
                self.assertTrue(tool.annotations.model_dump(by_alias=True)['readOnlyHint'])
                args = {'frame_id': uuid.uuid4().hex, 'box_px': [0, 0, 500, 500]}
                self.assertTrue((await client.call_tool('ga_inspect', args)).is_error)
                run = next((root / 'records').iterdir())
                session = json.loads((run / 'session.json').read_text(encoding='utf-8'))
                self.assertEqual(session['status'], 'created')
                self.assertEqual(len(session['steps']), 1)
                self.assertEqual(session['steps'][0]['tool'], 'ga_inspect')
                self.assertIn('error', session['steps'][0])
                self.assertFalse((run / 'events.jsonl').exists())

    async def test_vm_observe_then_inspect_archived_pixels_after_close(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'source.png'
            picture = Image.new('RGB', (81, 53), '#eeeeee')
            picture.putpixel((40, 26), (12, 34, 56))
            picture.save(source)
            vm_id, service_id, frame_id = str(uuid.uuid4()), str(uuid.uuid4()), uuid.uuid4().hex
            calls = []

            class Controller(BaseHTTPRequestHandler):
                def log_message(self, *args):
                    pass

                def reply(self, body):
                    data = json.dumps(body).encode()
                    self.send_response(200)
                    self.send_header('Content-Length', str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)

                def do_GET(self):
                    calls.append(self.path)
                    runtime = 'ga-windows-independent'
                    self.reply({'vm_id': vm_id, 'service_id': service_id, 'runtime_kind': runtime,
                                'connected': True, 'guest': {'vm_id': vm_id, 'model': 'Virtual Machine',
                                'runtime_kind': runtime, 'paused': True, 'epoch': 1}})

                def do_POST(self):
                    request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                    method = request.get('method', self.path)
                    calls.append(method)
                    if method == 'system_observe':
                        self.reply({'frame': {'image': str(source), 'frame_id': frame_id,
                                   'sha256': hashlib.sha256(source.read_bytes()).hexdigest(), 'vm_id': vm_id,
                                   'size': [81, 53], 'window': None, 'capture_origin': [0, 0],
                                   'monitor': 1, 'captured_unix': 1}})
                    else:
                        self.reply({})

            controller = ThreadingHTTPServer(('127.0.0.1', 0), Controller)
            self.addCleanup(controller.server_close)
            worker = threading.Thread(target=controller.serve_forever, daemon=True)
            worker.start()
            self.addCleanup(controller.shutdown)
            config = root / 'config.json'
            config.write_text(json.dumps({'vm_id': vm_id, 'service_id': service_id,
                'controller_url': f'http://127.0.0.1:{controller.server_port}', 'controller_token': 't' * 48,
                'records_root': str(root / 'records'), 'lease_root': str(root / 'leases')}), encoding='utf-8')
            server = StdioServerParameters(command=sys.executable, args=[
                '-B', '-X', 'utf8', str(ROOT / 'server/server.py'), '--config', str(config)])
            async with stdio_client(server) as (reader, writer), ClientSession(reader, writer) as client:
                await client.initialize()
                tool = next(t for t in (await client.list_tools()).tools if t.name == 'ga_inspect')
                flags = tool.annotations.model_dump(by_alias=True)
                self.assertTrue(flags['readOnlyHint'])
                self.assertFalse(flags['destructiveHint'])
                self.assertFalse(flags['openWorldHint'])
                args = {'frame_id': frame_id, 'box_px': [40, 26, 41, 27]}
                self.assertTrue((await client.call_tool('ga_inspect', args)).is_error)
                self.assertEqual(calls, [])
                observed = await client.call_tool('ga_observe', {})
                self.assertEqual(json.loads(observed.content[0].text)['frame']['frame_id'], frame_id)
                self.assertFalse((await client.call_tool('ga_control', {'action': 'close'})).is_error)
                source.unlink()
                before = list(calls)
                recalled = await client.call_tool('ga_recall',
                    {'app': 'SVG-Edit', 'version': '7.3.8', 'intent': '移动顶点'})
                self.assertFalse(recalled.is_error)
                self.assertEqual(len(json.loads(recalled.content[0].text)['cards']), 1)
                self.assertEqual(calls, before)
                result = await client.call_tool('ga_inspect', args)
                self.assertFalse(result.is_error)
                self.assertEqual(len(result.content), 2)
                meta = json.loads(result.content[0].text)
                self.assertEqual(meta['source_box_px_ltrb'], [40, 26, 41, 27])
                self.assertFalse(meta['actionable'])
                with Image.open(io.BytesIO(base64.b64decode(result.content[1].data))) as crop:
                    self.assertEqual(crop.size, (1, 1))
                    self.assertEqual(crop.getpixel((0, 0)), (12, 34, 56))
                self.assertEqual(calls, before)
                self.assertEqual(calls.count('system_observe'), 1)
                run = next((root / 'records').iterdir())
                session = json.loads((run / 'session.json').read_text(encoding='utf-8'))
                self.assertEqual(session['status'], 'closed')
                archived = dict(session['steps'][-1]['result'])
                self.assertEqual(len(archived.pop('source_sha256')), 64)
                self.assertEqual(archived, meta)
                self.assertNotIn(result.content[1].data, json.dumps(session))
