"""复现暂停边界、吞异常的 getter 和中文资产工作表。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import full_run
from official_task import evaluate_with_evidence


class TraceFixTests(unittest.TestCase):
    def test_swallowed_error_keeps_raw_zero(self):
        def failed(env, config):
            raise AttributeError("null.strip")

        env = SimpleNamespace(result_getter=failed)
        def evaluate():
            try:
                env.result_getter(env, {"type": "window"})
            except AttributeError:
                return 0

        env.evaluate = evaluate
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.assertEqual(evaluate_with_evidence(env, folder), 0)
            evidence = json.loads((folder / "evaluation.json").read_bytes())
            self.assertEqual(evidence["status"], "evaluation_error")
            self.assertIn("null.strip", evidence["getters"][0]["reason"])

    def test_pause_during_case_and_resume(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "matrix"
            cli = root / "runs/osworld-extended-20261201/deploy/sol-executable.txt"
            cli.parent.mkdir(parents=True)
            cli.write_text("unused")
            argv = ["full_run", "--dsh-root", tmp, "--output", str(output),
                    "--guest-ip", "unused", "--official-python", "unused", "--provider", "volcano"]
            started = []
            def run(args, harness, reviewer, category, task, provider, folder):
                started.append(task)
                (output / "pause-after-current").touch()
                return {"score": 1}

            with patch("sys.argv", argv), patch.object(full_run, "Reviewer"), patch.object(full_run, "load_harness"), \
                    patch.object(full_run, "episodes", return_value=[("calc", "one"), ("calc", "two")]), \
                    patch.object(full_run, "run_one", side_effect=run):
                self.assertEqual(full_run.main(), 0)
                self.assertTrue((output / "calc/one/volcano/score.json").is_file())
                self.assertFalse((output / "calc/two").exists())
                self.assertEqual(full_run.main(), 0)
                (output / "pause-after-current").unlink()
                self.assertEqual(full_run.main(), 0)
                self.assertEqual(started, ["one", "two"])
