import unittest

from workbench.timeline_summary import mark_rechecks, summarize


def row(lane, a, b, name="", **detail):
    return dict(lane=lane, name=name, start=a, end=b, detail=detail)


class SummaryTests(unittest.TestCase):
    def test_wall_clock_excludes_idle_and_counts_parallel_only_once(self):
        rows = [
            row("回合", 0, 9),
            row("GA 工具", 1, 5),
            row("其他工具", 2, 4),
            row("响应流", 4, 6),
            row("回合", 20, 23),
            row("HTTP 往返", 18, 22),
        ]
        self.assertEqual(
            summarize(rows),
            {
                "工具执行": 3,
                "跨类并行": 1,
                "响应流（已记录）": 1,
                "请求与首响应": 2,
                "运行中未细分": 5,
            },
        )

    def test_recheck_requires_observation_in_same_run_and_a_separate_request(self):
        for after, turn, extra, match in [
            ("/r/b", "t", [], True),
            ("/other/b", "t", [], False),
            ("/r/b", "new", [], False),
            ("/r/b", "t", [row("其他工具", 4, 5)], False),
            ("/r/b", "t", [row("对话", 4, 4, "用户消息")], False),
        ]:
            observe = row("GA 工具", 6, 7, "ga_observe", after=after, turn_id=turn)
            rows = [
                row("GA 工具", 0, 1, "ga_act · click", after="/r/a", turn_id="t"),
                row("HTTP 往返", 2, 3, turn_id="t"),
                *extra,
                observe,
            ]
            mark_rechecks(rows)
            self.assertEqual("recheck" in observe["detail"], match)
