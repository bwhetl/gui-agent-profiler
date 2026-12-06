import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import zstandard

from workbench.timeline_summary import activity_windows, summarize
from workbench.timeline_data import meaningful_run
from workbench import timeline_sessions


class ActivityTests(unittest.TestCase):
    def test_dsh_failure_envelope_keeps_receipt_without_archived_frame(self):
        arguments = json.dumps({'actions': [{'action': 'type_text', 'text': 'private input'}]})
        result = {'error': {'message': '无法输入 private input，token=private-token'},
                  'receipts': [{'action': 'type_text', 'input_sent': True, 'submitted_events': 3}]}
        message = {'isError': True, 'content': [{'type': 'text', 'text':
                   'Error: ' + json.dumps(result) + '\n[image unavailable: image/png; archived separately]'}]}
        detail = timeline_sessions.ga_call_detail({'arguments': arguments}, message, 'ga_act')
        self.assertEqual(detail['status'], 'failed')
        self.assertEqual(detail['requested_actions'], ['type_text'])
        self.assertEqual(detail['stop_reason'], '无法输入 [已省略]，token=[认证已省略]')
        self.assertTrue(detail['input_sent'])
        self.assertEqual(detail['actions'][0]['提交事件'], 3)
        self.assertIsNone(detail['after'])

    def test_dsh_failure_without_diagnostic_does_not_infer_input_state(self):
        detail = timeline_sessions.ga_call_detail({'arguments': {}}, {'isError': True}, 'ga_act')
        self.assertIsNone(detail['stop_reason'])
        self.assertIsNone(detail['input_sent'])

    def test_idle_is_not_runtime(self):
        rows = [dict(lane='回合', start=10, end=20), dict(lane='回合', start=1000, end=1010),
                dict(lane='GA 工具', start=12, end=15)]
        value = activity_windows(rows)
        self.assertEqual(value['active_seconds'], 20)
        self.assertEqual(value['idle_seconds'], 980)
        self.assertEqual(value['segments'][1]['offset'], 10)
        self.assertEqual(summarize(rows), {'运行中未细分':17, '工具执行':3})

    def test_overlapping_turns_and_missing_boundaries(self):
        rows = [dict(lane='回合', start=1, end=10), dict(lane='回合', start=5, end=20)]
        self.assertEqual(activity_windows(rows)['active_seconds'], 19)
        self.assertFalse(activity_windows([dict(lane='GA 工具',start=1,end=10)])['available'])

    def test_compaction_keeps_events_outside_completed_turns(self):
        rows = [dict(lane='回合', start=10, end=20), dict(lane='回合', start=40, end=50),
                dict(lane='HTTP 往返', start=5, end=7), dict(lane='模型调用', start=25, end=28),
                dict(lane='GA 工具', start=54, end=58), dict(lane='Token', start=60, end=60)]
        value = activity_windows(rows)
        self.assertEqual(value['active_seconds'], 29)
        self.assertEqual(value['idle_seconds'], 26)
        self.assertEqual([(s['start'], s['end'], s['offset']) for s in value['segments']],
                         [(5, 7, 0), (10, 20, 2), (25, 28, 12), (40, 50, 15), (54, 58, 25), (60, 60, 29)])
        self.assertEqual(summarize(rows), {'运行中未细分': 20})

    def test_status_only_is_hidden(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder)/'session.json'
            file.write_text(json.dumps({'steps':[{'tool':'ga_status','result':{}}]}))
            self.assertFalse(meaningful_run(file))
            file.write_text(json.dumps({'steps':[{'tool':'ga_observe','result':{'frame':{'frame_id':'a'}}}]}))
            self.assertTrue(meaningful_run(file))

    def test_dsh_concatenated_frames_and_real_call_identity(self):
        rows = [dict(type='turn/start',time=10000,data={'turn':1}),
                dict(type='step/start',time=11000,data={'turn':1,'step':1}),
                dict(type='assistant/message',time=14000,data={'turn':1,'step':1}),
                dict(type='tool/call',time=14000,data={'turn':1,'callId':'x','name':'mcp__ga__ga_act'}),
                dict(type='tool/result',time=15000,data={'message':{'toolCallId':'x'}}),
                dict(type='turn/end',time=16000,data={'turn':1})]
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)/'project/session-test/session.v4.jsonl.zstd'
            p.parent.mkdir(parents=True)
            p.write_bytes(b''.join(zstandard.ZstdCompressor().compress((json.dumps(r)+'\n').encode()) for r in rows))
            with patch.object(timeline_sessions,'session_root',return_value=Path(folder)):
                self.assertEqual(len(timeline_sessions.catalog()),1)
                self.assertFalse(timeline_sessions.has_ga([dict(type='tool/call',data={'name':'mcp__ga__ga_status'})]))
                _, events=timeline_sessions.events('session-test')
                self.assertEqual([e['end']-e['start'] for e in events if e['lane']=='GA 工具'],[1])
                self.assertEqual([e['end']-e['start'] for e in events if e['lane']=='模型调用'],[3])
