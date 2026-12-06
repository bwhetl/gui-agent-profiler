import unittest
from unittest.mock import patch

from workbench.infra_tables import run_tables


class InfraTableTests(unittest.TestCase):
    def test_shared_session_tables_and_request_boundaries(self):
        request = {
            "id": "r",
            "ts": 1400,
            "purpose": "agent",
            "marks": {"end": 8.2},
            "attempts": [{"send": 1, "failed": 6}, {"send": 7, "status": 200}],
        }
        run = {
            "id": "example",
            "session": "session-1",
            "model": "example",
            "host": "local",
            "level": "detail",
            "service": None,
            "devices": None,
            "requests": [request],
            "engine": [],
            "traces": [],
        }
        with patch(
            "workbench.infra_tables.timeline",
            return_value={
                "key": "dsh/session-1",
                "events": [],
                "title": "任务",
                "activity": {},
                "breakdown": {},
            },
        ):
            sheets = run_tables(run)
        self.assertIn("工具调用明细", sheets)
        self.assertEqual(dict(sheets["运行概览"][1:])["主模型请求次数"], 1)
        self.assertEqual(sheets["推理请求"][1][3:6], [1.4, 8.2, None])
        self.assertEqual([r[1] for r in sheets["HTTP 尝试"][1:]], [1, 2])
        self.assertEqual(sheets["HTTP 尝试"][1][-3:-1], [6, None])
        self.assertEqual(sheets["请求原始节点"][1], [1, "r", "end", 8.2])
