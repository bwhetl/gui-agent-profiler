"""生成 Grafana file provisioning 可读取的历史实验看板。"""

import argparse
import json
from pathlib import Path

DS = {"type": "grafana-postgresql-datasource", "uid": "ga-history-pg"}
RUN = "run_id=${run:sqlstring}"
WINDOW = "$__timeFilter(p.at)"


def dashboard(uid, title, panels, variables=()):
    return dict(
        uid=uid,
        title=title,
        schemaVersion=39,
        version=1,
        editable=False,
        tags=["推理实验"],
        time={"from": "now-5m", "to": "now"},
        timezone="browser",
        templating={"list": list(variables)},
        panels=panels,
        graphTooltip=0,
    )


def panel(pid, title, query, pos, kind="table", unit=None, overrides=(), desc=""):
    defaults = {"unit": unit} if unit else {}
    if kind == "table":
        defaults["custom"] = {"minWidth": 85}
    options = (
        {"showHeader": True, "cellHeight": "sm"}
        if kind == "table"
        else {
            "legend": {
                "showLegend": True,
                "displayMode": "list",
                "placement": "bottom",
            },
            "tooltip": {"mode": "multi"},
        }
    )
    return dict(
        id=pid,
        type=kind,
        title=title,
        description=desc,
        datasource=DS,
        gridPos=dict(zip(("x", "y", "w", "h"), pos)),
        options=options,
        fieldConfig={"defaults": defaults, "overrides": list(overrides)},
        targets=[
            dict(
                refId="A",
                datasource=DS,
                rawQuery=True,
                rawSql=query,
                format="time_series" if kind == "timeseries" else "table",
                editorMode="code",
            )
        ],
    )


def field(name, *properties):
    return {
        "matcher": {"id": "byName", "options": name},
        "properties": [{"id": k, "value": v} for k, v in properties],
    }


def link(name, url, title):
    return field(name, ("links", [{"title": title, "url": url}]))


def metric(pid, title, name, pos, unit, device=False):
    legend = "concat('引擎 ',s.labels->>'engine')"
    if device:
        legend = "'die ' || (s.labels->>'id')"
    query = f"""SELECT p.at AS time, p.value AS value, {legend} AS metric
FROM ga_point p JOIN ga_series s USING(run_id,series)
WHERE p.{RUN} AND s.name='{name}' AND {WINDOW} ORDER BY p.at"""
    return panel(pid, title, query, pos, "timeseries", unit)


