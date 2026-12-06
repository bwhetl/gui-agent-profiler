"""从 OpenTelemetry Collector 的 file exporter 导入已关联的 vLLM 请求追踪。"""

import argparse
import json
import math
from pathlib import Path
import sys
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from workbench.selfhosted import folder, json_lines


def import_file(run, source):
    ids = {
        a["trace_id"]
        for r in json_lines(run / "infra.jsonl")
        for a in r.get("attempts", [])
        if "trace_id" in a
    }
    target = run / "infra-server.jsonl"
    spans = {(s["trace_id"], s["span_id"]): s for s in json_lines(target)}
    engine_path = run / "infra-engine.jsonl"
    engine = {(e["source"], e["seq"]): e for e in json_lines(engine_path)}
    for payload in json_lines(source):
        if payload.get("type") == "ga.engine.output":
            if payload.get("trace_id") in ids:
                entry = {
                    k: payload[k]
                    for k in (
                        "trace_id",
                        "source",
                        "seq",
                        "ts",
                        "tokens",
                        "finished",
                        "events",
                        "prefill",
                        "dropped_total",
                    )
                }
                engine[(entry["source"], entry["seq"])] = entry
            continue
        for resource in payload.get("resourceSpans", []):
            for scope in resource.get("scopeSpans", []):
                for s in scope.get("spans", []):
                    tid = s.get("traceId", "").lower()
                    if tid not in ids:
                        continue
                    start, end = int(s["startTimeUnixNano"]), int(s["endTimeUnixNano"])
                    if end < start:
                        continue
                    attrs = {}
                    for a in s.get("attributes", []):
                        if not a["key"].startswith(
                            ("gen_ai.latency.", "gen_ai.usage.")
                        ):
                            continue
                        val = a["value"]
                        try:
                            n = float(val.get("doubleValue", val.get("intValue")))
                        except (TypeError, ValueError):
                            continue
                        if math.isfinite(n):
                            attrs[a["key"]] = n
                    span_id = s["spanId"]
                    spans[(tid, span_id)] = {
                        "trace_id": tid,
                        "span_id": span_id,
                        "parent": s.get("parentSpanId"),
                        "name": str(s.get("name", ""))[:150],
                        "start_ms": start / 1e6,
                        "end_ms": end / 1e6,
                        "attrs": attrs,
                    }
    tmp = target.with_suffix("." + uuid4().hex)
    tmp.write_text(
        "".join(json.dumps(s) + "\n" for s in spans.values()), encoding="utf8"
    )
    tmp.replace(target)
    if engine:
        tmp = engine_path.with_suffix("." + uuid4().hex)
        tmp.write_text(
            "".join(json.dumps(e) + "\n" for e in engine.values()), encoding="utf8"
        )
        tmp.replace(engine_path)
    return {"服务 span": len(spans), "引擎输出": len(engine)}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("run", help="工作台中的运行编号")
    p.add_argument(
        "export", type=Path, help="Collector 或 GA 引擎插件导出的 JSON Lines 文件"
    )
    args = p.parse_args()
    if not args.export.is_file():
        p.error("追踪文件不存在")
    print("已关联", import_file(folder(args.run), args.export))
