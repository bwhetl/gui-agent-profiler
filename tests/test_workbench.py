"""工作台的证据关联、反馈落盘和访问边界；不操作 VM。"""
import base64
from http.server import ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest

from PIL import Image
import requests

from workbench.app import make_handler
from workbench.store import Store, save_json


class WorkbenchCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = Store(self.root / 'runs', self.root / 'feedback')
        self.run = self.root / 'runs' / 'test_run'
        self.frame = 'a' * 32
        self.raw = {'runtime_kind': 'ga-windows-independent', 'status': 'running', 'started_unix': 100,
            'steps': [
                {'tool': 'ga_status', 'arguments': {}, 'result': {}},
                {'tool': 'ga_observe', 'arguments': {}, 'result': {'frame': {'frame_id': self.frame, 'size': [800, 600]}}},
                {'tool': 'ga_act', 'arguments': {'actions': [{'action': 'press_key', 'key': 'Enter'}]},
                 'result': {'error': '截图暂未返回', 'receipts': [{'input_sent': True, 'submitted_events': 2}]}},
            ]}
        save_json(self.run / 'session.json', self.raw)
        folder = self.run / 'frames' / self.frame
        folder.mkdir(parents=True)
        Image.new('RGB', (800, 600), 'white').save(folder / 'screenshot.png')

    def test_missing_after_keeps_before_and_error(self):
        result = self.store.session('test_run')
        self.assertEqual(len(result['steps']), 2)
        step = result['steps'][1]
        self.assertEqual(step['before'], self.frame)
        self.assertIsNone(step['after'])
        self.assertTrue(step['input_sent'])
        self.assertEqual(step['error'], '截图暂未返回')
        self.assertEqual(step['descriptions'], ['按键 Enter'])

    def test_image_scope_and_incremental_record(self):
        with self.assertRaises(ValueError):
            self.store.image_path('../other', self.frame)
        with self.assertRaises(FileNotFoundError):
            self.store.image_path('test_run', 'b' * 32)
        first = self.store.session('test_run')['revision']
        self.raw['status'] = 'closed'
        self.raw['steps'][2]['arguments']['actions'].append(
            {'action': 'type_text', 'text': 'http://127.0.0.1/#token=secret_token'})
        save_json(self.run / 'session.json', self.raw)
        self.assertNotEqual(first, self.store.session('test_run')['revision'])
        self.assertEqual(self.store.session('test_run')['status'], 'closed')
        public = json.dumps(self.store.session('test_run'), ensure_ascii=False)
        self.assertNotIn('secret_token', public)
        self.assertIn('认证已省略', public)

    def test_running_status_follows_current_vm_lease_without_new_frames(self):
        vm_id, session_id = 'a' * 32, 'b' * 32
        lease = self.root / 'vm.owner.json'
        self.store.vm_leases[vm_id] = lease
        self.raw.update(vm_id=vm_id, session_id=session_id, steps=[])
        save_json(self.run / 'session.json', self.raw)
        save_json(lease, {'pid': os.getpid(), 'since': time.time(), 'owner': session_id})
        row = self.store.sessions()[0]
        self.assertEqual((row['status'], row['frames']), ('running', 0))
        self.assertEqual(self.store.session('test_run')['status'], 'running')

        save_json(lease, {'pid': os.getpid(), 'since': time.time(), 'owner': 'new-owner'})
        row_after = self.store.sessions()[0]
        self.assertEqual(row_after['status'], 'interrupted')
        self.assertEqual(row_after['revision'], row['revision'])
        lease.unlink()
        self.assertEqual(self.store.session('test_run')['status'], 'interrupted')

    def test_error_before_first_screenshot_reports_start_failure(self):
        self.raw.update(status='created', steps=[{'tool': 'ga_status', 'result': {'error': 'gui_not_interactive'}}])
        save_json(self.run / 'session.json', self.raw)
        row = self.store.sessions()[0]
        self.assertEqual((row['status'], row['frames'], row['errors']), ('start_failed', 0, 1))
        detail = self.store.session('test_run')
        self.assertEqual(detail['status'], 'start_failed')
        self.assertEqual(detail['steps'][0]['error'], 'gui_not_interactive')

    def test_share_selection_order_escaping_and_offline_images(self):
        from workbench.share import export_html
        self.raw['steps'][1]['time'] = 1793762732.143
        self.raw['steps'][2]['time'] = 1793762777.086
        save_json(self.run / 'session.json', self.raw)
        html = export_html(self.store, 'test_run', {'title': '<测试>', 'steps': [
            {'id': 2, 'description': '</script><script>alert(1)</script>'}, {'id': 1}]}).decode()
        self.assertIn('&lt;测试&gt;', html)
        self.assertIn('&lt;/script&gt;', html)
        self.assertNotIn('<script>alert(1)', html)
        self.assertLess(html.index('<h2>步骤 1'), html.index('<h2>步骤 2'))
        self.assertIn('2026-11-04T11:25:32.143+08:00', html)
        self.assertIn('data:image/png;base64,', html)
        self.assertNotIn(str(self.root), html)
        self.assertNotIn('test_run', html)
        single = export_html(self.store, 'test_run', {'steps': [{'id': 2}]}).decode()
        self.assertNotIn('<h2>步骤 1', single)
        self.assertIn('未记录图片', single)
        for steps in ([], [{'id': 99}], [{'id': 1}, {'id': 1}], [{'id': '../secret'}]):
            with self.assertRaises(ValueError):
                export_html(self.store, 'test_run', {'steps': steps})

    def feedback_body(self):
        buffer = io.BytesIO()
        Image.new('RGB', (30, 20), 'white').save(buffer, format='PNG')
        return {'capture': 'data:image/png;base64,' + base64.b64encode(buffer.getvalue()).decode(),
                'items': [{'id': 1, 'description': '把这个按钮放大一点', 'scope': 'region'}],
                'context': {'session': 'test_run', 'step': 1, 'url': 'http://secret/#token=abc'},
                'annotations': [{'kind': 'rect', 'item_id': 1, 'points': [[.1, .2], [.4, .5]]}]}

    def test_feedback_survives_reload_and_tracks_validation(self):
        body = self.feedback_body()
        value = self.store.create_feedback(body, 'build-one')
        self.assertNotIn('url', value['context'])
        fresh = Store(self.store.records, self.store.data)
        self.assertEqual(fresh.feedback(value['id'])['annotations'], body['annotations'])
        result = fresh.update_feedback(value['id'], {'status': '待验收', 'message': '已调整',
                                                    'evidence_session': 'test_run', 'build': 'build-two'})
        self.assertEqual(result['history'][0]['evidence_session'], 'test_run')
        self.assertEqual(result['context']['build'], 'build-one')
        self.assertTrue((fresh.feedback_path(value['id']).parent / 'feedback.md').is_file())
        with self.assertRaises(ValueError):
            fresh.update_feedback(value['id'], {'status': 'unknown'})
        body['annotations'][0]['points'][0][0] = 2
        with self.assertRaises(ValueError):
            fresh.create_feedback(body, 'build')

    def test_multiple_comments_keep_number_region_and_document_aligned(self):
        body = self.feedback_body()
        body['items'].append({'id': 2, 'description': '右侧说明太挤', 'scope': 'region'})
        body['annotations'].append({'kind': 'arrow', 'item_id': 2, 'points': [[.6, .6], [.9, .9]]})
        result = self.store.create_feedback(body, 'two-comments')
        folder = self.store.feedback_path(result['id']).parent
        document = (folder / 'feedback.md').read_text(encoding='utf-8')
        for key in (1, 2):
            self.assertIn(f'## 意见 {key}', document)
            self.assertIn(f'(region-{key}.png)', document)
            self.assertTrue((folder / f'region-{key}.png').is_file())
        updated = self.store.update_feedback(result['id'], {'item_id': 1, 'status': '已完成'})
        self.assertEqual(updated['items'][1]['status'], '待处理')
        self.assertEqual(updated['status'], '处理中')
        kept = self.store.update_feedback(result['id'], {'item_id': 1, 'message': '补充说明'})
        self.assertEqual(kept['items'][0]['status'], '已完成')
        body['annotations'][1]['item_id'] = 99
        with self.assertRaises(ValueError):
            self.store.create_feedback(body, 'bad-binding')

    def test_http_requires_token_and_rejects_cross_origin_write(self):
        config = {'token': 'test-token', 'allowed_clients': ['127.0.0.1'], 'allowed_hosts': ['127.0.0.1']}
        server = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(config, self.store))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        session = requests.Session()
        session.trust_env = False
        self.addCleanup(session.close)
        url = f'http://127.0.0.1:{server.server_port}'
        self.assertEqual(session.get(url + '/api/sessions').status_code, 401)
        self.assertEqual(session.get(url + '/api/timing/catalog').status_code, 401)
        page = session.get(url + '/timing')
        self.assertEqual(page.status_code, 200)
        self.assertIn('/timing/app.js', page.text)
        self.assertEqual(session.get(url + '/timing/app.js').status_code, 200)
        session.headers['X-GA-Token'] = config['token']
        from unittest.mock import patch
        with patch('workbench.timeline_data.catalog', return_value=[]):
            self.assertEqual(session.get(url + '/api/timing/catalog').json(), [])
        with patch('workbench.timeline_data.timeline', return_value={'events':[]}):
            self.assertEqual(session.get(url + '/api/timing/timeline?key=vm/test').json(), {'events':[]})

        self.assertEqual(session.get(url + '/api/sessions').json()[0]['id'], 'test_run')
        self.assertEqual(session.post(url + '/api/feedback', json=self.feedback_body(),
                                     headers={'Origin': 'http://other.invalid'}).status_code, 403)
        self.assertEqual(session.get(url + '/api/image/test_run/' + self.frame).status_code, 200)
        shared = session.post(url + '/api/sessions/test_run/share', json={'steps': [{'id': 1}]})
        self.assertEqual(shared.status_code, 200)
        self.assertIn('<h2>步骤 1', shared.text)
        self.assertEqual(session.post(url + '/api/sessions/test_run/share', json={'steps': []}).status_code, 400)

        response = session.post(url + '/api/feedback', json=self.feedback_body())
        self.assertEqual(response.status_code, 201)
        self.assertEqual(session.get(url + '/api/feedback').json()[0]['id'], response.json()['id'])
        key = response.json()['id']
        document = session.get(url + '/api/feedback/' + key + '/feedback.md')
        self.assertIn('画面中的编号', document.text)
        self.assertEqual(document.status_code, 200)
        import zipfile
        archive = session.get(url + '/api/feedback/' + key + '/materials.zip')
        with zipfile.ZipFile(io.BytesIO(archive.content)) as bundle:
            self.assertIn('feedback.md', bundle.namelist())
            self.assertIn('annotated.png', bundle.namelist())
            self.assertIn('region-1.png', bundle.namelist())


    def test_guest_preview_cannot_call_host_live_controls(self):
        guest = '192.0.2.7'

        class GuestPreviewServer(ThreadingHTTPServer):
            def finish_request(self, request, client_address):
                super().finish_request(request, (guest, client_address[1]))

        config = {'token': 'test-token', 'allowed_clients': [guest], 'allowed_hosts': ['127.0.0.1']}
        with GuestPreviewServer(('127.0.0.1', 0), make_handler(config, self.store)) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with requests.Session() as session:
                    session.trust_env = False
                    session.headers['X-GA-Token'] = config['token']
                    url = f'http://127.0.0.1:{server.server_port}'
                    self.assertEqual(session.get(url + '/api/sessions').status_code, 200)
                    for method, path in (
                        ('GET', 'info'), ('GET', 'vm'), ('POST', 'vm'),
                        ('POST', 'ticket'), ('GET', 'display'), ('POST', 'display'),
                    ):
                        with self.subTest(method=method, path=path):
                            response = session.request(method, url + '/api/live/' + path, json={})
                            self.assertEqual(response.status_code, 403)
            finally:
                server.shutdown()


if __name__ == '__main__':
    unittest.main()