def build():
    detail = "/d/ga-inference-run/run"
    detail_link = (
        detail
        + "?var-run=${__data.fields.id:percentencode}&from=${__data.fields.start_ms}&to=${__data.fields.end_ms}"
    )
    hidden = [field(n, ("custom.hidden", True)) for n in ("id", "start_ms", "end_ms")]
    overview = """SELECT concat_ws(' · ',r.host,r.task,r.variant) AS "实验",r.hardware AS "硬件",r.tp AS "TP",r.score AS "得分",
round(extract(epoch from finished-started),1) AS "用时 (s)",count(q.id) AS "请求",
count(q.id) FILTER(WHERE purpose='agent') AS "主任务",round(avg(output_tokens) FILTER(WHERE purpose='agent'),1) AS "平均输出 token",
r.model AS "模型",r.trace AS "Trace",r.concurrency AS "回放并发",r.copies AS "副本",r.speed AS "回放倍率",r.cache AS "缓存初态",
r.id, floor(extract(epoch from started)*1000)::bigint start_ms,ceil(extract(epoch from finished)*1000)::bigint end_ms
FROM ga_run r LEFT JOIN ga_requests q ON q.run_id=r.id GROUP BY r.id ORDER BY started DESC"""
    index = dashboard(
        "ga-inference-history",
        "模型推理 · 实验列表",
        [
            panel(
                1,
                "历史实验",
                overview,
                (0, 0, 24, 5),
                overrides=[
                    link("实验", detail_link, "查看这轮实验"),
                    field("实验", ("custom.width", 210)),
                    *hidden,
                ],
                desc="点击实验名称进入实际采集时段。平均输出只统计主任务。",
            )
        ],
    )
    index["timepicker"] = {"hidden": True}
    comparison = """SELECT concat_ws(' · ',r.host,r.variant) AS "实验",sum(output_tokens) AS "全部输出 token",
round((sum(output_tokens)/nullif(extract(epoch from finished-started),0))::numeric,2) AS "全程吞吐 (tok/s)",
round((percentile_cont(.95) within group(order by (marks->>'first_output')::float8) filter(where purpose='agent'))::numeric,1) AS "首输出 P95 (ms)",
round((percentile_cont(.95) within group(order by tpot_ms) filter(where purpose='agent'))::numeric,2) AS "TPOT P95 (ms)",
count(tpot_ms) filter(where purpose='agent') AS "TPOT 样本"
FROM ga_run r LEFT JOIN ga_requests q ON r.id=q.run_id GROUP BY r.id ORDER BY started DESC"""
    index["panels"].append(
        panel(
            2,
            "吞吐与尾延迟",
            comparison,
            (0, 5, 24, 5),
            desc="全程吞吐以实验墙钟用时为分母。首输出从客户端请求开始计时。TPOT 按可关联的主请求统计。",
        )
    )
    var = dict(
        name="run", type="textbox", hide=2, current={"text": "", "value": ""}, query=""
    )
    reqs = f" FROM ga_requests WHERE {RUN}"
    general = f"""SELECT r.host AS "主机",r.hardware AS "硬件",r.tp AS "TP",r.score AS "得分",
round(extract(epoch FROM finished-started),2) AS "实验用时 (s)", count(q.id) AS "全部请求",
count(q.id) FILTER(WHERE purpose='agent') AS "主任务",count(q.id) FILTER(WHERE purpose='session-title') AS "标题",
count(decode_s) AS "已关联 Decode", r.variant AS "方案" FROM ga_run r LEFT JOIN ga_requests q ON q.run_id=r.id
WHERE r.id=${{run:sqlstring}} GROUP BY r.id"""
    panels = [panel(1, "实验概览", general, (0, 0, 24, 4))]
    outputs = (
        'SELECT input_tokens AS "输入 token",output_tokens AS "输出 token",decode_s AS "Decode (s)"'
        + reqs
        + " AND purpose='agent' ORDER BY input_tokens, seq"
    )
    panels.append(
        panel(
            2,
            "输出长度与 Decode 耗时",
            outputs,
            (0, 4, 15, 8),
            "xychart",
            overrides=[
                field("Decode (s)", ("unit", "s"), ("custom.axisPlacement", "right"))
            ],
        )
    )
    panels.append(
        panel(
            3,
            "TPOT",
            'SELECT input_tokens AS "输入 token",tpot_ms AS "ms/token"'
            + reqs
            + " AND purpose='agent' ORDER BY input_tokens, seq",
            (15, 4, 9, 8),
            "xychart",
            "ms",
        )
    )
    for chart in panels[1:]:
        chart["options"]["mapping"] = "auto"
        chart["fieldConfig"]["overrides"].append(field("输入 token", ("unit", "short")))
        chart["fieldConfig"]["defaults"]["custom"] = {
            "show": "points+lines",
            "pointSize": {"fixed": 5},
        }
    panels.extend(
        [
            metric(
                4,
                "KV cache 池占用",
                "vllm:kv_cache_usage_perc",
                (0, 12, 12, 7),
                "percentunit",
            ),
            metric(
                5,
                "AI Core 利用率",
                "npu_chip_info_utilization",
                (12, 12, 12, 7),
                "percent",
                True,
            ),
            metric(
                6,
                "HBM 已用容量",
                "npu_chip_info_hbm_used_memory",
                (0, 19, 12, 7),
                "mbytes",
                True,
            ),
            metric(
                7,
                "HBM 带宽利用率",
                "npu_chip_info_hbm_bandwidth_utilization",
                (12, 19, 12, 7),
                "percent",
                True,
            ),
        ]
    )
    request_sql = (
        """SELECT seq AS "序号",purpose AS "用途",input_tokens AS "输入 token",output_tokens AS "输出 token",
round(prefill_s::numeric,3) AS "Prefill (s)", round(decode_s::numeric,3) AS "Decode (s)",round(tpot_ms::numeric,2) AS "TPOT (ms)",
round((marks->>'first_output')::numeric,1) AS "客户端首输出 (ms)",status AS "状态", id AS "请求 ID",
floor(extract(epoch from at)*1000)::bigint start_ms,ceil(extract(epoch from ended)*1000)::bigint end_ms"""
        + reqs
        + " ORDER BY seq"
    )
    window = (
        detail
        + "?var-run=${run:percentencode}&from=${__data.fields.start_ms}&to=${__data.fields.end_ms}"
    )
    panels.append(
        panel(
            8,
            "逐请求明细",
            request_sql,
            (0, 26, 24, 12),
            overrides=[link("序号", window, "查看同期设备与 KV 采样"), *hidden[1:]],
            desc="服务端阶段耗时来自专用实例的单完成窗口；空值表示无法归属。点击序号查看请求窗口。",
        )
    )
    run = dashboard("ga-inference-run", "模型推理 · 单次实验", panels, [var])
    run["links"] = [
        dict(type="link", title="全部实验", url="/d/ga-inference-history/history")
    ]
    return index, run


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    dest = parser.parse_args().directory
    dest.mkdir(parents=True, exist_ok=True)
    for board in build():
        (dest / (board["uid"] + ".json")).write_text(
            json.dumps(board, ensure_ascii=False, indent=2), encoding="utf8"
        )
