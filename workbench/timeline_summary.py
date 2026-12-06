"""按墙钟拆分已完成回合，并找出有独立请求证据的动作后复查。"""

from collections import Counter, defaultdict

GROUPS = {
    "模型调用": "模型调用（含传输与生成）",
    "请求准备": "请求与首响应",
    "HTTP 往返": "请求与首响应",
    "响应流": "响应流（已记录）",
    "GA 工具": "工具执行",
    "其他工具": "工具执行",
    "等待首段内容": "等待首段内容",
    "请求收尾": "请求收尾",
    "步骤衔接": "步骤衔接",
    "请求边界缺失": "请求阶段边界缺失",
}


def summary_group(row):
    detail = row.get("detail", {})
    if detail.get("summary_ignore"):
        return None
    lane = row["lane"]
    return "回合" if lane == "回合" else detail.get("summary_group") or GROUPS.get(lane)


def summarize(rows):
    # 在同一时刻先累计前一段，再一起处理边界；并行工具不会叠加时长。
    boundaries = defaultdict(Counter)
    for row in rows:
        group = summary_group(row)
        if group and row["end"] > row["start"]:
            boundaries[row["start"]][group] += 1
            boundaries[row["end"]][group] -= 1
    active, seconds = Counter(), Counter()
    last = 0
    for at, changes in sorted(boundaries.items()):
        if active["回合"] > 0:
            groups = [k for k, n in active.items() if n > 0 and k != "回合"]
            group = (
                groups[0]
                if len(groups) == 1
                else ("跨类并行" if groups else "运行中未细分")
            )
            seconds[group] += at - last
        active.update(changes)
        last = at
    return dict(seconds)


def mark_rechecks(rows):
    previous = None
    requests = []
    for row in rows:
        lane, name, detail = row["lane"], row["name"], row["detail"]
        if lane == "HTTP 往返":
            if previous and row["start"] >= previous["end"]:
                requests.append(row)
            continue
        if lane in ("其他工具", "回合") or (lane == "对话" and name == "用户消息"):
            previous, requests = None, []
        if lane != "GA 工具":
            continue
        after = detail.get("after")
        if previous and name == "ga_observe" and after and requests:
            prior = previous["detail"]
            intervening = [
                r
                for r in requests
                if r["end"] <= row["start"]
                and r["detail"].get("turn_id") == detail.get("turn_id")
            ]
            if (
                prior["after"].rpartition("/")[0] == after.rpartition("/")[0]
                and prior.get("turn_id")
                and prior["turn_id"] == detail.get("turn_id")
                and intervening
            ):
                detail["recheck"] = {
                    "action": previous["name"],
                    "frame": prior["after"],
                    "seconds": row["end"] - previous["end"],
                    "http_seconds": sum(r["end"] - r["start"] for r in intervening),
                    "requests": len(intervening),
                }
        previous = (
            row if after and name.split(" · ")[0] in ("ga_act", "ga_window") else None
        )
        requests = []


def activity_windows(rows):
    if not any(r["lane"] == "回合" and r["end"] > r["start"] for r in rows):
        return {"available": False, "segments": [], "idle_seconds": None}
    # 保留所有已知事件，包括回合外的工具或请求；只压缩未覆盖的间隔。
    intervals = sorted((r["start"], r["end"]) for r in rows if r["end"] >= r["start"])
    merged = []
    for start, end in intervals:
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(end, merged[-1][1])
        else:
            merged.append([start, end])
    elapsed = 0
    segments = []
    for start, end in merged:
        segments.append({"start": start, "end": end, "offset": elapsed})
        elapsed += end - start
    return {"available": True, "segments": segments, "active_seconds": elapsed,
            "idle_seconds": max(0, merged[-1][1] - merged[0][0] - elapsed)}
