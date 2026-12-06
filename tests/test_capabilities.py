"""能力事实：真实 host stdio、封闭 VM 协议与桌面生命周期隔离。"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
import uuid
import winreg

import requests
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'server'))
sys.path.insert(0, str(ROOT / 'runtime/app'))
import capabilities
from driver import Driver
from host.driver import HostDriver
from plugin_controller import Controller, handler
from plugin_guest import Guest
from vm_transport import Peer, RemoteError


class FakeFacts:
    def __init__(self, association=None, registry_error=2, binary_error=2, truncated=False):
        self.values = association or {}
        self.registry_error, self.binary_error, self.truncated = registry_error, binary_error, truncated
        self.reads = []

    def context(self):
        self.reads.append('context')
        return {'windows_session_id': 12, 'active_console_session_id': 3,
            'interactive_user_relation': 'unknown'}

    def association(self, extension, kind, scope):
        self.reads.append((extension, kind, scope))
        return self.values.get(kind, (None, 0x80070483))

    def app_path(self, name, hive, view):
        self.reads.append((name, hive, view))
        return None, self.registry_error

    def directories(self):
        return [r'C:\bounded'], self.truncated

    def binary(self, path):
        self.reads.append('binary')
        return None, self.binary_error


class FactsTests(unittest.TestCase):
    def test_validation_before_reads_and_rejects_scripts_paths_empty_or_unbounded_queries(self):
        bad = [{}, {'association_scope': 'machine'}, {'extensions': []},
            {'extensions': ['.pptx'], 'script': 'private text'}, {'applications': ['C:\\private\\app.exe']},
            {'applications': ['app.exe /open']}, {'applications': ['*.exe']},
            {'extensions': ['.txt\n']}, {'extensions': ['.txt'] * 17}, {'target': 'host'},
            {'extensions': '.pptx'}, {'applications': ['app.exe'], 'association_scope': 'other'}]
        for arguments in bad:
            api = FakeFacts()
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                capabilities.collect(arguments, target='host', api=api)
            self.assertEqual(api.reads, [])

    def test_unknown_not_found_packaged_and_scope_are_distinct(self):
        api = FakeFacts(association={20: ('AppXExample', 0)})
        result = capabilities.collect({'extensions': ['.txt'], 'association_scope': 'machine'}, target='host', api=api)
        fact = result['facts'][0]
        self.assertEqual(fact['status'], 'association_found')
        self.assertIsNone(fact['open_executable'])
        self.assertEqual(fact['scope'], 'machine')
        self.assertEqual(result['execution_context']['interactive_user_relation'], 'unknown')
        self.assertEqual([read[0] for read in api.reads if isinstance(read, tuple)], ['.txt', '.txt'])
        for api, expected in ((FakeFacts(), 'not_found_in_scope'),
                (FakeFacts(registry_error=5), 'unknown'), (FakeFacts(binary_error=193), 'unknown'),
                (FakeFacts(truncated=True), 'unknown')):
            fact = capabilities.collect({'applications': ['missing.exe']}, target='host', api=api)['facts'][0]
            self.assertEqual(fact['status'], expected)
            self.assertFalse(fact['launch_verified'])
        fact = capabilities.collect({'extensions': ['.missing']}, target='vm', api=FakeFacts())['facts'][0]
        self.assertEqual(fact['status'], 'no_association_in_scope')
        fact = capabilities.collect({'extensions': ['.missing']}, target='vm',
            api=FakeFacts(association={20: (None, 0x80070005)}))['facts'][0]
        self.assertEqual(fact['status'], 'unknown')

    def test_only_requested_facts_no_paths_and_no_cross_call_cache(self):
        api = FakeFacts(association={20: ('Type.First', 0), 2: (r'C:\private\viewer.exe', 0)})
        request = {'extensions': ['.pptx', '.PPTX']}
        first = capabilities.collect(request, target='host', api=api)
        self.assertEqual(len(first['facts']), 1)
        self.assertNotIn('private', json.dumps(first))
        api.values[20] = ('Type.Second', 0)
        second = capabilities.collect(request, target='host', api=api)
        self.assertEqual(second['facts'][0]['progid'], 'Type.Second')
        self.assertFalse(second['launch_verified'])

    def test_host_query_and_invalid_query_leave_takeover_lifecycle_unchanged(self):
        driver = HostDriver.__new__(HostDriver)
        driver.operation_lock = threading.RLock()
        driver.record = {'steps': [], 'status': 'paused'}
        driver.save = Mock()
        driver.last_use, driver.cancelled_reason, driver.opened = 10, '人工接管', False
        driver.open, driver.cancel, driver.cleanup, driver.desktop_check = Mock(), Mock(), Mock(), Mock()
        with patch('capabilities.WindowsFacts', return_value=FakeFacts()):
            before = time.time()
            result = driver.invoke('ga_capabilities', {'extensions': ['.pptx']})
            self.assertGreaterEqual(driver.record['steps'][0]['time'], before)
            self.assertGreaterEqual(driver.record['steps'][0]['time'],
                json.loads(result['content'][0]['text'])['observed_unix'])
            with self.assertRaises(ValueError):
                driver.invoke('ga_capabilities', {'script': 'private text'})
        for method in (driver.open, driver.cancel, driver.cleanup, driver.desktop_check):
            method.assert_not_called()
        self.assertEqual((driver.last_use, driver.cancelled_reason, driver.opened), (10, '人工接管', False))
        self.assertEqual(driver.record['status'], 'paused')
        self.assertNotIn('private text', json.dumps(driver.record))

    def test_vm_driver_rejects_host_or_other_vm_result_without_lifecycle_changes(self):
        driver = Driver.__new__(Driver)
        driver.operation_lock = threading.RLock()
        driver.vm_id, driver.service_id = str(uuid.uuid4()), str(uuid.uuid4())
        driver.url, driver.http = 'http://127.0.0.1:1', Mock()
        driver.record, driver.save = {'steps': []}, Mock()
        driver.opened, driver.last_frame = True, {'frame_id': 'old'}
        driver.open, driver.close, driver.status, driver.rpc = Mock(), Mock(), Mock(), Mock()
        response = driver.http.post.return_value
        response.status_code, response.ok = 200, True
        for value in ({'target': 'host'}, {'target': 'vm', 'vm_id': str(uuid.uuid4())}):
            response.json.return_value = {'protocol': 1, 'service_id': driver.service_id,
                'runtime_kind': 'ga-windows-independent', **value}
            with self.assertRaisesRegex(ValueError, '身份'):
                driver.invoke('ga_capabilities', {'extensions': ['.pptx']})
        response.status_code, response.ok = 403, False
        with self.assertRaisesRegex(RuntimeError, '失败'):
            driver.invoke('ga_capabilities', {'extensions': ['.pptx']})
        calls = driver.http.post.call_count
        with self.assertRaises(ValueError):
            driver.invoke('ga_capabilities', {'script': 'must never execute'})
        self.assertEqual(driver.http.post.call_count, calls)
        self.assertTrue(driver.opened)
        self.assertEqual(driver.last_frame, {'frame_id': 'old'})
        for method in (driver.open, driver.close, driver.status, driver.rpc):
            method.assert_not_called()


class StdioTests(unittest.IsolatedAsyncioTestCase):
    def spec(self, config, target):
        return StdioServerParameters(command=sys.executable, args=['-B', '-X', 'utf8',
            str(ROOT / ('host/mcp_server.py' if target == 'host' else 'server/server.py')),
            '--config', str(config)])

    async def test_real_host_win32_stdio_without_desktop_control(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / 'host.json'
            config.write_text(json.dumps({'target': 'host', 'runtime_kind': 'ga-windows-host',
                'records_root': str(root / 'runs')}), encoding='utf-8')
            async with stdio_client(self.spec(config, 'host')) as (reader, writer), ClientSession(reader, writer) as client:
                await client.initialize()
                tools = (await client.list_tools()).tools
                self.assertIn('ga_inspect', [tool.name for tool in tools])
                tool = next(tool for tool in tools if tool.name == 'ga_capabilities')
                flags = tool.annotations.model_dump(by_alias=True)
                self.assertTrue(flags['readOnlyHint'])
                self.assertFalse(flags['destructiveHint'])
                self.assertFalse(flags['openWorldHint'])
                result = await client.call_tool('ga_capabilities', {'extensions': ['.exe', '.rsi20261106_none'],
                    'applications': ['notepad.exe', 'rsi20261106_none.exe']})
                self.assertFalse(result.is_error)
                value = json.loads(result.content[0].text)
                self.assertEqual(value['target'], 'host')
                facts = value['facts']
                # 使用 Windows 自带映射与程序，避免把本机安装 Office 写成测试前提。
                with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, '.exe') as key:
                    expected, _ = winreg.QueryValueEx(key, '')
                self.assertEqual(facts[0]['progid'].casefold(), expected.casefold())
                self.assertEqual(facts[1]['status'], 'no_association_in_scope')
                self.assertEqual(facts[2]['status'], 'executable_resolved')
                self.assertEqual(facts[3]['status'], 'not_found_in_scope')
                self.assertTrue(all(not fact['launch_verified'] for fact in facts))
                self.assertGreater(value['observed_unix'], 0)
                relation = value['execution_context']['interactive_user_relation']
                self.assertIn(relation, ('unknown', 'same_user_verified'))
                if relation == 'same_user_verified':
                    self.assertTrue(value['execution_context']['checks']['target_account_matches_process_token_sid'])
                    self.assertTrue(value['execution_context']['checks']['stable_recheck'])
                self.assertNotIn('C:\\', json.dumps(value))
                self.assertTrue((await client.call_tool('ga_capabilities', {'script': 'private text'})).is_error)
                run = next((root / 'runs').iterdir())
                record = json.loads((run / 'session.json').read_text(encoding='utf-8'))
                self.assertEqual(record['status'], 'created')
                self.assertEqual(len(record['steps']), 2)
                self.assertFalse((run / 'events.jsonl').exists())
                self.assertNotIn('private text', json.dumps(record))

    async def test_closed_vm_stdio_controller_guest_protocol_and_authentication(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        with self.subTest():
            root = Path(directory)
            config = {'vm_id': str(uuid.uuid4()), 'service_id': str(uuid.uuid4()),
                'controller_url': 'http://127.0.0.1:1', 'controller_token': 't' * 48,
                'records_root': str(root / 'runs'), 'lease_root': str(root / 'leases')}
            with patch('plugin_controller.facts', return_value={'pid': 123}):
                controller = Controller(config, root / 'controller')
            identity = {key: config[key] for key in ('vm_id', 'service_id')}
            identity.update(runtime_kind='ga-windows-independent', model='Virtual Machine')
            guest = Guest.__new__(Guest)
            guest.environment = identity
            guest.status = Mock(side_effect=AssertionError('不得读取/改变桌面状态'))
            calls = []
            original_collect = capabilities.collect

            def dispatch(method, arguments):
                calls.append((method, arguments))
                if method not in ('capabilities_identity', 'capabilities_query'):
                    raise AssertionError('超出封闭只读协议')
                with patch('plugin_guest.capabilities.collect', side_effect=lambda args, target:
                        original_collect(args, target=target, api=FakeFacts(association={20: ('VM.Only', 0)}))):
                    return guest._invoke(method, arguments)

            one, two = socket.socketpair()
            controller.peer = Peer(one, lambda *_: (_ for _ in ()).throw(AssertionError('反向请求')))
            remote = Peer(two, dispatch)
            self.addCleanup(controller.peer.close)
            self.addCleanup(remote.close)
            # 已有 GUI 所有权也不应因只读查询被交还、接管或改变。
            controller.session = uuid.uuid4().hex
            controller.lease.acquire(controller.session)
            self.addCleanup(controller.lease.release)
            previous_session = controller.session
            server = ThreadingHTTPServer(('127.0.0.1', 0), handler(controller))
            self.addCleanup(server.server_close)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            self.addCleanup(server.shutdown)
            config['controller_url'] = f'http://127.0.0.1:{server.server_port}'
            path = root / 'vm.json'
            path.write_text(json.dumps(config), encoding='utf-8')
            with requests.Session() as http:
                http.trust_env = False
                url = config['controller_url'] + '/api/capabilities'
                self.assertEqual(http.post(url, json={'extensions': ['.pptx']}, timeout=3).status_code, 403)
                headers = {'Authorization': 'Bearer ' + config['controller_token'], 'Origin': 'https://example.com'}
                self.assertEqual(http.post(url, headers=headers, json={'extensions': ['.pptx']}, timeout=3).status_code, 403)
                headers.pop('Origin')
                self.assertEqual(http.post(url, headers=headers, json={'script': 'x'}, timeout=3).status_code, 409)
            self.assertEqual(calls, [])
            async with stdio_client(self.spec(path, 'vm')) as (reader, writer), ClientSession(reader, writer) as client:
                await client.initialize()
                result = await client.call_tool('ga_capabilities', {'extensions': ['.pptx']})
                self.assertFalse(result.is_error)
                value = json.loads(result.content[0].text)
                self.assertEqual((value['target'], value['vm_id']), ('vm', config['vm_id']))
                self.assertTrue(value['identity_verified'])
                self.assertEqual(value['facts'][0]['progid'], 'VM.Only')
                self.assertEqual([call[0] for call in calls], ['capabilities_identity', 'capabilities_query'])
                self.assertEqual(controller.session, previous_session)
                self.assertIsNotNone(controller.lease.stream)
                guest.status.assert_not_called()
                record = json.loads((next((root / 'runs').iterdir()) / 'session.json').read_text(encoding='utf-8'))
                self.assertEqual(record['status'], 'created')
                self.assertNotIn(config['controller_token'], json.dumps(record))

    async def test_old_controller_stdio_is_explicit_unsupported_never_host_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = []

            class OldController(BaseHTTPRequestHandler):
                def log_message(self, *_):
                    pass

                def do_POST(self):
                    paths.append(self.path)
                    self.send_response(404)
                    self.end_headers()

            server = ThreadingHTTPServer(('127.0.0.1', 0), OldController)
            self.addCleanup(server.server_close)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            self.addCleanup(server.shutdown)
            config = root / 'vm.json'
            config.write_text(json.dumps({'vm_id': str(uuid.uuid4()), 'service_id': str(uuid.uuid4()),
                'controller_url': f'http://127.0.0.1:{server.server_port}', 'controller_token': 't' * 48,
                'records_root': str(root / 'runs'), 'lease_root': str(root / 'leases')}), encoding='utf-8')
            async with stdio_client(self.spec(config, 'vm')) as (reader, writer), ClientSession(reader, writer) as client:
                await client.initialize()
                result = await client.call_tool('ga_capabilities', {'extensions': ['.pptx']})
                self.assertFalse(result.is_error)
                value = json.loads(result.content[0].text)
                self.assertEqual(value['status'], 'unsupported')
                self.assertEqual(value['target'], 'vm')
                self.assertEqual(value['facts'], [])
            self.assertEqual(paths, ['/api/capabilities'])


class ControllerBoundaryTests(unittest.TestCase):
    def test_old_guest_unsupported_and_identity_mismatch_no_query_or_host_reads(self):
        controller = Controller.__new__(Controller)
        controller.rpc_lock = threading.RLock()
        controller.config = {'vm_id': str(uuid.uuid4()), 'service_id': str(uuid.uuid4())}
        controller.guest_rpc = Mock(side_effect=RemoteError('KeyError', "'session_id'"))
        with patch('capabilities.WindowsFacts', side_effect=AssertionError('不能读取宿主能力')):
            value = controller.capabilities({'extensions': ['.pptx']})
            self.assertEqual(value['status'], 'unsupported')
            self.assertFalse(value['identity_verified'])
            self.assertEqual(value['facts'], [])
            controller.guest_rpc.assert_called_once_with('capabilities_identity', timeout=4)
            controller.guest_rpc.side_effect = None
            controller.guest_rpc.return_value = {'vm_id': 'wrong'}
            with self.assertRaisesRegex(ValueError, '身份'):
                controller.capabilities({'extensions': ['.pptx']})
            self.assertEqual(controller.guest_rpc.call_count, 2)

    def test_runtime_errors_disconnect_and_timeout_are_not_unsupported(self):
        controller = Controller.__new__(Controller)
        controller.rpc_lock = threading.RLock()
        controller.config = {'vm_id': str(uuid.uuid4()), 'service_id': str(uuid.uuid4())}
        for error in (RemoteError('RuntimeError', 'runtime failed'),
                RemoteError('KeyError', "'other_field'"), ConnectionError('disconnected'), TimeoutError('timeout')):
            controller.guest_rpc = Mock(side_effect=error)
            with self.subTest(error=type(error).__name__), self.assertRaises(type(error)):
                controller.capabilities({'extensions': ['.pptx']})
            controller.guest_rpc.assert_called_once_with('capabilities_identity', timeout=4)


if __name__ == '__main__':
    unittest.main()
