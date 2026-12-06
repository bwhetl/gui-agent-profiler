"""状态诊断只用既有查询，不打开控制。"""

import json
from pathlib import Path
import unittest
from unittest.mock import Mock
from tests.test_executor import Driver
import pixel_window
from runtime_config import RUNTIME_KIND


class StatusDiagnosticTests(unittest.TestCase):
    def driver(self):
        d = Driver.__new__(Driver)
        d.vm_id = "vm"
        d.service_id = "service"
        d.id = "ours"
        d.opened = False
        d.heartbeat_error = None
        d.directory = Path("records")
        d.call = Mock(
            return_value={
                "vm_id": "vm",
                "service_id": "service",
                "runtime_kind": RUNTIME_KIND,
                "connected": True,
                "session_id": None,
                "lease": {"occupied": False},
                "pixel_window_protocol": pixel_window.PROTOCOL,
                "guest": {
                    "vm_id": "vm",
                    "model": "Virtual Machine",
                    "runtime_kind": RUNTIME_KIND,
                    "paused": True,
                    "desktop": "Default",
                    "desktop_error": None,
                    "administrator": True,
                    "pixel_window_protocol": pixel_window.PROTOCOL,
                },
            }
        )
        d.url = "http://127.0.0.1:1"
        d.config = {}
        d.rpc = Mock(return_value={"monitors": [0], "foreground": None, "actions": 2})
        d.open = Mock()
        return d

    def test_healthy_and_no_extra_rpc(self):
        d = self.driver()
        r = d.status_diagnostic()
        self.assertTrue(r["gui_interactive"])
        self.assertTrue(r["evidence_window_supported"])
        self.assertTrue(r["maintenance"]["attempt_eligible"])
        d.call.assert_called_once_with("/api/status")
        d.rpc.assert_not_called()
        d.open.assert_not_called()

    def test_disconnected_gui_and_old_protocol(self):
        d = self.driver()
        v = d.call.return_value
        v["guest"]["desktop_error"] = "private-user disconnected"
        v["guest"].pop("pixel_window_protocol")
        r = d.status_diagnostic()
        self.assertEqual(r["error"], "gui_not_interactive")
        self.assertTrue(r["identity_verified"])
        self.assertFalse(r["gui_interactive"])
        self.assertFalse(r["evidence_window_supported"])
        self.assertNotIn("private-user", json.dumps(r))
        self.assertTrue(r["maintenance"]["attempt_eligible"])
        with self.assertRaises(RuntimeError):
            d.status()

    def test_busy_and_owner(self):
        d = self.driver()
        d.call.return_value["lease"]["occupied"] = True
        r = d.status_diagnostic()
        self.assertFalse(r["this_session_owner"])
        self.assertFalse(r["maintenance"]["attempt_eligible"])
        d.opened = True
        d.call.return_value["session_id"] = "ours"
        r = d.status_diagnostic()
        self.assertTrue(r["this_session_owner"])
        self.assertTrue(r["maintenance"]["attempt_eligible"])
        d.rpc.assert_called_once_with("system_status")
        self.assertEqual(r["monitors"], [0])
        self.assertEqual(r["actions"], 2)

    def test_unknown_desktop_admin_and_lock_fail_closed(self):
        for missing in ("desktop_error", "desktop"):
            d = self.driver()
            d.call.return_value["guest"].pop(missing)
            r = d.status_diagnostic()
            self.assertIsNone(r["gui_interactive"])
            self.assertEqual(r["error"], "gui_status_unknown")
            d.rpc.assert_not_called()
        d = self.driver()
        d.call.return_value["guest"].pop("administrator")
        self.assertFalse(d.status_diagnostic()["maintenance"]["attempt_eligible"])
        d = self.driver()
        d.opened = True
        d.call.return_value["session_id"] = "ours"
        d.call.return_value["lease"] = {}
        r = d.status_diagnostic()
        self.assertFalse(r["maintenance"]["attempt_eligible"])
        d.rpc.assert_not_called()

    def test_fault_and_foreign_owner_do_not_rpc(self):
        d = self.driver()
        d.opened = True
        d.call.return_value["lease"]["occupied"] = True
        d.call.return_value["session_id"] = "other"
        d.status_diagnostic()
        d.rpc.assert_not_called()
        d.call.return_value["session_id"] = "ours"
        d.call.return_value["guest"]["desktop_error"] = "disconnected"
        d.status_diagnostic()
        d.rpc.assert_not_called()

    def test_healthy_preserves_legacy_fields(self):
        d = self.driver()
        r = d.status_diagnostic()
        for key in (
            "vm_id",
            "service_id",
            "controller_url",
            "desktop",
            "administrator",
            "maintenance_source",
            "record_directory",
        ):
            self.assertIn(key, r)

    def test_bad_identity_link_and_error_stay_unknown(self):
        for key, value in [
            ("vm_id", "bad"),
            ("connected", False),
            ("guest_error", "private secret"),
        ]:
            d = self.driver()
            d.call.return_value[key] = value
            r = d.status_diagnostic()
            self.assertEqual(r["error"], "vm_status_unverified")
            self.assertFalse(r["identity_verified"])
            self.assertIsNone(r["connected"])
            self.assertIsNone(r["gui_interactive"])
            self.assertFalse(r["maintenance"]["attempt_eligible"])
            self.assertNotIn("private", json.dumps(r))
            d.open.assert_not_called()


if __name__ == "__main__":
    unittest.main()
