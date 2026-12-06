"""Self-hosted model serving timelines, vLLM instance window statistics, and trace correlation."""

from collections import defaultdict
from functools import lru_cache
import gzip
import json
import math
import os
from pathlib import Path
import re
from uuid import uuid4

from prometheus_client.parser import text_string_to_metric_families

ROOT = Path(__file__).resolve().parents[1]
LEVELS = json.loads((ROOT / "config/infra_levels.json").read_text(encoding="utf8"))
VALID = {item["id"] for item in LEVELS}


def runs_root():
    env_dir = os.environ.get("GAP_SELFHOSTED_RUNS") or os.environ.get("GA_DSH_RUNS")
    if env_dir:
        return Path(env_dir).resolve()
    return (ROOT / "examples/sample_selfhosted_runs").resolve()


def read(path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf8"))
    except (OSError, ValueError):
        return default


def folder(name):
    if not re.fullmatch(r"[\w.-]{1,140}", name):
        raise FileNotFoundError()
    path = (runs_root() / name).resolve()
    if (
        path.parent != runs_root()
        or (read(path / "run.json", {}) or {}).get("provider") != "self-hosted"
    ):
        raise FileNotFoundError()
    return path


def settings():
    level = read(runs_root() / "infra-settings.json", {}).get("level")
    return {"level": level if level in VALID else "basic", "levels": LEVELS}


def configure(level):
    if level not in VALID:
        raise ValueError("采集档位无效")
    root = runs_root()
    root.mkdir(exist_ok=True, parents=True)
    tmp = root / (".infra-" + uuid4().hex)
    tmp.write_text(json.dumps({"level": level}), encoding="utf8")
    tmp.replace(root / "infra-settings.json")
    return settings()


def run_title(info, directory):
    if info.get("title"):
        return info["title"]
    events = directory / "events.jsonl"
    if events.is_file():
        with events.open("rb") as stream:
            for line in stream.read(32768).splitlines():
                try:
                    event = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                if event.get("tool", "").endswith("__ga_session"):
                    label = event.get("input", {}).get("label")
                    if isinstance(label, str) and label.strip():
                        return label.strip()[:120]
    return info.get("model") or directory.name


def catalog():
    rows = []
    for file in runs_root().glob("*/run.json"):
        info = read(file, {})
        if (
            info.get("provider") == "self-hosted"
            and file.resolve().parent.parent == runs_root()
        ):
            rows.append(
                {
                    "id": file.parent.name,
                    "title": run_title(info, file.parent),
                    "ts": info.get("started_at", 0),
                    "model": info.get("model"),
                    "host": info.get("deployment", {}).get("host"),
                    "level": info.get("level", "legacy"),
                }
            )
    return sorted(rows, key=lambda r: r["ts"], reverse=True)


def json_lines(path):
    if path.is_file():
        with path.open(encoding="utf8") as f:
            for line in f:
                try:
                    yield json.loads(line)
                except ValueError:
                    continue  # 活动记录可能只写入半行


@lru_cache(maxsize=12)
def snapshot(path, mtime, size):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf8") as f:
        families = list(text_string_to_metric_families(f.read()))
    values = {}
    for fam in families:
        for s in fam.samples:
            if s.name.endswith("_created") or not math.isfinite(s.value):
                continue
            labels = tuple(sorted((k, v) for k, v in s.labels.items() if k != "le"))
            if s.name.endswith("_bucket"):
                values[(s.name, labels, float(s.labels["le"]))] = s.value
            else:
                values[(s.name, labels, None)] = s.value
    return values


def get_snapshot(p):
    st = p.stat()
    return snapshot(p, st.st_mtime_ns, st.st_size)


def window_stats(paths):
    # 差分同一标签序列。实例重启、计数回退或序列新增不跨边界累计。
    counters = defaultdict(float)
    gauges = {}
    trend = []
    previous = None
    resets = errors = intervals = 0
    for ts, p in paths:
        try:
            current = get_snapshot(p)
        except (ValueError, OSError, EOFError):
            errors += 1
            previous = None
            continue
        restart = previous is not None and any(
            previous.get(k, v) != v
            for k, v in current.items()
            if k[0] == "process_start_time_seconds"
        )

        def family(key):
            name, labels, _ = key
            return (re.sub(r"_(?:sum|count|bucket)$", "", name), labels)

        rollback = set()
        if previous and not restart:
            rollback = {
                family(k)
                for k, v in current.items()
                if k[0].endswith(("_total", "_count", "_sum", "_bucket"))
                and k in previous
                and v < previous[k]
            }
        resets += int(restart) + len(rollback)
        point = {"ts": ts, "values": {}}
        for key, value in current.items():
            name, labels, bound = key
            if name.endswith(("_total", "_count", "_sum", "_bucket")):
                if (
                    previous is not None
                    and not restart
                    and key in previous
                    and (not rollback or family(key) not in rollback)
                ):
                    counters[key] += value - previous[key]

            else:
                if key not in gauges:
                    gauges[key] = [value, value, value]
                row = gauges[key]
                row[:] = [min(row[0], value), max(row[1], value), value]
                if name in {
                    "vllm:kv_cache_usage_perc",
                    "vllm:num_requests_running",
                    "vllm:num_requests_waiting",
                }:
                    point["values"][name + " " + str(dict(labels))] = value
        if previous is not None and not restart:
            intervals += 1
        trend.append(point)
        previous = current

    def label(labels):
        return ", ".join(f"{k}={v}" for k, v in labels)

    hist, counts = [], []
    for (name, labels, bound), value in sorted(counters.items()):
        if name.endswith("_count"):
            base = name[:-6]
            total = counters.get((base + "_sum", labels, None))
            buckets = sorted(
                (b, n)
                for (key, ls, b), n in counters.items()
                if key == base + "_bucket" and ls == labels
            )

            def upper(q):
                return next(
                    (
                        b if math.isfinite(b) else None
                        for b, n in buckets
                        if value and n >= q * value
                    ),
                    None,
                )

            hist.append(
                dict(
                    name=base,
                    labels=label(labels),
                    n=value,
                    mean=total / value if total is not None and value else None,
                    p50=upper(0.5),
                    p95=upper(0.95),
                    p99=upper(0.99),
                )
            )
        elif name.endswith("_total"):
            counts.append(dict(name=name, labels=label(labels), delta=value))
    return dict(
        hist=hist,
        counters=counts,
        gauges=[
            dict(name=k[0], labels=label(k[1]), min=v[0], max=v[1], last=v[2])
            for k, v in sorted(gauges.items())
        ],
        trend=trend,
        errors=errors,
        resets=resets,
        intervals=intervals,
    )


def detail(name):
    path = folder(name)
    meta = read(path / "run.json")
    result = read(path / "result.json", {})
    reqs = {}
    samples = []
    devices = []
    sample_errors = 0
    for e in json_lines(path / "infra.jsonl"):
        if e.get("event") in ("start", "request"):
            reqs[e["id"]] = e
        elif e.get("event") == "sample" and re.fullmatch(
            r"metrics-\d+-\d+\.prom\.gz", e.get("file", "")
        ):
            samples.append((e["ts"], path / e["file"]))
        elif e.get("event") == "sample" and re.fullmatch(
            r"device-\d+-\d+\.prom\.gz", e.get("file", "")
        ):
            devices.append((e["ts"], path / e["file"]))
        elif e.get("event") == "sample_error":
            sample_errors += 1
    if not samples:
        for which in ("before", "after"):
            p = path / f"metrics-{which}.txt"
            if p.is_file():
                samples.append((round(p.stat().st_mtime * 1000), p))
    samples.sort()
    events = path / "events.jsonl"
    steps = 0
    session = meta.get("session_id")
    for e in json_lines(events):
        if e.get("type") == "session":
            session = e.get("sessionId")
        if e.get("phase") == "step_end":
            steps += 1
    requests = sorted(reqs.values(), key=lambda r: r["ts"])
    for row in requests:
        session = session or row.get("session")
    ids = {a.get("trace_id") for r in requests for a in r.get("attempts", [])}
    traces = [
        s for s in json_lines(path / "infra-server.jsonl") if s.get("trace_id") in ids
    ]
    from workbench.selfhosted_steps import steps_for

    observed = steps_for(runs_root(), session)
    engine = [
        e for e in json_lines(path / "infra-engine.jsonl") if e.get("trace_id") in ids
    ]
    sizes = [p.stat().st_size for _, p in samples if p.exists()]
    return {
        "id": name,
        "host": meta.get("deployment", {}).get("host"),
        "cards": meta.get("deployment", {}).get("physical_cards"),
        "model": meta.get("model"),
        "level": meta.get("level", "legacy"),
        "session": session,
        "steps": steps,
        "started_at": meta.get("started_at"),
        "result": result,
        "requests": requests,
        "samples": len(samples),
        "sample_bytes": sum(sizes),
        "sample_errors": sample_errors,
        "service": window_stats(samples),
        "traces": traces,
        "devices": window_stats(sorted(devices)) if devices else None,
        "engine": engine,
        "observed_steps": observed,
        "storage": sum(
            p.stat().st_size
            for p in path.glob("*")
            if p.is_file() and p.name.startswith(("infra", "metrics-", "device-"))
        ),
    }
