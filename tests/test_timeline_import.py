import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools.import_timeline import export_import, main
from workbench.timeline_import import import_logs, trace_document, load_jsonl


class TimelineImportTests(unittest.TestCase):
    def test_native_ids_overlap_catalog_and_no_raw_text(self):
        rows = [
            dict(event='request', num='private-id', wall=10, route='/responses', bytes=100, body='SECRET'),
            dict(event='stream_end', num='private-id', wall=20),
            dict(event='headers', num='private-id', wall=12),
            dict(event='request', num=90, wall=9, route='/models', bytes=0),
            dict(event='stream_end', num=90, wall=11),
        ]
        tools = [dict(event='call', index='sensitive', wall=15, name='ga_act', arguments={'actions':[{'action':'type_text','text':'PII'}]}), dict(event='result', index='sensitive', wall=22, name='ga_act', content=[{'type':'image','data':'SECRET'}])]
        result = import_logs(rows, tools)
        metrics = result['metrics']
        self.assertEqual(metrics['request_window_s'], 13)
        self.assertEqual(metrics['known_union_s'],13)
        self.assertEqual(metrics['model_complete_union_s'],10)
        self.assertEqual(metrics['ga_known_union_s'],7)
        self.assertEqual(metrics['model_ga_overlap_s'],5)
        self.assertEqual(metrics['counts']['image_blocks'],1)
        text=json.dumps(result)
        for secret in ['SECRET','PII','sensitive','private-id']:
            self.assertNotIn(secret,text)

    def test_route_missing_end_never_extends_to_next_post_or_frame(self):
        rows=[dict(n=9,kind='agent-step',wall=10,bytes=5),dict(n=9,status=200,wall=12),dict(n=9,response_model='SECRET',wall=12.01),dict(n=4,kind='history-summary',wall=20,bytes=6),dict(n=4,status=200,wall=23)]
        events=[dict(event='request',wall=13,tool='map_view',stage='inbox'),dict(event='frame',wall=19,file='C:/secret/title.png')]
        result=import_logs(rows,events)
        self.assertEqual(result['metrics']['known_union_s'],5)
        self.assertEqual(result['metrics']['unattributed_s'],8)
        self.assertIsNone(result['metrics']['ga_known_union_s'])
        self.assertIsNone(result['requests'][0]['stream_end'])
        self.assertEqual(result['metrics']['first_summary'],dict(post=2,after_agent_steps=1))
        self.assertTrue(all(e['start']==e['end'] for e in result['timeline']['events'] if e['lane']=='GA 工具'))
        trace=trace_document(result)
        self.assertTrue(any(e.get('ph')=='i' and e.get('cat')=='响应流' for e in trace['traceEvents']))
        self.assertNotIn('secret',json.dumps(result))

    def test_duplicate_ids_missing_ids_and_inverted_end_are_unknown(self):
        rows=[dict(event='request',num=4,wall=1),dict(event='request',num=4,wall=2),dict(event='headers',num=4,wall=3),dict(event='stream_end',num=4,wall=4),dict(event='request',wall=5),dict(event='stream_end',wall=6),dict(event='request',num=7,wall=8),dict(event='headers',num=7,wall=10),dict(event='stream_end',num=7,wall=9)]
        result=import_logs(rows,[])
        self.assertEqual(result['metrics']['known_union_s'],2)
        self.assertIsNone(result['requests'][0]['headers'])
        self.assertIsNone(result['requests'][1]['stream_end'])
        self.assertIsNone(result['requests'][2]['stream_end'])
        self.assertIsNone(result['requests'][3]['stream_end'])
        self.assertEqual(result['metrics']['warnings']['inverted_end'],1)

    def test_duplicate_headers_and_conflicting_tool_names(self):
        rows=[dict(event='request',num=1,wall=1,route='/responses'),dict(event='headers',num=1,wall=2),dict(event='headers',num=1,wall=3)]
        tools=[dict(event='call',index=1,wall=1,name='ga_act'),dict(event='result',index=1,wall=3,name='ga_observe')]
        result=import_logs(rows,tools)
        self.assertEqual(result['metrics']['known_union_s'],0)
        self.assertIsNone(result['requests'][0]['headers'])
        self.assertEqual(result['metrics']['warnings']['conflicting_tool_name'],1)

    def test_empty_orphans_unknown_time_and_bad_fields(self):
        result=import_logs([],[])
        self.assertEqual(result['timeline']['events'],[])
        self.assertIsNone(result['metrics']['request_window_s'])
        self.assertEqual(len(trace_document(result)['traceEvents']),8)
        result=import_logs([dict(event='headers',num=4,wall=2)],[])
        self.assertTrue(any(e['name']=='孤立响应头' for e in result['timeline']['events']))
        result=import_logs([dict(event='request',num=4,wall=float('nan'))],[])
        self.assertEqual(result['metrics']['unlocated'],1)
        result=import_logs([dict(event=[],kind={},wall=1)],[])
        self.assertEqual(result['metrics']['schema'],'empty')
        result=import_logs([dict(n=1,kind='agent-step',time='2026-11-07T01:02:03')],[])
        self.assertEqual(result['metrics']['unlocated'],1)

    def test_file_limit_parse_negative_and_cli_no_open(self):
        with tempfile.TemporaryDirectory() as folder:
            base=Path(folder); a=base/'a.jsonl'; b=base/'b.jsonl'; output=base/'agent.html'
            a.write_text('[]\n',encoding='utf-8');b.write_text('',encoding='utf-8')
            with self.assertRaises(ValueError):load_jsonl(a)
            a.write_text('not-json\n',encoding='utf-8')
            with self.assertRaises(ValueError):load_jsonl(a)
            a.write_text('{}\n',encoding='utf-8')
            with patch('workbench.timeline_import.MAX_FILE_BYTES',2), self.assertRaises(ValueError):load_jsonl(a)
            with patch('webbrowser.open') as opened:
                self.assertEqual(main([str(a),str(b),'--output',str(output),'--no-open']),0)
                opened.assert_not_called()
            text=output.read_text(encoding='utf-8')
            self.assertIn("connect-src 'none'",text)
            self.assertNotIn('src="/app.js"',text)
            self.assertTrue(output.with_suffix('.trace.json').exists())
            self.assertNotIn(str(base),text)
            with self.assertRaises(ValueError):export_import(a,a,output)

    def test_verified_reopen_restore_and_dispatch_are_separate_milestones(self):
        events=[dict(event='native_open',wall=1,name='private.svg'),dict(event='frame',wall=2,stage='dispatch'),dict(event='restore_saved',wall=3,name='private.svg'),dict(event='verified_reopen',wall=4,name='private.svg',sha256='secret')]
        result=import_logs([],events)
        names=[e['name'] for e in result['timeline']['events']]
        self.assertIn('初始工作文件打开',names)
        self.assertIn('已验证重开（fixture记录）',names)
        self.assertIn('已保存版本恢复',names)
        self.assertIn('进入 dispatch 阶段',names)
        self.assertNotIn('private.svg',json.dumps(result))

    def test_manual_selection_opens_only_generated_file(self):
        with tempfile.TemporaryDirectory() as folder:
            base=Path(folder);a=base/'a.jsonl';b=base/'b.jsonl';output=base/'agent.html'
            a.write_text('',encoding='utf-8');b.write_text('',encoding='utf-8')
            with patch('tools.import_timeline.choose_files',return_value=([str(a),str(b)],str(output))) as chooser,patch('webbrowser.open') as opened:
                self.assertEqual(main([]),0)
                chooser.assert_called_once_with([],None)
                opened.assert_called_once_with(output.resolve().as_uri())
            with patch('tools.import_timeline.choose_files',return_value=None),patch('webbrowser.open') as opened:
                self.assertEqual(main([]),0)
                opened.assert_not_called()

    def test_existing_sidecar_directory_conflict_and_staging_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            base=Path(folder);a=base/'a.jsonl';b=base/'b.jsonl';output=base/'agent.html'
            a.write_text('{}\n',encoding='utf-8');b.write_text('',encoding='utf-8')
            side=output.with_suffix('.trace.json');side.write_text('old',encoding='utf-8')
            with self.assertRaises(ValueError):export_import(a,b,output)
            self.assertFalse(output.exists())
            side.unlink();side.mkdir()
            with self.assertRaises(ValueError):export_import(a,b,output,overwrite=True)
            side.rmdir();side.write_text('old',encoding='utf-8');output.write_text('old-html',encoding='utf-8')
            original=Path.write_text
            def fail_requests(path,text,**kw):
                if path.name=='2':raise OSError('simulated disk error')
                return original(path,text,**kw)
            with patch.object(Path,'write_text',fail_requests),self.assertRaises(OSError):export_import(a,b,output,overwrite=True)
            self.assertEqual(output.read_text(encoding='utf-8'),'old-html')
            self.assertEqual(side.read_text(encoding='utf-8'),'old')
            manifest=export_import(a,b,output,overwrite=True)
            import hashlib
            self.assertEqual(manifest['outputs'][0]['sha256'],hashlib.sha256(output.read_bytes()).hexdigest())


if __name__=='__main__':unittest.main()
