"""默认入口。只读取随包的小型像素记录，零第三方依赖。"""

import gzip
import hashlib
import json
from collections import Counter
from pathlib import Path

from sentinel import decode

HERE = Path(__file__).resolve().parent


def replay():
    compressed = (HERE / "observations.json.gz").read_bytes()
    provenance = json.loads((HERE / "provenance.json").read_text(encoding="utf8"))
    if hashlib.sha256(compressed).hexdigest() != provenance["archive_sha256"]:
        raise ValueError("回放文件摘要不符")
    data = json.loads(gzip.decompress(compressed))
    seen = set()
    counts = Counter()
    groups = Counter()
    pairs = {}
    for a in data["rows"]:
        aid = a["action_id"]
        if aid in seen:
            raise ValueError("动作 ID 重复")
        seen.add(aid)
        candidate = a["candidate"]
        current = a["current"]
        for frame in (candidate, current):
            if frame and (frame["action_id"] != aid or len(frame["frame"]) != 64):
                raise ValueError("帧与动作归属不符")
        expected = (data["nonce"], a["truth"])
        hit = (
            candidate is not None
            and a["owns"]
            and not a["refused"]
            and decode(bytes.fromhex(candidate["rgb"])) == expected
        )
        final = decode(bytes.fromhex(current["rgb"]))
        arm, case = a["arm"], a["case"]
        counts[arm, case, "actions"] += 1
        counts[arm, case, "candidates"] += bool(candidate)
        if case == "visible":
            counts[arm, a["ms"], "hits"] += hit
            counts[arm, a["ms"], "n"] += 1
            counts[arm, "end_hits"] += final == expected
            groups[arm, a["ms"], a["n"]] += hit
            pairs.setdefault(a["pair"], {})[arm] = hit
        elif case == "cover":
            counts[arm, case, "decoys"] += (
                final == (data["decoy"], 239) and not a["owns"]
            )
        elif case in ("move", "size", "focus"):
            counts[arm, case, "rejections"] += a["refused"] == case and not a["owns"]
    for ms in (33, 67, 180):
        print(
            f"{ms:3} ms  轮询 {counts['poll', ms, 'hits']}/{counts['poll', ms, 'n']}   通知 {counts['trigger', ms, 'hits']}/{counts['trigger', ms, 'n']}"
        )
    for k in ("poll", "trigger"):
        controls = sum(
            counts[k, v, "candidates"]
            for v in ("sidebar", "static", "focus", "move", "size", "cover")
        )
        print(
            f"{k} 的负控候选 {controls}；4 次遮挡见到干扰层 {counts[k, 'cover', 'decoys']} 次；末帧仍含提示 {counts[k, 'end_hits']} 次"
        )
        assert len(seen) == 168 and counts[k, "cover", "decoys"] == 4 and controls == 0
        assert all(counts[k, v, "rejections"] == 4 for v in ("move", "size", "focus"))
    assert [counts["trigger", ms, "hits"] for ms in (33, 67, 180)] == [7, 20, 20]
    assert [counts["poll", ms, "hits"] for ms in (33, 67, 180)] == [6, 16, 20]
    assert groups["trigger", 33, 0] == 0 and len(pairs) == 60
    print("已复核 168 个动作的标记像素、归属与历史计数。")


if __name__ == "__main__":
    replay()
