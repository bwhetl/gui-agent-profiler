"""WAA 预算策略和 runner/DSH 决策门的回归测试。"""

import json
import os
from pathlib import Path
import shutil
from subprocess import TimeoutExpired
import sys
from tempfile import TemporaryDirectory
import time
import unittest

from PIL import Image

from budget import Budget, Limit
from run import ROOT, make_review, supervise
from trace import Journal, Trace


class BudgetTests(unittest.TestCase):
    def test_first_crossing_of_each_limit(self):
        budget = Budget()
        self.assertEqual(budget.next_review(50, 40, 0), (1, "threshold"))
        self.assertIsNone(budget.next_review(800, 65, 0))
        self.assertEqual(budget.next_review(840, 65, 0), (2, "threshold"))
        self.assertEqual(budget.terminal(1319, 110), "step_limit")
        self.assertEqual(budget.terminal(1320, 109), "time_limit")
        self.assertIsNone(budget.next_review(1300, 109, 1))

    def test_detected_loop_can_use_next_review_but_has_to_repeat(self):
        budget = Budget()
        self.assertEqual(budget.next_review(10, 9, 3), (1, "loop"))
        self.assertIsNone(budget.next_review(20, 10, 3))
        self.assertIsNone(budget.next_review(20, 17, 3))
        self.assertEqual(budget.next_review(20, 18, 3), (2, "loop"))

    def test_invalid_limits(self):
        with self.assertRaises(ValueError):
            Budget((Limit(1, 1), Limit(2, 1), Limit(3, 2)))

    def test_hard_deadline_has_priority(self):
        budget = Budget()
        self.assertIsNone(budget.next_review(1320, 40, 1))
        self.assertEqual(budget.reviews, 0)


