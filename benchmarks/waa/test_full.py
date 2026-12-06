"""WAA 官方清单和 Windows 应用启动参数的回归测试。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from full_run import episodes
from official_task import GUEST_PYTHON, native_open_command, native_python_requests, windows_launches, windows_result_command


class WAAFullTests(unittest.TestCase):
    def test_guest_requests_gain_bound_and_use_native_python(self):
        from requests import Session

        with patch.object(Session, "request") as send:
            native_python_requests("172.17.112.5")
            session = Session()
            session.post("http://172.17.112.5:5000/execute", json={"command": ["python", "-c", "print(1)"]})
            self.assertEqual(send.call_args.kwargs["timeout"], (5, 30))
            self.assertEqual(send.call_args.kwargs["json"]["command"][0], GUEST_PYTHON)
            session.get("https://example.com/")
            self.assertIsNone(send.call_args.kwargs.get("timeout"))

    def test_index_preserves_category_and_case(self):
        with TemporaryDirectory() as folder:
            bundle = Path(folder)
            index = bundle / "official/src/win-arena-container/client/evaluation_examples_windows/test_all.json"
            index.parent.mkdir(parents=True)
            index.write_text(json.dumps({"notepad": ["task-WOS"], "chrome": ["task-wos"]}), encoding="utf8")
            self.assertEqual(list(episodes(bundle, None, None)), [("notepad", "task-WOS"), ("chrome", "task-wos")])
            self.assertEqual(list(episodes(bundle, ["chrome"], ["task-wos"])), [("chrome", "task-wos")])

    def test_windows_browser_conversion_retains_debugging_port(self):
        def launch(command):
            return {"type": "launch", "parameters": {"command": command}}

        task = {"config": [launch(["google-chrome", "--remote-debugging-port=1337"]),
                           launch(["socat", "tcp-listen:9222,fork", "tcp:localhost:1337"])],
                "evaluator": {"postconfig": [launch(["start", "msedge", "--remote-debugging-port=1337"])]}}
        windows_launches(task)
        chrome, wait = task["config"]
        edge = task["evaluator"]["postconfig"][0]
        self.assertTrue(chrome["parameters"]["command"][0].endswith("chrome.exe"))
        self.assertTrue(edge["parameters"]["command"][0].endswith("msedge.exe"))
        self.assertIn("--remote-debugging-port=1337", chrome["parameters"]["command"])
        self.assertEqual(wait["type"], "sleep")


    def test_downloads_listing_keeps_original_metric_and_rule(self):
        command = ["cmd", "/c", "dir C:\\Users\\Docker\\Downloads\\"]
        rule = {"type": "not_contain", "expected": "ToDoLists"}
        evaluator = {"func": "is_extension_installed",
                     "result": {"type": "vm_command_line", "command": command},
                     "expected": {"type": "rule", "rules": rule}}
        windows_result_command({"evaluator": evaluator})
        self.assertEqual(evaluator["func"], "is_extension_installed")
        self.assertEqual(evaluator["expected"]["rules"], rule)
        self.assertEqual(evaluator["result"]["command"][:2], ["python", "-c"])
        self.assertIn("json.dumps(os.listdir(", evaluator["result"]["command"][2])


    def test_office_tasks_open_in_their_benchmark_apps(self):
        calc = native_open_command("libreoffice_calc", "data.XLSX")
        writer = native_open_command("libreoffice_writer", "document.odt")
        self.assertTrue(calc[0].endswith("scalc.exe"))
        self.assertEqual(calc[1:], ["--norestore", "data.XLSX"])
        self.assertTrue(writer[0].endswith("swriter.exe"))
        self.assertEqual(writer[1:], ["--norestore", "document.odt"])
        self.assertIsNone(native_open_command("file_explorer", "document.docx"))
        self.assertEqual(native_open_command("notepad", "note.txt"), ["notepad.exe", "note.txt"])

    def test_soffice_conversion_uses_explicit_windows_binary(self):
        command = ["soffice", "--convert-to", "csv", "data.xlsx"]
        task = {"evaluator": {"postconfig": [{"type": "execute", "parameters": {"command": command}}]}}
        windows_launches(task)
        self.assertTrue(command[0].endswith(r"LibreOffice\program\soffice.exe"))
        self.assertEqual(command[1:], ["--convert-to", "csv", "data.xlsx"])


if __name__ == "__main__":
    unittest.main()
