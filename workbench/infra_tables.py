"""复用普通耗时分析的表格，再补充按运行关联的推理原始观测。"""

from workbench.timeline_data import timeline
from workbench.timing_export import tables


def run_tables(run):
    sheets = {}
    if run["session"]:
        try:
            native = timeline("dsh/" + run["session"])
        except (FileNotFoundError, ValueError):
            native = None
        if native:
            sheets = tables(native, include_metrics=False)
    overview = sheets.setdefault("运行概览", [["指标", "值"]])
    updates = {
        "模型接入方式": "自部署模型",
        "主模型请求次数": sum(r.get("purpose")=="agent" for r in run["requests"]) if run["requests"] else None,
        "模型名称": run["model"],
        "自部署服务端指标": "服务采样按实例统计，追踪按 trace ID 关联",
    }
    for row in overview[1:]:
        if row[0] in updates:
            row[1] = updates.pop(row[0])
    overview.extend(updates.items())
    overview.extend(
        [["运行编号", run["id"]], ["部署主机", run["host"]], ["采集档位", run["level"]]]
    )
    requests = [
        [
            "序号",
            "请求 ID",
            "用途",
            "开始 Unix秒",
            "总耗时（毫秒）",
            "首个输出（毫秒）",
            "输入 token",
            "缓存读取 token",
            "输出 token",
            "输出块数",
            "状态",
        ]
    ]
    attempts = [
        [
            "请求序号",
            "尝试",
            "trace ID",
            "服务请求 ID",
            "发送（毫秒）",
            "发完（毫秒）",
            "响应头（毫秒）",
            "响应体结束（毫秒）",
            "失败（毫秒）",
            "HTTP 状态",
            "请求体字符数",
        ]
    ]
    marks = [["请求序号", "请求 ID", "节点", "相对开始（毫秒）"]]
    chunks = [["请求序号", "输出块序号", "与上一块间隔（毫秒）"]]
    for i, r in enumerate(run["requests"], 1):
        m = r.get("marks", {})
        u = r.get("usage", {})
        requests.append(
            [
                i,
                r["id"],
                r.get("purpose"),
                r["ts"] / 1000,
                m.get("end"),
                m.get("first_output"),
                u.get("inputTokens"),
                u.get("cacheReadTokens"),
                u.get("outputTokens"),
                r.get("chunks"),
                r.get("status"),
            ]
        )
        marks.extend([i, r["id"], name, v] for name, v in m.items())
        chunks.extend(
            [i, j, v] for j, v in enumerate(r.get("output_intervals_ms", []), 2)
        )
        for j, a in enumerate(r.get("attempts", []), 1):
            attempts.append(
                [
                    i,
                    j,
                    *[
                        a.get(k)
                        for k in (
                            "trace_id",
                            "server_id",
                            "send",
                            "body_sent",
                            "headers",
                            "body_end",
                            "failed",
                            "status",
                            "body_chars",
                        )
                    ],
                ]
            )
    sheets.update(
        {
            "推理请求": requests,
            "HTTP 尝试": attempts,
            "请求原始节点": marks,
            "客户端输出块": chunks,
        }
    )
    samples = [["采样源", "采样 Unix秒", "指标及标签", "原始值"]]
    for name, source in [("服务", run["service"]), ("设备", run["devices"])]:
        if not source:
            continue
        for r in source["trend"]:
            samples.extend([name, r["ts"] / 1000, k, v] for k, v in r["values"].items())
        for title, kind, fields, headers in [
            (
                "直方图",
                "hist",
                ["n", "mean", "p50", "p95", "p99"],
                ["样本数", "均值", "P50 桶上界", "P95 桶上界", "P99 桶上界"],
            ),
            ("计数增量", "counters", ["delta"], ["增量"]),
            ("瞬时统计", "gauges", ["min", "max", "last"], ["最小", "最大", "最近"]),
        ]:
            sheets[name + title] = [
                ["原始指标", "实例标签", *headers],
                *[
                    [r["name"], r["labels"], *[r.get(k) for k in fields]]
                    for r in source[kind]
                ],
            ]
    sheets["采样序列"] = samples
    sheets["引擎输出"] = [
        [
            "trace ID",
            "进程序号",
            "序号",
            "引擎单调秒",
            "产出 token",
            "调度事件",
            "累计丢样",
        ],
        *[
            [
                r["trace_id"],
                r["source"],
                r["seq"],
                r["ts"],
                r["tokens"],
                str(r["events"]),
                r["dropped_total"],
            ]
            for r in run["engine"]
        ],
    ]
    sheets["服务追踪"] = [
        [
            "trace ID",
            "span ID",
            "父 span",
            "名称",
            "开始 Unix毫秒",
            "结束 Unix毫秒",
            "属性",
            "值",
        ],
        *[
            [
                r["trace_id"],
                r["span_id"],
                r.get("parent"),
                r["name"],
                r["start_ms"],
                r["end_ms"],
                k,
                v,
            ]
            for r in run["traces"]
            for k, v in (list(r["attrs"].items()) or [(None, None)])
        ],
    ]
    return sheets
