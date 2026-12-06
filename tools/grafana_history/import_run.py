"""将一次已结束的 DSH 推理实验原子导入 PostgreSQL。"""

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from workbench.selfhosted import get_snapshot


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def instant(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc)


def import_run(db, args):
    folder = args.run.resolve()
    rid = folder.name
    meta = read(folder / "run.json")
    result = read(folder / "result.json")
    score = read(args.score) if args.score else {}
    if score.get("run") and Path(score["run"]).name != rid:
        raise ValueError("评分记录与实验目录不匹配")
    start = meta["started_at"]
    finish = result["finished_at"]
    events = [
        json.loads(line)
        for line in (folder / "infra.jsonl").read_text(encoding="utf8").splitlines()
        if line.strip()
    ]
    requests = sorted(
        (e for e in events if e["event"] == "request"), key=lambda e: e["ts"]
    )
    samples = sorted(
        (e for e in events if e["event"] == "sample"), key=lambda e: e["ts"]
    )
    db.execute((Path(__file__).with_name("schema.sql")).read_text(encoding="utf8"))
    db.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (rid,))
    db.execute("DELETE FROM ga_run WHERE id=%s", (rid,))
    db.execute(
        "INSERT INTO ga_run VALUES (%s,%s,%s,%s,%s,%s,to_timestamp(%s),to_timestamp(%s),%s,%s,%s,%s,%s,%s,%s)",
        (
            rid,
            score.get("task"),
            meta["deployment"]["host"],
            meta["model"],
            args.tp,
            args.variant,
            start,
            finish,
            score.get("score"),
            args.trace,
            args.copies,
            args.concurrency,
            args.speed,
            args.cache,
            args.hardware,
        ),
    )
    for seq, r in enumerate(requests, 1):
        db.execute(
            "INSERT INTO ga_request(run_id,seq,id,at,purpose,marks,usage,status) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                rid,
                seq,
                r["id"],
                instant(r["ts"]),
                r.get("purpose"),
                Jsonb(r.get("marks", {})),
                Jsonb(r.get("usage", {})),
                r.get("status"),
            ),
        )
    series = {}
    intervals = []
    previous = None
    with db.cursor().copy("COPY ga_point (run_id,at,series,value) FROM STDIN") as copy:
        for e in samples:
            p = folder / e["file"]
            if p.resolve().parent != folder:
                raise ValueError("无效的采样路径")
            values = get_snapshot(p)
            device = p.name.startswith("device-")
            engine = {}
            for (name, labels, bucket), v in values.items():
                tags = dict(labels)
                if device and args.die and tags.get("id") not in args.die:
                    continue
                key = (name, labels, bucket)
                if key not in series:
                    series[key] = len(series) + 1
                copy.write_row((rid, instant(e["ts"]), series[key], v))
                if (
                    not device
                    and name.startswith("vllm:")
                    and name.endswith(("_sum", "_count"))
                ):
                    engine.setdefault(name, []).append(v)
            if device:
                continue
            counters = {k: v[0] for k, v in engine.items() if len(v) == 1}
            if previous is not None:
                changes = {
                    k: v - previous[k] for k, v in counters.items() if k in previous
                }
                count = changes.get("vllm:request_generation_tokens_count", 0)
                if count:
                    intervals.append((int(count), changes))
            previous = counters
    with db.cursor().copy("COPY ga_series FROM STDIN") as copy:
        for (name, labels, bucket), sid in series.items():
            tags = dict(labels)
            if bucket is not None:
                tags["le"] = str(bucket)
            copy.write_row((rid, sid, name, json.dumps(tags)))
    # 专用实例：逐窗口核对完成数与输出 token。并发完成的窗口只保留服务统计。
    completed = sorted(
        requests, key=lambda r: r["ts"] + r.get("marks", {}).get("end", 0)
    )
    if (
        args.dedicated
        and all(n > 0 for n, _ in intervals)
        and sum(n for n, _ in intervals) == len(completed)
    ):
        offset = 0
        for n, changes in intervals:
            group = completed[offset : offset + n]
            offset += n
            if n != 1:
                continue
            r = group[0]
            tokens = r.get("usage", {}).get("outputTokens")
            if tokens != changes.get("vllm:request_generation_tokens_sum"):
                continue

            def duration(stage):
                key = "vllm:request_" + stage + "_time_seconds"
                if (
                    changes.get(key + "_count") == 1
                    and changes.get(key + "_sum", -1) >= 0
                ):
                    return changes[key + "_sum"]

            db.execute(
                "UPDATE ga_request SET decode_s=%s,prefill_s=%s WHERE run_id=%s AND id=%s",
                (duration("decode"), duration("prefill"), rid, r["id"]),
            )
    print(
        f"{rid}: {len(requests)} requests, {len(samples)} snapshots, {len(series)} series"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--score", type=Path)
    for key in ("variant", "hardware", "trace", "cache"):
        parser.add_argument("--" + key)
    for key in ("tp", "concurrency", "copies"):
        parser.add_argument("--" + key, type=int)
    parser.add_argument("--speed", type=float)
    parser.add_argument("--die", action="append")
    parser.add_argument(
        "--dedicated",
        action="store_true",
        help="实验独占服务，可按完成序列关联服务端耗时",
    )
    with psycopg.connect(os.environ.get("GA_HISTORY_DSN", "")) as db:
        import_run(db, parser.parse_args())


if __name__ == "__main__":
    main()
