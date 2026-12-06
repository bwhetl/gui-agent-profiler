"""从 DSH 原生日志提取已观测的步骤与工具边界，不返回消息或图片。"""

from pathlib import Path
import json
import os
import re
import zstandard

from workbench.timeline_sessions import read


def steps_for(runs, session):
    if not session or not re.fullmatch(r"session-[a-zA-Z0-9-]+", session):
        return []
    root = runs.parent
    pointer = root / "active-runtime.json"
    homes = [root / "home"]
    if pointer.is_file():
        homes.insert(0, Path(json.loads(pointer.read_text(encoding="utf8"))["home"]))
        homes.extend((root / "releases").glob("*/home"))
    if os.environ.get("DSH_HOME"):
        homes.insert(0, Path(os.environ["DSH_HOME"]))
    for home in dict.fromkeys(homes):
        path = next((home / "sessions").glob(f"*/{session}/session.v4.jsonl*"), None)
        if path:
            try:
                return extract(read(path))
            except (ValueError, OSError, zstandard.ZstdError):
                return []
    return []


def extract(records):
    steps, calls = {}, {}
    for row in records:
        d = row.get("data", {})
        key = (d.get("turn"), d.get("step"))
        ts = row.get("time")
        if not isinstance(ts, (int, float)):
            continue
        t = row["type"]
        if t == "step/start":
            steps[key] = {
                "turn": key[0],
                "step": key[1],
                "start": ts,
                "tools": [],
                "retry": 0,
            }
        s = steps.get(key)
        if not s:
            continue
        if t == "assistant/message":
            s["message"] = ts
            s["usage"] = {
                k: v
                for k, v in (d.get("usage") or {}).items()
                if isinstance(v, (int, float))
            }
            for chunk in d.get("stream") or []:
                if (
                    chunk.get("type") in ("text-chunks", "reasoning-chunks")
                    and chunk.get("texts")
                    and chunk.get("dt")
                ):
                    s.setdefault("first_output", chunk["time0"] + chunk["dt"][0])
                elif chunk.get("chunk", {}).get("type") == "tool-call-delta":
                    s.setdefault("first_output", chunk["time"])
        elif t == "assistant/attempt":
            s["retry"] += 1
        elif t == "tool/call":
            c = {"name": d.get("name", "").rsplit("__", 1)[-1], "start": ts}
            calls[d.get("callId")] = c
            s["tools"].append(c)
        elif t == "tool/result":
            msg = d.get("message", {})
            c = calls.get(msg.get("toolCallId"))
            if c is not None:
                c.update(end=ts, failed=bool(msg.get("isError")))
        elif t == "step/end":
            s["end"] = ts
    return list(steps.values())
