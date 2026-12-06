"""Optional vLLM 0.30 output processor timing plugin for fine-grained infra tracing."""

import atexit
from functools import wraps
from importlib.metadata import version
import json
import logging
import os
from pathlib import Path
from queue import Empty, Full, Queue
import re
from threading import Lock, Thread
from uuid import uuid4

LOG = logging.getLogger(__name__)
PARENT = re.compile(r"00-([0-9a-f]{32})-[0-9a-f]{16}-01$")


def observe(output, timestamp):
    headers = output.trace_headers or {}
    tracestate_items = headers.get("tracestate", "").split(",")
    if (
        ("gap=infra" not in tracestate_items and "ga=dsh-infra" not in tracestate_items)
        or timestamp is None
    ):
        return None
    match = PARENT.fullmatch(headers.get("traceparent", ""))
    if not match:
        return None
    prefill = output.prefill_stats
    return {
        "type": "ga.engine.output",
        "trace_id": match[1],
        "ts": timestamp,
        "tokens": len(output.new_token_ids),
        "finished": output.finish_reason is not None,
        "events": [[e.type.name, e.timestamp] for e in (output.events or [])],
        "prefill": {
            key: getattr(prefill, key)
            for key in (
                "num_prompt_tokens",
                "num_computed_tokens",
                "num_cached_tokens",
                "num_local_cached_tokens",
                "num_external_cached_tokens",
            )
            if isinstance(getattr(prefill, key, None), int)
        },
    }


class Writer:
    def __init__(self, directory):
        self.queue = Queue(maxsize=8192)
        self.path = Path(directory) / f"engine-{os.getpid()}-{uuid4().hex}.jsonl"
        self.dropped = 0
        self.sequence = 0
        self.thread = Thread(target=self.write, daemon=True, name="ga-vllm-timing")
        self.thread.start()
        atexit.register(self.close)

    def put(self, row):
        self.sequence += 1
        row.update(seq=self.sequence, source=self.path.stem, dropped_total=self.dropped)
        try:
            self.queue.put_nowait(row)
        except Full:
            self.dropped += 1

    def write(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("x", encoding="utf8") as f:
                while True:
                    row = self.queue.get()
                    if row is None:
                        break
                    batch = [row]
                    closing = False
                    while len(batch) < 256:
                        try:
                            item = self.queue.get_nowait()
                        except Empty:
                            break
                        if item is None:
                            closing = True
                            break
                        batch.append(item)
                    f.writelines(
                        json.dumps(r, separators=(",", ":")) + "\n" for r in batch
                    )
                    f.flush()
                    if closing:
                        break
        except OSError:
            LOG.exception("GA engine timing storage unavailable")

    def close(self):
        try:
            self.queue.put(None, timeout=0.5)
        except Full:
            return
        self.thread.join(timeout=2)


def register():
    directory = os.environ.get("GA_ENGINE_TIMING_DIR")
    if not directory:
        return
    if not re.match(r"^0\.30\.0(?:$|[+.-])", version("vllm")):
        LOG.warning("GA engine timing validated against vLLM 0.30.0 source only")
        return
    from vllm.v1.engine.output_processor import OutputProcessor

    original = OutputProcessor._update_stats_from_output
    if getattr(original, "ga_timing", False):
        return
    writer = None
    lock = Lock()

    @wraps(original)
    def wrapped(
        self, engine_core_output, req_state, engine_core_timestamp, iteration_stats
    ):
        nonlocal writer
        result = original(
            self, engine_core_output, req_state, engine_core_timestamp, iteration_stats
        )
        if engine_core_output.trace_headers:
            try:
                row = observe(engine_core_output, engine_core_timestamp)
                if row:
                    with lock:
                        if writer is None:
                            writer = Writer(directory)
                        writer.put(row)
            except Exception:
                LOG.exception("GA engine timing observation failed")
        return result

    wrapped.ga_timing = True
    OutputProcessor._update_stats_from_output = wrapped
