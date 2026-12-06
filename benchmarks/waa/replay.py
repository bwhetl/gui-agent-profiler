"""对历史 WAA 轨迹做盲审，每次审核只能看到指定步数之前的证据。"""

import argparse
import json
from pathlib import Path
import time

from review import Reviewer
from run import make_review
from trace import Journal, Trace


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("attempt", type=Path)
    parser.add_argument("--frames", type=Path, required=True, help="GA data/runs 目录")
    parser.add_argument("--reviewer", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--step", action="append", type=int, required=True)
    args = parser.parse_args()
    steps = args.step
    if not 1 <= len(steps) <= 2 or steps != sorted(set(steps)) or steps[0] < 1:
        parser.error("请提供一或两个严格递增的正整数决策步")
    reviewer = Reviewer(args.reviewer)
    args.output.mkdir(parents=True, exist_ok=False)
    task = json.loads((args.attempt / "setup.json").read_text(encoding="utf8"))["instruction"]
    trace = Trace(args.frames)
    reviews = []
    for event in Journal(args.attempt / "events.jsonl").read():
        trace.add(event)
        if trace.completed == steps[len(reviews)]:
            now = time.monotonic()
            result = make_review(reviewer, None, args.output, trace, task, len(reviews) + 1,
                                 "replay", reviews[-1] if reviews else None, now + 20, now)
            reviews.append(result)
            print(json.dumps(result, ensure_ascii=False), flush=True)
            if len(reviews) == len(steps):
                break
    return 0 if len(reviews) == len(steps) and all(result["status"] == "decided" for result in reviews) else 1


if __name__ == "__main__":
    raise SystemExit(main())
