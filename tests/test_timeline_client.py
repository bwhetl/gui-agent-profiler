import json
import tempfile
import unittest
from pathlib import Path

from workbench.timeline_client import enrich
from workbench.timeline_data import event
from workbench.timeline_summary import summarize


class ClientTimingTests(unittest.TestCase):
    def test_nested_requests_not_double_counted_and_idle_excluded(self):
        with tempfile.TemporaryDirectory() as folder:
            rows = []
            for rid, purpose, offsets in [('main','agent', [('start',0),('request_sent',3000),('response_headers',5000),('first_output',6000),('body_end',9000),('end',10000)]),
                                          ('child','image_summary',[('start',1000),('end',2000)])]:
                for phase, ms in offsets:
                    rows.append(dict(version=1, run_id='run', request_id=rid, session_id='session-test', purpose=purpose,
                                     parent_request_id='main' if rid=='child' else None, phase=phase, wall_ms=100000+ms, elapsed_ms=ms))
            rows.append(dict(rows[0], session_id='other', request_id='unrelated'))
            p=Path(folder)/'log.jsonl'
            p.write_text('\n'.join(map(json.dumps,rows))+'\n{"partial":',encoding='utf-8')
            events=enrich('session-test',[event('回合','turn',99,111),event('模型调用','step',99,111)],Path(folder))
            summary=summarize(events)
            self.assertAlmostEqual(sum(summary.values()),12)
            self.assertEqual(summary['请求准备'],3)
            self.assertEqual(summary['等待响应头'],2)
            self.assertEqual(summary['步骤衔接'],2)
            self.assertNotIn('跨类并行',summary)
            self.assertEqual(len([r for r in events if r['lane']=='图片摘要']),1)
            self.assertFalse(any(r['detail'].get('request_id')=='unrelated' for r in events))

    def test_missing_end_is_not_completed(self):
        with tempfile.TemporaryDirectory() as folder:
            rows=[dict(version=1,run_id='run',request_id='req',session_id='s',purpose='agent',phase=phase,wall_ms=10000+ms,elapsed_ms=ms)
                  for phase,ms in [('start',0),('request_sent',100),('response_headers',400)]]
            (Path(folder)/'log.jsonl').write_text('\n'.join(map(json.dumps,rows)),encoding='utf-8')
            result=enrich('s',[],Path(folder))
            self.assertFalse(result[0]['detail']['end_known'])
            self.assertEqual(result[0]['detail']['outcome'],'结束未记录')
            self.assertAlmostEqual(result[0]['end']-result[0]['start'],.4)

    def test_background_summary_is_separate(self):
        with tempfile.TemporaryDirectory() as folder:
            rows=[dict(version=1,run_id='run',request_id='bg',session_id='s',purpose='image_summary',parent_request_id='main',background=True,phase=phase,wall_ms=10000+ms,elapsed_ms=ms)
                  for phase,ms in [('start',0),('end',1000)]]
            (Path(folder)/'bg.jsonl').write_text('\n'.join(map(json.dumps,rows)),encoding='utf-8')
            result=enrich('s',[],Path(folder))
            self.assertEqual(result[0]['lane'],'提前图片摘要')
            self.assertTrue(result[0]['detail']['background'])
            self.assertTrue(result[0]['detail']['summary_ignore'])