class TraceTests(unittest.TestCase):
    def test_string_tool_inputs_do_not_break_the_runner(self):
        trace = Trace(Path.cwd())
        trace.add({"type": "status", "phase": "step_start", "step": 1})
        trace.add({"type": "tool_call", "tool": "ga_act", "callId": "parsed",
                   "input": '{"actions": [{"action": "press_key", "key": "Enter"}]}'})
        trace.add({"type": "tool_call", "tool": "ga_act", "callId": "invalid",
                   "input": "actions (incomplete JSON)"})
        trace.add({"type": "status", "phase": "step_end", "step": 1})
        parsed, invalid = trace.recent[-1]["calls"]
        self.assertEqual(parsed["input"]["actions"][0]["key"], "Enter")
        self.assertEqual(invalid["input"], {})

    def test_tail_retains_partial_records(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "journal.jsonl"
            path.write_bytes(b'{"step": 1}\n{"step":')
            tail = Journal(path)
            self.assertEqual(list(tail.read()), [{"step": 1}])
            with path.open("ab") as stream:
                stream.write(b'2}\n')
            self.assertEqual(list(tail.read()), [{"step": 2}])

    def test_loop_requires_same_observed_frames_and_actions(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            image = folder / "screenshot.png"
            Image.new("RGB", (64, 36), "#abc438").save(image)
            trace = Trace(folder)
            for step in range(1, 4):
                self.add_action(trace, step, image)
            self.assertEqual(trace.loop_period(), 1)
            self.assertEqual(trace.actions, 3)
            self.assertEqual(trace.completed, 3)
            Image.new("RGB", (64, 36), "#ccb234").save(image)
            self.add_action(trace, 4, image)
            self.assertEqual(trace.loop_period(), 0)

    @staticmethod
    def add_action(trace, step, image):
        trace.add({"type": "status", "phase": "step_start", "step": step})
        trace.add({"type": "tool_call", "callId": str(step), "tool": "mcp__ga_session__ga_act",
                   "input": {"actions": [{"action": "click", "point_px": [10, 10]}]}})
        trace.add({"type": "tool_result", "callId": str(step), "status": "completed",
                   "result": json.dumps({"frame": {"image": str(image), "window": {"title": "Notepad"}},
                                         "receipts": [{"input_sent": True, "submitted_events": 3}]})})
        trace.add({"type": "status", "phase": "step_end", "step": step})


class ReviewTests(unittest.TestCase):
    def test_timeout_records_a_release(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            now = time.monotonic()

            def timeout(*_):
                raise TimeoutExpired("fixture reviewer", 1)

            result = make_review(timeout, None, folder, Trace(folder), "Draft task", 1, "threshold",
                                 None, now + 1, now)
            self.assertEqual((result["status"], result["decision"]), ("timeout", "continue"))
            persisted = json.loads((folder / "review-1/result.json").read_text(encoding="utf8"))
            self.assertEqual(result, persisted)


FIXTURE = '''
import { setTimeout as sleep } from "node:timers/promises";
export async function run() {
  let turnEnds;
  const emit = (name, step) => console.log(JSON.stringify({type:"status", phase:name, step}));
  const fixture = {session:{append(_name,target) { emit("step_start", target.step); }}};
  await (async function () {
    for (let step = 1; step <= Number(process.env.WAA_FIXTURE_STEPS); step++) {
      this.session.append("step/start", {step});
      if (process.env.WAA_FIXTURE_HANG === "1") await sleep(60000);
      emit("step_end", step);
    }
  }).call(fixture);
}
'''


@unittest.skipUnless(sys.platform == "win32" and shutil.which("node"), "需要 Windows 和 Node")
class RunnerTests(unittest.TestCase):
    def start(self, outcome, mode="enforce", steps=12, hard=18, hang=False):
        with TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
            folder = Path(temporary)
            cli = folder / "fixture.mjs"
            cli.write_text('import {run} from "./node_modules/@deepseek-ai/dsh-agent-loop/lib/index.js"; await run();',
                           encoding="utf8")
            package = folder / "node_modules/@deepseek-ai/dsh-agent-loop"
            (package / "lib").mkdir(parents=True)
            (package / "package.json").write_text('{"type": "module"}', encoding="utf8")
            (package / "lib/index.js").write_text(FIXTURE, encoding="utf8")
            (folder / "prompt.txt").write_text("isolated fixture", encoding="utf8")
            (folder / "wire.mjs").touch()
            start = time.monotonic()
            deadline = start + hard
            env = {**os.environ, "WAA_WIRE_DIR": str(folder), "WAA_WIRE_HOOK": (folder / "wire.mjs").as_uri(),
                   "WAA_DEADLINE_MS": str(round((time.time() + hard) * 1000)), "WAA_MODEL_TIMEOUT_MS": "120000",
                   "WAA_FIXTURE_STEPS": str(steps), "WAA_FIXTURE_HANG": str(int(hang))}
            budget = Budget((Limit(hard / 3, 2), Limit(hard * 2 / 3, 4), Limit(hard, 6)))

            def review(number, trigger, previous):
                started = [event["step"] for event in Journal(folder / "events.jsonl").read()
                           if event.get("phase") == "step_start"]
                self.assertEqual(started, list(range(1, (2 if number == 1 else 4) + 1)))
                self.assertEqual(previous is None, number == 1)
                return {"review": number, "decision": outcome}

            command = [shutil.which("node"), "--import", (ROOT / "gate.mjs").as_uri(), str(cli)]
            return supervise(command, env, folder, folder, Trace(folder), budget, review, mode, start, deadline)

    def test_shadow_passes_both_reviews_and_enforces_hard_steps(self):
        result = self.start("stalled", mode="shadow")
        self.assertEqual(result["state"], "step_limit")
        self.assertEqual(result["completed_steps"], 6)
        self.assertEqual(result["trace_step_ends"], 6)
        self.assertEqual([entry["review"] for entry in result["reviews"]], [1, 2])

    def test_enforced_review_stops_before_next_decision(self):
        result = self.start("complete")
        self.assertEqual(result["state"], "review_complete")
        self.assertEqual(result["completed_steps"], 2)
        self.assertEqual(result["trace_step_ends"], 2)

    def test_natural_finish_uses_last_trace_end(self):
        result = self.start("continue", steps=3)
        self.assertEqual(result["state"], "finished")
        self.assertEqual(result["completed_steps"], 3)

    def test_hard_time_interrupts_in_flight_step(self):
        result = self.start("continue", hard=1.6, hang=True)
        self.assertEqual(result["state"], "time_limit")
        self.assertEqual(result["completed_steps"], 0)
        self.assertEqual(result["reviews"], [])
        self.assertLess(result["elapsed"], 3.5)


if __name__ == "__main__":
    unittest.main()
