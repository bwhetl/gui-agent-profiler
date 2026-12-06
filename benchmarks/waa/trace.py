"""把 DSH 轨迹缩减为有限的审核证据。"""

from collections import deque
from hashlib import sha256
import json
from pathlib import Path

from PIL import Image, UnidentifiedImageError


class Journal:
    def __init__(self, path):
        self.path = Path(path)
        self.offset = 0

    def read(self):
        if not self.path.is_file():
            return
        with self.path.open("rb") as stream:
            stream.seek(self.offset)
            for line in stream:
                if not line.endswith(b"\n"):
                    return
                self.offset += len(line)
                if line.lstrip().startswith(b"{"):
                    yield json.loads(line)


class Trace:
    def __init__(self, frame_root):
        self.frame_root = Path(frame_root).resolve()
        self.recent = deque(maxlen=15)
        self.calls = {}
        self.pattern = deque(maxlen=9)
        self.frames = deque(maxlen=3)
        self.actions = 0
        self.step = 0
        self.completed = 0
        self.last_pattern_step = 0
        self.evidence = {}
        self.unchanged_action = None
        self.unchanged_count = 0

    def add(self, event):
        kind = event.get("type")
        if kind == "status" and event.get("phase") == "step_start":
            self.step = event["step"]
            self.evidence = {"step": self.step, "notes": [], "calls": []}
        elif kind == "text" and self.evidence:
            if len(self.evidence["notes"]) < 3:
                self.evidence["notes"].append(event["text"][:240])
        elif kind == "tool_call" and self.evidence:
            name = event["tool"].split("__")[-1]
            arguments = event.get("input")
            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments)
                except ValueError:
                    arguments = None
            if not isinstance(arguments, dict):
                arguments = {}
            arguments = {key: compact(arguments[key])
                         for key in ("action", "actions", "window_id", "box_px", "target_window") if key in arguments}
            call = {"name": name, "input": arguments}
            self.calls[event["callId"]] = call
            self.evidence["calls"].append(call)
        elif kind == "tool_result":
            call = self.calls.pop(event["callId"], None)
            if call is not None:
                self.add_result(call, event)
        elif kind == "status" and event.get("phase") == "step_end" and self.evidence:
            self.completed = event["step"]
            self.recent.append(self.evidence)
            self.evidence = {}

    def add_result(self, call, event):
        result = event.get("result")
        call["status"] = event.get("status")
        if isinstance(result, str):
            try:
                result = json.loads(result)
            except ValueError:
                call["result"] = result[:240]
                return
        if not isinstance(result, dict):
            return
        frame = result.get("frame") or {}
        window = frame.get("window") or {}
        title = window.get("title", "")
        receipts = result.get("receipts") or []
        call["receipts"] = [
            {"input_sent": receipt.get("input_sent"), "events": receipt.get("submitted_events"),
             "feedback": (receipt.get("feedback") or {}).get("state"),
             **{key: val for key, val in (receipt.get("feedback") or {}).items()
                if key in {"scope", "focus_box_px", "first_change_ms", "sample_ms", "window_changed", "sample_changed", "sample_stable"}}}
            for receipt in receipts
        ]
        self.actions += sum(receipt.get("input_sent") is True for receipt in receipts)
        if call["name"] in {"ga_act", "ga_window"}:
            same_view = bool(receipts) and all(item["feedback"] == "no_change_observed"
                                                for item in call["receipts"])
            signature = (window.get("id"), title, call["input"]) if same_view and title else None
            self.unchanged_count = self.unchanged_count + 1 if signature and signature == self.unchanged_action else 1
            self.unchanged_action = signature
            if signature and self.unchanged_count > 1:
                call["consecutive_no_change"] = self.unchanged_count
        if title:
            call["window"] = title
        if "error" in result:
            call["error"] = str(result["error"])[:240]
        frame_path = self.frame_path(frame.get("image"))
        if frame_path and (not self.frames or self.frames[-1] != frame_path):
            self.frames.append(frame_path)
        if call["name"] in {"ga_act", "ga_window", "ga_observe"}:
            self.last_pattern_step = self.step
            digest = screen_signature(frame_path)
            self.pattern.append((call["name"], json.dumps(call["input"], sort_keys=True), title, digest)
                                if digest else None)

    def frame_path(self, value):
        if not isinstance(value, str) or not value:
            return None
        path = Path(value).resolve()
        if path.name == "screenshot.png" and path.is_relative_to(self.frame_root) and path.is_file():
            return path
        return None

    def loop_period(self):
        if self.last_pattern_step != self.step:
            return 0
        pattern = list(self.pattern)
        for size in (1, 2, 3):
            sequence = pattern[-size:]
            if (len(pattern) >= 3 * size and None not in sequence
                    and any(item[0] != "ga_observe" for item in sequence)
                    and pattern[-3 * size:] == sequence * 3):
                return size
        return 0


def compact(value):
    if isinstance(value, str) and len(value) > 160:
        return value[:140] + "… [" + sha256(value.encode()).hexdigest()[:10] + "]"
    if isinstance(value, list):
        return [compact(item) for item in value]
    if isinstance(value, dict):
        return {key: compact(item) for key, item in value.items()}
    return value


def screen_signature(path):
    if path is None:
        return None
    try:
        with Image.open(path) as screenshot:
            pixels = screenshot.convert("RGB").resize((32, 18), Image.Resampling.BOX)
            return sha256(bytes(value // 24 for value in pixels.tobytes())).hexdigest()
    except (OSError, UnidentifiedImageError):
        return None
