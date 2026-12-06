import json
from pathlib import Path
import tempfile
import unittest
import sqlite3
import os
from unittest.mock import patch

from workbench import timeline_data as td


class TimelineTests(unittest.TestCase):
    def test_raw_catalog_can_include_status_only_records(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            status = "20260101_000000_ab123456"
            replay = "20260101_000001_ab123456"
            for run, step in (
                (status, {"tool": "ga_status", "result": {}}),
                (replay, {"tool": "ga_observe", "result": {"frame": {"frame_id": "a" * 32}}}),
            ):
                path = root / run / "session.json"
                path.parent.mkdir()
                path.write_text(json.dumps({"steps": [step]}), encoding="utf-8")
            for kind in ("vm", "host"):
                with patch.dict(td.RUNS, {kind: root}):
                    self.assertEqual([row["key"] for row in td.catalog(kind)], [f"{kind}/{replay}"])
                    self.assertEqual(
                        [row["key"] for row in td.catalog(kind, include_other=True)],
                        [f"{kind}/{replay}", f"{kind}/{status}"],
                    )

    def test_missing_time_is_reported_separately_without_fabrication(self):
        record = {"steps": [{"tool": "ga_act", "arguments": {}, "error": "invalid"},
                            {"tool": "ga_observe", "time": 10, "elapsed_s": .2}]}
        with patch.object(td, "read_run", return_value=record):
            value = td.timeline("host/20260101_000000_ab123456")
        self.assertEqual(len(value["events"]), 1)
        self.assertEqual(len(value["unlocated_events"]), 1)
        self.assertIsNone(value["unlocated_events"][0]["start"])
        self.assertIsNone(value["unlocated_events"][0]["end"])
        self.assertEqual(value["unlocated_events"][0]["detail"]["status"], "failed")

    def test_inspection_and_pixel_history_keep_separate_sources(self):
        run, source, current = "20260101_000000_ab123456", "a"*32, "b"*32
        crop = {"kind": "historical_frame_crop", "source_frame_id": source,
                "source_size_px": [100, 80], "source_box_px_ltrb": [10, 20, 50, 60]}
        detail = td.ga_detail("host", run, {"tool": "ga_inspect", "result": crop})
        self.assertTrue(detail["inspection"]["source"].endswith(source))
        self.assertIsNone(detail["before"])
        result = {"frame": {"frame_id": current, "size": [100, 80]}, "pixel_observation": {
            "samples": 4, "requested_ms": 800, "historical": dict(crop, after_input_ms=160)}}
        detail = td.ga_detail("host", run, {"tool": "ga_act", "result": result})
        history = detail["pixel_observation"]["historical"]
        self.assertTrue(history["image"].endswith(current + "/historical"))
        self.assertTrue(detail["after"].endswith(current))
        self.assertNotIn("source_frame_id", history)
        self.assertRaises(ValueError, td.frame_file, "host", run, current, "../private")

    def test_capabilities_only_requested_facts_and_no_identity_or_environment(self):
        result = {"target": "vm", "status": "ok", "observed_unix": 123,
                  "execution_context": {"interactive_user_relation": "same_user_verified", "account": "secret_account", "SID": "secret_sid", "PATH": "secret_path"},
                  "facts": [{"kind": "extension", "query": ".txt", "status": "association_found", "open_executable": r"C:\secret_path\viewer.exe", "scope": "machine", "account": "secret_account"},
                            {"kind": "application", "query": "not_requested.exe", "status": "executable_resolved"}]}
        detail = td.ga_detail("vm", "", {"tool": "ga_capabilities", "arguments": {"extensions": [".txt"]}, "result": result})
        facts = detail["capabilities"]["facts"]
        self.assertEqual(len(facts), 1)
        self.assertEqual(facts[0]["executable"], "viewer.exe")
        self.assertEqual(detail["capabilities"]["user_relation"], "same_user_verified")
        self.assertNotIn("secret_", json.dumps(detail))
        wrapped = {"content": [{"type": "text", "text": json.dumps({"content": [{"type": "text", "text": json.dumps(result)}]})}]}
        self.assertEqual(td.tool_value(wrapped), result)

    def test_codex_tool_calls_attach_inspection_and_capability_metadata(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            thread, run, fid = "a"*8+"-"+"b"*4+"-"+"c"*4+"-"+"d"*4+"-"+"e"*12, "20260101_000000_ab123456", "a"*32
            source = root / "runs" / run / "frames" / fid / "screenshot.png"
            frame_result = {"frame":{"frame_id":fid,"image":str(source)}}
            crop = {"kind":"historical_frame_crop","source_frame_id":fid,"source_size_px":[100,80],"source_box_px_ltrb":[10,20,50,60]}
            capability = {"target":"host","status":"ok","facts":[],"execution_context":{"interactive_user_relation":"unknown"}}
            path = root / "sessions" / "test.jsonl"
            path.parent.mkdir()
            records = []
            for i, (tool, result) in enumerate((("ga_observe", frame_result),("ga_inspect",crop),("ga_capabilities",capability))):
                records.append({"type":"event_msg","payload":{"type":"item_completed","started_at_ms":i*1000,"completed_at_ms":i*1000+100,
                    "item":{"type":"McpToolCall","tool":tool,"arguments":{},"result":{"content":[{"type":"text","text":json.dumps(result)}]}}}})
            path.write_text("\n".join(json.dumps(r) for r in records), encoding="utf-8")
            db = sqlite3.connect(":memory:")
            self.addCleanup(db.close)
            db.execute("CREATE TABLE threads(id TEXT,name TEXT,title TEXT,rollout_path TEXT)")
            db.execute("INSERT INTO threads VALUES(?,?,?,?)", (thread,"test","test",str(path)))
            with patch.object(td,"CODEX",root), patch.dict(td.RUNS,{"host":root/"runs"}), patch.object(td,"database",return_value=db), patch.object(td,"read_run",return_value={"steps":[{"tool":"ga_observe","result":frame_result}]}):
                _, rows = td.codex_events(thread)
            self.assertTrue(rows[1]["detail"]["inspection"]["source"].endswith(fid))
            self.assertEqual(rows[2]["detail"]["capabilities"]["target"], "host")
    def test_old_preflight_failure_without_duration_is_an_instant(self):
        record = {
            "steps": [
                {"tool": "ga_act", "time": 1, "arguments": {}, "error": "invalid"}
            ]
        }
        with patch.object(td, "read_run", return_value=record):
            _, rows = td.ga_events("host", "20260101_000000_ab123456")
        self.assertEqual(rows[0]["start"], rows[0]["end"])
        self.assertEqual(rows[0]["detail"]["status"], "failed")

    def test_nested_codex_result_matches_only_the_known_frame(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.dict(td.RUNS, {"vm": Path(folder)}),
        ):
            run = "20260101_000000_ab123456"
            fid = "a" * 32

            def result(path):
                frame = {"frame": {"frame_id": fid, "image": str(path)}}
                wrapped = {"content": [{"type": "text", "text": json.dumps(frame)}]}
                return {"content": [{"type": "text", "text": json.dumps(wrapped)}]}

            path = Path(folder) / run / "frames" / fid / "screenshot.png"
            self.assertEqual(td.frame_run(result(path)), ("vm", run, fid))
            self.assertIsNone(
                td.frame_run(
                    result(
                        Path(folder) / run / "frames" / ("b" * 32) / "screenshot.png"
                    )
                )
            )
            with self.assertRaises(ValueError):
                td.frame_file("vm", "../outside", fid)


class HttpCorrelationTests(unittest.TestCase):
    targets = ("codex_http_client::request", "codex_http_client::client", "codex_core::stream_events_utils")

    def events(self, records):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE logs(id INTEGER PRIMARY KEY,ts INTEGER,ts_nanos INTEGER,target TEXT,feedback_log_body TEXT,thread_id TEXT)")
        for second, stage, identity in records:
            body = ["Compressed request body pre_compression_bytes=100 post_compression_bytes=50 compression_duration_ms=10",
                    "Request completed method=POST url=https://example.test/responses status=200",
                    'Output item item_type="message"'][stage]
            db.execute("INSERT INTO logs(ts,ts_nanos,target,feedback_log_body,thread_id) VALUES(?,?,?,?,?)",
                       (second, 0, self.targets[stage], f'log{{turn.id="t" {identity} stream_responses_api}}: {body}', "thread"))
        with patch.object(td, "database", return_value=db):
            return td.http_events("thread")

    def test_normal_serial_without_request_id(self):
        rows = self.events([(1,0,""),(2,1,""),(3,2,""),(4,0,""),(5,1,""),(6,2,"")])
        self.assertEqual([(r["start"],r["end"]) for r in rows if r["lane"] == "HTTP 往返"], [(1,2),(4,5)])
        self.assertEqual(len([r for r in rows if r["lane"] == "响应流"]), 2)

    def test_overlap_without_request_id_is_not_fifo_or_overwritten(self):
        rows = self.events([(1,0,""),(2,0,""),(3,1,""),(4,1,""),(5,2,""),(6,2,"")])
        self.assertFalse(any(r["lane"] in ("HTTP 往返", "响应流") for r in rows))
        warnings = [r for r in rows if r["lane"] == "关联说明"]
        self.assertEqual(len(warnings), 1)
        self.assertEqual(warnings[0]["start"], warnings[0]["end"])

    def test_overlap_with_real_request_ids_matches_exactly(self):
        rows = self.events([(1,0,'request_id="a"'),(2,0,'request_id="b"'),
                            (3,1,'request_id="b"'),(4,1,'request_id="a"'),
                            (5,2,'request_id="a"'),(6,2,'request_id="b"')])
        self.assertEqual([(r["start"],r["end"]) for r in rows if r["lane"] == "HTTP 往返"], [(2,3),(1,4)])
        self.assertTrue(all(r["detail"].get("association") == "exact_request_id" for r in rows if r["lane"] == "HTTP 往返"))


@unittest.skipUnless(os.name == "nt", "Windows扩展路径和真实junction回归")
class WindowsControlledPathTests(unittest.TestCase):
    def extended(self, path):
        return Path("\\\\?\\" + str(path))

    def mcp_frame(self, path, fid):
        return {"content":[{"type":"text","text":json.dumps({"frame":{"frame_id":fid,"image":str(path)}})}]}

    def test_rollout_normal_extended_and_archived_paths_are_equivalent(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "codex"
            for name in ("sessions", "archived_sessions"):
                source = root / name / "2026" / "test.jsonl"
                source.parent.mkdir(parents=True)
                source.write_text("{}", encoding="utf-8")
                with patch.object(td, "CODEX", root):
                    self.assertTrue(td.rollout_file(source).samefile(source))
                    self.assertTrue(td.rollout_file(self.extended(source)).samefile(source))
                with patch.object(td, "CODEX", self.extended(root)):
                    self.assertTrue(td.rollout_file(source).samefile(source))

    def test_rollout_rejects_similar_prefix_and_parent_escape(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root = base / "codex"
            (root / "sessions").mkdir(parents=True)
            for source in (root / "sessions_extra" / "bad.jsonl", base / "codex_extra" / "sessions" / "bad.jsonl", root / "outside.jsonl"):
                source.parent.mkdir(parents=True, exist_ok=True)
                source.write_text("{}", encoding="utf-8")
                with patch.object(td, "CODEX", root), self.assertRaises(ValueError):
                    td.rollout_file(self.extended(source))
            with patch.object(td, "CODEX", root), self.assertRaises(ValueError):
                td.rollout_file(root / "sessions" / ".." / "outside.jsonl")

    def test_rollout_rejects_real_nested_and_root_junction_escape(self):
        import _winapi
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root, outside = base / "codex", base / "outside"
            (root / "sessions").mkdir(parents=True)
            outside.mkdir()
            (outside / "bad.jsonl").write_text("{}", encoding="utf-8")
            _winapi.CreateJunction(str(outside), str(root / "sessions" / "redirect"))
            with patch.object(td, "CODEX", root), self.assertRaises(ValueError):
                td.rollout_file(root / "sessions" / "redirect" / "bad.jsonl")
            _winapi.CreateJunction(str(outside), str(root / "archived_sessions"))
            with patch.object(td, "CODEX", root), self.assertRaises(ValueError):
                td.rollout_file(root / "archived_sessions" / "bad.jsonl")

    def test_frame_normal_extended_and_asset_path_match(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "runs"
            run, fid = "20260101_000000_ab123456", "a"*32
            source = root / run / "frames" / fid / "screenshot.png"
            source.parent.mkdir(parents=True)
            source.write_bytes(b"fixture")
            for configured_root in (root, self.extended(root)):
                with patch.dict(td.RUNS, {"vm":configured_root}):
                    self.assertEqual(td.frame_run(self.mcp_frame(self.extended(source),fid)), ("vm",run,fid))
                    self.assertTrue(td.frame_file("vm",run,fid).samefile(source))
                    self.assertIsNone(td.frame_run(self.mcp_frame(source.with_name("other.png"),fid)))
            similar = Path(folder) / "runs_extra" / run / "frames" / fid / "screenshot.png"
            with patch.dict(td.RUNS,{"vm":root}):
                self.assertIsNone(td.frame_run(self.mcp_frame(self.extended(similar),fid)))

    def test_frames_and_session_reject_real_junction_escape(self):
        import _winapi
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root, outside = base / "runs", base / "outside"
            run, fid = "20260101_000000_ab123456", "a"*32
            frames = root / run / "frames"
            frames.mkdir(parents=True)
            outside.mkdir()
            (outside / "screenshot.png").write_bytes(b"must_not_read")
            (outside / "historical_pixels.png").write_bytes(b"must_not_read")
            (outside / "session.json").write_text('{"must_not_read":true}',encoding="utf-8")
            _winapi.CreateJunction(str(outside), str(frames / fid))
            other_run = "20260101_000001_ab123456"
            _winapi.CreateJunction(str(outside), str(root / other_run))
            with patch.dict(td.RUNS,{"vm":root}):
                self.assertIsNone(td.frame_run(self.mcp_frame(frames/fid/"screenshot.png",fid)))
                for asset in ("screenshot.png","historical_pixels.png"):
                    with self.assertRaises(ValueError):
                        td.frame_file("vm",run,fid,asset)
                with self.assertRaises(ValueError):
                    td.read_run("vm",other_run)
