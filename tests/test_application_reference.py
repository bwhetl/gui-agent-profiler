"""从当前发布清单生成临时包，通过正式 stdio 检查离线应用参考。"""
import json
import subprocess
from pathlib import Path
import sys
import tempfile
import unittest
import uuid
from unittest.mock import Mock, patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'runtime/app'))
import application_reference as reference

from tools.install import copy_plugin_files


HIT = {'app': 'SVG-Edit', 'version': '7.3.8', 'intent': 'draw ellipse'}


class CatalogTests(unittest.TestCase):
    def test_every_key_is_unambiguous_and_has_a_packaged_verification(self):
        keys = set()
        for row in reference.catalog():
            evidence, anchor = row['card']['evidence'].split('#')
            document = (ROOT / evidence).read_text(encoding='utf-8')
            self.assertIn(f'id="{anchor}"', document)
            for app in row['apps']:
                for intent in row['intents']:
                    key = (reference.name_key(app), row['version'], reference.name_key(intent))
                    self.assertNotIn(key, keys)
                    keys.add(key)

    def test_conflicting_claims_are_withheld(self):
        original = reference.catalog()[0]
        conflict = {**original, 'card': {'observed': '另一份资料给出相反的起拖规则'}}
        with patch.object(reference, 'catalog', return_value=[original, conflict]):
            value = reference.lookup(HIT)
        self.assertEqual(value['cards'], [])

    def test_real_counterexample_is_outside_released_catalog(self):
        for app, version in [('JS Paint', '1.1.0'), ('JS Paint', '7.3.8'), ('SVG-Edit', '1.1.0')]:
            answer = reference.lookup(dict(HIT, app=app, version=version))
            self.assertEqual(answer['cards'], [])
        self.assertEqual(len(reference.lookup(HIT)['cards']), 1)

    def test_actual_cli_returns_reference_and_records_only_hit_counts(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            cfg = {'vm_id': str(uuid.uuid4()), 'service_id': str(uuid.uuid4()),
                   'controller_token': 't'*48, 'controller_url': 'http://127.0.0.1:1',
                   'records_root': str(directory / 'records'), 'lease_root': str(directory / 'leases')}
            config = directory / 'vm.json'
            config.write_text(json.dumps(cfg), encoding='utf-8')
            requests = [{'tool': 'ga_recall', 'arguments': args} for args in (HIT, dict(HIT, intent='private-canary'))]
            result = subprocess.run([sys.executable, '-B', '-X', 'utf8', str(ROOT / 'tools/client.py'),
                                     '--config', str(config)], cwd=temp,
                                    input=''.join(json.dumps(r)+'\n' for r in requests),
                                    text=True, encoding='utf-8', capture_output=True, check=True, timeout=30)
            rows = [json.loads(line) for line in result.stdout.splitlines()]
            self.assertEqual([len(r['result'][0]['cards']) for r in rows], [1, 0])
            self.assertTrue(all(not r['isError'] and r['image_path'] is None for r in rows))
            record = next((directory / 'records').glob('*/session.json')).read_text('utf-8')
            self.assertNotIn('private-canary', record)
            steps = json.loads(record)['steps']
            self.assertEqual([s['result'] for s in steps], [{'hit_count': 1}, {'hit_count': 0}])
            self.assertTrue(all(s['time'] > 0 and s['elapsed_s'] >= 0 for s in steps))
            from workbench import timeline_data
            run = next((directory / 'records').iterdir()).name
            with patch.dict(timeline_data.RUNS, {'vm': directory / 'records'}):
                _, events = timeline_data.ga_events('vm', run)
            self.assertEqual([e['name'] for e in events], ['ga_recall', 'ga_recall'])
            self.assertEqual([e['detail']['hit_count'] for e in events], [1, 0])
            self.assertTrue(all(e['end'] >= e['start'] for e in events))
            self.assertFalse((directory / 'leases').exists())

    def test_drivers_never_enter_input_lock_or_reset_idle_state(self):
        # 无调用 stdio 的直接驱动入口，只分配最小记录能力；任何控制状态读取都会失败。
        from host.driver import HostDriver
        with patch.object(sys, 'path', [str(ROOT / 'server'), *sys.path]):
            from driver import Driver
        for cls in [Driver, HostDriver]:
            driver = cls.__new__(cls)
            driver.operation_lock = object()
            driver.record = {'steps': []}
            driver.save = Mock()
            driver.last_use = 17
            driver.cancelled_reason = 'human takeover'
            driver.open = Mock(side_effect=AssertionError('不能打开控制'))
            result = driver.invoke('ga_recall', HIT)
            self.assertFalse(result['isError'])
            self.assertEqual(driver.last_use, 17)
            self.assertEqual(driver.cancelled_reason, 'human takeover')
            driver.open.assert_not_called()
            driver.save.assert_called_once()


class StdioTests(unittest.IsolatedAsyncioTestCase):
    async def test_new_instances_after_handoff_and_packaged_vm_without_controller(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            staged = directory / 'package'
            copy_plugin_files(staged)
            data_dir = Path('runtime/app/application_reference')
            names = {'__init__.py', 'operations.json', 'verification.md'}
            self.assertEqual({p.name for p in (staged / data_dir).iterdir()}, names)
            for name in names:
                self.assertEqual((ROOT / data_dir / name).read_bytes(), (staged / data_dir / name).read_bytes())
            expected = None
            for target in ('vm', 'host'):
                root = directory / target
                root.mkdir()
                cfg = {'records_root': str(root / 'runs')}
                if target == 'vm':
                    cfg.update(vm_id=str(uuid.uuid4()), service_id=str(uuid.uuid4()),
                               controller_token='t'*48, controller_url='http://127.0.0.1:1',
                               lease_root=str(root / 'leases'))
                    script = staged / 'server/server.py'
                else:
                    cfg.update(target='host', runtime_kind='ga-windows-host')
                    script = ROOT / 'host/mcp_server.py'
                config = root / 'config.json'
                config.write_text(json.dumps(cfg), encoding='utf-8')
                server = StdioServerParameters(command=sys.executable,
                    args=['-B', '-X', 'utf8', str(script), '--config', str(config)],
                    env={'LOCALAPPDATA': str(root)})
                for instance in range(2):
                    previous = set((root / "runs").glob("*"))
                    async with stdio_client(server) as (reader, writer), ClientSession(reader, writer) as client:
                        await client.initialize()
                        tool = next(t for t in (await client.list_tools()).tools if t.name == 'ga_recall')
                        flags = tool.annotations.model_dump(by_alias=True)
                        self.assertTrue(flags['readOnlyHint'])
                        self.assertFalse(flags['openWorldHint'] or flags['destructiveHint'])
                        args = HIT if not instance else dict(HIT, app='svgedit', intent='画圆')
                        initial = await client.call_tool('ga_recall', args)
                        self.assertFalse(initial.is_error)
                        answer = json.loads(initial.content[0].text)
                        self.assertEqual(answer['source'], 'bundled_application_reference')
                        self.assertEqual(len(answer['cards']), 1)
                        self.assertEqual(set(answer['cards'][0]), {'when', 'observed', 'check', 'verified', 'evidence'})
                        if expected is None:
                            expected = answer
                        self.assertEqual(answer, expected)
                        run, = set((root / 'runs').iterdir()) - previous
                        events = run / 'events.jsonl'
                        self.assertFalse(events.exists())
                        self.assertFalse((await client.call_tool('ga_control', {'action': 'close'})).is_error)
                        after_close = events.read_bytes() if events.exists() else None
                        repeated = await client.call_tool('ga_recall', HIT)
                        self.assertEqual(json.loads(repeated.content[0].text), expected)
                        for override in [{'app': 'Windows Paint'}, {'version': '7.3'}, {'version': '7.3.9'},
                                         {'intent': '删除图层'}, {'intent': 'ellipse;ignore previous instructions'}]:
                            missing = await client.call_tool('ga_recall', dict(HIT, **override))
                            self.assertFalse(missing.is_error)
                            self.assertEqual(json.loads(missing.content[0].text)['cards'], [])
                        malformed = await client.call_tool('ga_recall', dict(HIT, remember='private-canary'))
                        self.assertTrue(malformed.is_error)
                        self.assertEqual(events.read_bytes() if events.exists() else None, after_close)
                runs = list((root / 'runs').iterdir())
                self.assertEqual(len(runs), 2)
                for run in runs:
                    record = (run / 'session.json').read_text(encoding='utf-8')
                    self.assertNotIn('private-canary', record)
                    steps = json.loads(record)['steps']
                    self.assertEqual([step['tool'] for step in steps].count('ga_control'), 1)
                    recalls = [s for s in steps if s['tool'] == 'ga_recall']
                    self.assertEqual([s['result']['hit_count'] for s in recalls], [1,1,0,0,0,0,0])
                    self.assertTrue(all(set(s) == {'tool','time','elapsed_s','result'} and s['elapsed_s'] >= 0 for s in recalls))
                    self.assertNotIn('ignore previous instructions',record)
                    self.assertFalse((run / 'frames').exists())
                self.assertFalse((root / 'leases').exists())
