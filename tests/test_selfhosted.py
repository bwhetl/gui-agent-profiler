"""验证共享实例差分、引擎关联、异常边界与启动绑定。"""

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from workbench.selfhosted import window_stats
from workbench.selfhosted_steps import extract
from tools.import_selfhosted_traces import import_file

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins/vllm_timing"))
from ga_vllm_timing import observe


class SelfHostedTiming(unittest.TestCase):
    def test_histogram_excludes_old_samples_restarts_and_separate_engines(self):
        with TemporaryDirectory() as directory:
            paths = []
            for i, (start, count) in enumerate([(8, 5), (8, 7), (15, 100), (15, 101)]):
                p = Path(directory) / str(i)
                p.write_text(f"""# TYPE process_start_time_seconds gauge
process_start_time_seconds {start}
# TYPE vllm:test_seconds histogram
vllm:test_seconds_bucket{{le="1",engine="0"}} {count}
vllm:test_seconds_bucket{{le="+Inf",engine="0"}} {count}
vllm:test_seconds_count{{engine="0"}} {count}
vllm:test_seconds_sum{{engine="0"}} {count * 0.5}
""")
                paths.append((1000 * i, p))
            result = window_stats(paths)
            self.assertEqual((result["resets"], result["intervals"]), (1, 2))
            h = result["hist"][0]
            self.assertEqual((h["n"], h["mean"], h["p95"]), (3, 0.5, 1))
            self.assertEqual(window_stats(paths[:1])["hist"], [])

    def test_trace_and_batch_import(self):
        trace = "a" * 32
        headers = {
            "traceparent": "00-" + trace + "-" + "b" * 16 + "-01",
            "tracestate": "ga=dsh-infra",
        }
        output = SimpleNamespace(
            trace_headers=headers,
            events=[],
            prefill_stats=None,
            new_token_ids=[4, 5],
            finish_reason=None,
        )
        e = observe(output, 10.0)
        self.assertEqual(e["tokens"], 2)
        output.trace_headers = {}
        self.assertIsNone(observe(output, 10.0))
        with TemporaryDirectory() as directory:
            d = Path(directory)
            (d / "infra.jsonl").write_text(
                json.dumps({"event": "request", "attempts": [{"trace_id": trace}]})
            )
            s = {
                "traceId": trace,
                "spanId": "ff",
                "name": "llm_request",
                "startTimeUnixNano": "10000000000",
                "endTimeUnixNano": "10500000000",
                "attributes": [
                    {
                        "key": "gen_ai.latency.time_in_model_prefill",
                        "value": {"doubleValue": 0.05},
                    },
                    {"key": "input", "value": {"stringValue": "private"}},
                ],
            }
            payload = {
                "resourceSpans": [
                    {"scopeSpans": [{"spans": [s, dict(s, traceId="c" * 32)]}]}
                ]
            }
            e.update(source="engine-1", seq=4, dropped_total=0)
            source = d / "otel"
            source.write_text(json.dumps(payload) + "\n" + json.dumps(e))
            import_file(d, source)
            import_file(d, source)
            self.assertEqual(
                len((d / "infra-engine.jsonl").read_text().splitlines()), 1
            )
            spans = (d / "infra-server.jsonl").read_text().splitlines()
            self.assertEqual(len(spans), 1)
            self.assertNotIn("private", spans[0])
            self.assertEqual(json.loads(spans[0])["end_ms"], 10500)

    def test_incomplete_step_remains_open(self):
        value = extract(
            [{"type": "step/start", "time": 12, "data": {"turn": 1, "step": 2}}]
        )
        self.assertNotIn("end", value[0])
        self.assertNotIn("message", value[0])
