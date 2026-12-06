"""只读合并 Codex rollout、客户端日志和按帧关联的 GA 记录。所有时间线位置使用宿主机时钟。"""

from datetime import datetime
import json
import math
import ntpath
import os
from pathlib import Path
import re
import sqlite3
from functools import lru_cache
from workbench.timeline_summary import mark_rechecks, summarize, activity_windows, summary_group

ROOT = Path(__file__).resolve().parents[1]
CODEX = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
def configured_records(filename, default):
    config = ROOT / "state" / filename
    if not config.exists():
        return default
    value = json.loads(config.read_text(encoding="utf-8")).get("records_root")
    if value is None:
        return default
    path = Path(value)
    if not path.is_absolute():
        raise ValueError("记录目录必须为绝对路径")
    return path

RUNS = {"vm": configured_records("runtime.json", ROOT / "data/runs"),
        "host": configured_records("host-mcp.json", ROOT / "data/host_runs")}
RUN_ID = re.compile(r"\d{8}_\d{6}_[0-9a-f]{8}")
FRAME_ID = re.compile(r"[0-9a-f]{32}")
THREAD_ID = re.compile(r"[0-9a-f-]{36}")


def resolved_path(value, *, strict=False):
    """先解析junction/symlink，再统一Windows DOS/UNC扩展路径的等价写法。"""
    path = Path(value).resolve(strict=strict)
    text = str(path)
    if os.name == "nt" and text.startswith("\\\\?\\"):
        if text[4:8].casefold() == "unc\\":
            text = "\\\\" + text[8:]
        elif re.match(r"^[A-Za-z]:\\", text[4:]):
            text = text[4:]
        else:
            raise ValueError("不支持的Windows路径命名空间")
    return Path(text)


def controlled_path(value, root):
    path, base = resolved_path(value), resolved_path(root)
    if not path.is_relative_to(base):
        raise ValueError("文件不在受控目录中")
    return path


def rollout_file(value):
    path = resolved_path(value, strict=True)
    # 固定子目录直接挂在已解析的CODEX根下；不把重定向到外部的sessions当作新许可根。
    base = resolved_path(CODEX, strict=True)
    if not any(path.is_relative_to(base / name) for name in ("sessions", "archived_sessions")):
        raise ValueError("文件不在 Codex 会话目录")
    return path


def database(name):
    return sqlite3.connect(
        resolved_path(CODEX / name).as_uri() + "?mode=ro", uri=True, timeout=2
    )


@lru_cache(maxsize=512)
def scan_ga_calls(filename, modified, size):
    with Path(filename).open(encoding="utf-8") as stream:
        for line in stream:
            try:
                record = json.loads(line)
            except ValueError:
                continue
            payload = record.get("payload") or {}
            item = payload.get("item") or {}
            if item.get("type") == "McpToolCall" and item.get("tool", "").rsplit("__", 1)[-1] in ("ga_act", "ga_observe", "ga_window", "ga_inspect", "ga_exec"):
                return True
            if record.get("type") == "response_item" and payload.get("type") == "function_call" and payload.get("name", "").rsplit("__",1)[-1] in ("ga_act", "ga_observe", "ga_window", "ga_inspect", "ga_exec"):
                return True
    return False


def rollout_has_ga(path):
    try:
        file = rollout_file(path)
        stat = file.stat()
        return scan_ga_calls(str(file), stat.st_mtime_ns, stat.st_size)
    except (OSError, ValueError):
        return False


def meaningful_run(path):
    try:
        steps = json.loads(path.read_text(encoding="utf-8")).get("steps", [])
        return any(step.get("tool") not in ("ga_status", "ga_control", None)
                   and ((step.get("result") or {}).get("frame") or (step.get("result") or {}).get("receipts"))
                   for step in steps)
    except (OSError, ValueError):
        return False


def catalog(kind, query="", include_other=False):
    if kind == "dsh":
        from workbench.timeline_sessions import catalog as dsh_catalog
        return dsh_catalog(query, include_other)
    if kind == "codex":
        with database("state_5.sqlite") as db:
            rows = db.execute(
                "SELECT id,coalesce(nullif(name,''),title),updated_at,rollout_path FROM threads WHERE instr(lower(coalesce(name,'') || title), lower(?)) OR instr(id,?) ORDER BY updated_at DESC LIMIT 500",
                (query, query),
            )
            return [
                dict(key="codex/" + i, title=title or i, time=t) for i, title, t, path in rows
                if include_other or rollout_has_ga(path)
            ]
    root = RUNS[kind]
    return [
        dict(key=f"{kind}/{p.name}", title=p.name, time=p.stat().st_mtime)
        for p in sorted(root.glob("*"), reverse=True)
        if RUN_ID.fullmatch(p.name)
        and query in p.name
        and (p / "session.json").is_file()
        and (include_other or meaningful_run(p / "session.json"))
    ][:100]


def frame_url(kind, run, fid):
    if kind in RUNS and RUN_ID.fullmatch(run) and isinstance(fid, str) and FRAME_ID.fullmatch(fid):
        return f"/frames/{kind}/{run}/{fid}"
    return None


def frame_file(kind, run, fid, asset="screenshot.png"):
    if not frame_url(kind, run, fid):
        raise ValueError("无效截图标识")
    if asset not in ("screenshot.png", "historical_pixels.png"):
        raise ValueError("无效证据类型")
    return controlled_path(RUNS[kind] / run / "frames" / fid / asset, RUNS[kind])


def event(lane, name, start, end, **detail):
    return dict(lane=lane, name=name, start=start, end=max(start, end), detail=detail)


def action_label(args):
    return " → ".join(
        (a.get("key") or a.get("action", ""))
        for a in args.get("actions", [])
        if isinstance(a, dict)
    )


def ga_detail(kind, run, step):
    result, args = step.get("result") or {}, step.get("arguments") or {}
    result = result if isinstance(result, dict) else {}
    args = args if isinstance(args, dict) else {}
    frame = result.get("frame") or {}
    receipts = result.get("receipts") or []
    failure = result.get("error") or {}
    phases = []
    for r in receipts if isinstance(receipts, list) else []:
        if not isinstance(r, dict):
            continue
        item = {
            "动作": r.get("action"),
            "提交事件": r.get("submitted_events"),
            "执行毫秒": round(1000 * r["elapsed_s"], 1) if number(r.get("elapsed_s")) is not None else None,
        }
        if type(r.get("input_sent")) is bool:
            item["输入已发送"] = r["input_sent"]
        if r.get("feedback"):
            item["采样"] = r["feedback"]
        if r.get("stage_ms"):
            item["分段毫秒"] = r["stage_ms"]
        phases.append(item)
    detail = dict(
        before=frame_url(kind, run, args.get("frame_id")),
        after=frame_url(kind, run, frame.get("frame_id")),
        window=(frame.get("window") or {}).get("title"),
        target_title=(result.get("target_window") or {}).get("title"),
        stop_reason=failure.get("message") if isinstance(failure,dict) else None,
        unsent_actions=failure.get("unsent_actions") if isinstance(failure,dict) else None,
        actions=phases,
        feedback=result.get("feedback"),
        bytes=frame.get("image_bytes"),
        original_png_bytes=frame.get("original_png_bytes"),
        image_mime_type=frame.get("image_mime_type"),
        failure=bool(result.get("error")),
        rpc_ms=round(result["rpc_timing"]["duration_s"] * 1000, 1)
        if isinstance(result.get("rpc_timing"), dict) and number(result["rpc_timing"].get("duration_s")) is not None
        else None,
    )
    if step.get("tool") == "ga_inspect" and result.get("kind") == "historical_frame_crop":
        source = frame_url(kind, run, result.get("source_frame_id"))
        size, box = result.get("source_size_px"), result.get("source_box_px_ltrb")
        if valid_crop(size, box):
            detail["inspection"] = dict(source=source, size=size, box=box, historical=True)
            detail["before"] = None
    if step.get("tool") == "ga_status" and result.get("target") == "vm":
        # 只展示能改变操作路径的状态；不要把执行器原始环境或身份信息送进回放。
        for key in ("identity_verified", "gui_interactive", "vm_occupied", "evidence_window_supported"):
            if type(result.get(key)) is bool:
                detail[key] = "是" if result[key] else "否"
    if step.get("tool") == "ga_recall" and type(result.get("hit_count")) is int:
        detail["hit_count"] = result["hit_count"]
    if step.get("tool") == "ga_capabilities":
        detail["capabilities"] = capability_detail(kind, args, result)
    pixel = result.get("pixel_observation")
    if isinstance(pixel, dict):
        detail["pixel_observation"] = {k: pixel[k] for k in (
            "samples", "requested_ms", "first_sample_after_input_ms", "latest_sample_after_input_ms", "history_omitted") if k in pixel}
        history = pixel.get("historical")
        if isinstance(history, dict) and valid_crop(history.get("source_size_px"), history.get("source_box_px_ltrb")):
            current = frame_url(kind, run, frame.get("frame_id"))
            detail["pixel_observation"]["historical"] = dict(
                image=current + "/historical" if current else None,
                box=history["source_box_px_ltrb"], size=history["source_size_px"],
                after_input_ms=number(history.get("after_input_ms")),
                current_source=current if history["source_size_px"] == frame.get("size") else None)
    return detail


def valid_crop(size, box):
    return (isinstance(size, list) and len(size) == 2
            and all(type(n) is int and 0 < n <= 16384 for n in size)
            and isinstance(box, list) and len(box) == 4
            and all(type(n) is int for n in box)
            and 0 <= box[0] < box[2] <= size[0] and 0 <= box[1] < box[3] <= size[1])


def capability_detail(kind, args, result):
    """只给页面所请求的事实与关系；账号、SID、原始环境和任意路径不进入API。"""
    context = result.get("execution_context") or {}
    relation = context.get("interactive_user_relation")
    requests = {}
    for field, fact_kind, pattern in (("extensions", "extension", r"\.[A-Za-z0-9_+-]{1,64}"),
                                      ("applications", "application", r"[\w .()+-]{1,120}\.[eE][xX][eE]")):
        items = args.get(field)
        for q in (items[:16] if isinstance(items, list) else []):
            if isinstance(q, str) and re.fullmatch(pattern, q):
                requests[fact_kind, q.casefold()] = q
    statuses = {"association_found", "no_association_in_scope", "executable_resolved", "not_found_in_scope", "unknown"}
    facts = []
    for fact in (result.get("facts") or [])[:16]:
        if not isinstance(fact, dict):
            continue
        query = fact.get("query")
        key = fact.get("kind"), query.casefold() if isinstance(query, str) else ""
        if key not in requests:
            continue
        resolved = fact.get("resolved") or {}
        executable = fact.get("open_executable") or resolved.get("executable")
        facts.append(dict(kind=key[0], query=requests[key],
                          status=fact.get("status") if fact.get("status") in statuses else "unknown",
                          executable=ntpath.basename(executable) if isinstance(executable, str) else None,
                          scope="machine" if fact.get("scope") == "machine" else "execution_user" if key[0] == "extension" else "bounded_program_search",
                          launch_verified=fact.get("launch_verified") is True))
    return dict(target=result.get("target") if result.get("target") in ("host", "vm") else kind,
                status=result.get("status") if result.get("status") in ("ok", "unsupported") else "unknown",
                user_relation=relation if relation in ("same_user_verified", "different_user_verified", "unknown") else "unknown",
                observed_unix=number(result.get("observed_unix")),
                requested_count=len(requests), facts=facts)


def number(value):
    return value if type(value) in (int, float) and math.isfinite(value) else None


def read_run(kind, run):
    if kind not in RUNS or not RUN_ID.fullmatch(run):
        raise ValueError("无效运行标识")
    path = controlled_path(RUNS[kind] / run / "session.json", RUNS[kind])
    return json.loads(path.read_text(encoding="utf-8"))


def ga_events(kind, run):
    value = read_run(kind, run)
    events = []
    for step in value.get("steps", []):
        end = number(step.get("time"))
        label = action_label(step.get("arguments") or {})
        details = ga_detail(kind, run, step)
        if step.get("error"):
            details.update(status="failed")
        if end is None:
            # 不把文件mtime、相邻步骤或会话开始时间冒充该事件的时间。
            events.append(dict(lane="GA 工具", name=step.get("tool", "未知工具"),
                               start=None, end=None, detail=details))
            continue
        events.append(
            event(
                "GA 工具",
                step.get("tool", "未知工具") + (" · " + label if label else ""),
                end - max(0, number(step.get("elapsed_s")) or 0),
                end,
                **details,
            )
        )
    return run, events


def frame_run(result):
    # 只使用本仓库 records 根目录内的已知 frame 路径，不信任日志里的任意绝对路径。
    for value in tool_payloads(result):
        frame = value.get("frame")
        if not isinstance(frame, dict) or not isinstance(frame.get("image"), str):
            continue
        path = Path(frame["image"])
        if not path.is_absolute():
            continue
        for kind, root in RUNS.items():
            try:
                relative = controlled_path(path, root).relative_to(resolved_path(root))
            except (OSError, ValueError):
                continue
            if len(relative.parts) != 4:
                continue
            run, directory, fid, filename = relative.parts
            if (directory == "frames" and filename == "screenshot.png"
                    and frame_url(kind, run, fid) and fid == frame.get("frame_id")):
                return kind, run, fid
    return None


def tool_payloads(result):
    if not isinstance(result, dict):
        return
    pending = [result]
    for _ in range(8):
        if not pending:
            break
        value = pending.pop(0)
        yield value
        content = value.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if not isinstance(part, dict) or part.get("type") != "text" or not isinstance(part.get("text"), str):
                continue
            # DSH 会给失败结果加前缀，并在保留的 JSON 后写入图片省略说明。
            raw = part["text"].strip().removeprefix("Error: ")
            raw = raw.partition("\n[image unavailable:")[0]
            try:
                child = json.loads(raw)
            except ValueError:
                continue
            if isinstance(child, dict):
                pending.append(child)


def tool_value(result):
    """从有界 MCP 文本封装中取元数据。"""
    fields = ("frame", "facts", "source_frame_id", "pixel_observation", "identity_verified", "receipts", "error")
    return next((value for value in tool_payloads(result) if any(k in value for k in fields)), {})


def request_identity(body):
    # submission.id/turn.id 是回合标识，不能作为请求或重试标识。
    return tuple(sorted({(field.replace("_", "."), value) for field, value in re.findall(
        r'\b(request[._]id|request_id|attempt[._]id|attempt_id)="?([\w-]+)', body)}))


def http_events(thread):
    targets = (
        "codex_http_client::request",
        "codex_http_client::client",
        "codex_core::stream_events_utils",
    )
    events, active = [], {}
    with database("logs_2.sqlite") as db:
        rows = db.execute(
            "SELECT ts,ts_nanos,target,feedback_log_body FROM logs WHERE thread_id=? AND target IN (?,?,?) ORDER BY ts,ts_nanos,id",
            (thread, *targets),
        )
        for sec, nanos, target, body in rows:
            t = sec + nanos / 1e9
            turn = re.search(r'turn\.id="?([\w-]+)', body)
            if not turn:
                continue
            turn_id = turn[1]
            identity = request_identity(body)
            key = turn_id, identity
            message = body.rsplit("}: ", 1)[-1]
            if (
                target == targets[0]
                and "Compressed request body" in message
                and "stream_responses_api" in body
            ):
                numbers = dict(
                    (k, int(v))
                    for k, v in re.findall(
                        r"(pre_compression_bytes|post_compression_bytes|compression_duration_ms)=(\d+)",
                        message,
                    )
                )
                dur = numbers.get("compression_duration_ms", 0) / 1000
                events.append(event("请求准备", "压缩请求体", t - dur, t, **numbers))
                prior = active.get(key, {})
                if prior.get("ambiguous") or "compressed" in prior or "headers" in prior:
                    if not prior.get("ambiguous"):
                        events.append(event("关联说明", "请求关联不确定", t, t,
                            association="ambiguous", explanation="同一关联键存在重叠请求；未猜配HTTP及响应流耗时"))
                    active[key] = {"ambiguous": True}
                else:
                    active[key] = {"compressed": t, "sizes": numbers}
            elif (
                target == targets[1]
                and re.search(
                    r"Request completed method=POST url=\S*/responses(?:\s|\?)", message
                )
                and "compressed" in active.get(key, {})
            ):
                start = active[key].pop("compressed")
                status = re.search(r"\bstatus=(\d+)", message)
                events.append(
                    event(
                        "HTTP 往返",
                        "压缩结束 → 收到响应头",
                        start,
                        t,
                        http_status=status[1] if status else None,
                        turn_id=turn_id,
                        association="exact_request_id" if identity else "single_pending_in_turn",
                        **active[key]["sizes"],
                    )
                )
                if status and status[1].startswith("2"):
                    active[key]["headers"] = t
            elif (
                target == targets[2]
                and "Output item item_type=" in message
                and "headers" in active.get(key, {})
            ):
                start = active[key].pop("headers")
                output = re.search(r'item_type="(\w+)"', message)
                events.append(
                    event(
                        "响应流",
                        "响应头 → 首个已记录输出项",
                        start,
                        t,
                        output=output[1] if output else None,
                    )
                )
    return events


def codex_events(thread):
    if not THREAD_ID.fullmatch(thread):
        raise ValueError("无效会话标识")
    with database("state_5.sqlite") as db:
        row = db.execute(
            "SELECT coalesce(nullif(name,''),title),rollout_path FROM threads WHERE id=?",
            (thread,),
        ).fetchone()
    if not row:
        raise FileNotFoundError("找不到会话")
    file = rollout_file(row[1])
    events, runs, turns = [], {}, {}
    with file.open(encoding="utf-8") as stream:
        for line in stream:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            p = rec.get("payload", {})
            typ = p.get("type")
            if rec["type"] == "token_usage_record":
                usage = p.get("usage") or {}
                t = datetime.fromisoformat(rec["timestamp"]).timestamp()
                events.append(
                    event(
                        "Token",
                        "本次模型用量",
                        t,
                        t,
                        **{
                            k: usage[k]
                            for k in (
                                "input_tokens",
                                "cached_input_tokens",
                                "output_tokens",
                                "reasoning_output_tokens",
                            )
                            if k in usage
                        },
                    )
                )
            if rec["type"] != "event_msg":
                continue
            if typ == "task_started":
                turns[p.get("turn_id")] = datetime.fromisoformat(
                    rec["timestamp"]
                ).timestamp()
            if typ == "task_complete" and p.get("turn_id") in turns:
                events.append(
                    event(
                        "回合",
                        "用户回合",
                        turns.pop(p["turn_id"]),
                        datetime.fromisoformat(rec["timestamp"]).timestamp(),
                    )
                )
            if (
                typ != "item_completed"
                or p.get("started_at_ms") is None
                or p.get("completed_at_ms") is None
            ):
                continue
            it = p.get("item") or {}
            k = it.get("type")
            start, end = p["started_at_ms"] / 1000, p["completed_at_ms"] / 1000
            if k not in (
                "McpToolCall",
                "CommandExecution",
                "UserMessage",
                "AgentMessage",
                "WebSearch",
                "DynamicToolCall",
            ):
                continue
            if k in ("UserMessage", "AgentMessage"):
                events.append(
                    event(
                        "对话",
                        "用户消息" if k == "UserMessage" else "agent 消息",
                        start,
                        end,
                    )
                )
                continue
            args = it.get("arguments") or {}
            label = action_label(args) if isinstance(args, dict) else ""
            name = it.get("tool") or k
            tool = name.rsplit("__", 1)[-1]
            info = {"status": it.get("status"), "call_id": it.get("id"), "turn_id": p.get("turn_id")}
            match = frame_run(it.get("result")) if k == "McpToolCall" else None
            if match:
                kind, run, fid = match
                if (kind, run) not in runs:
                    try:
                        steps = read_run(kind, run).get("steps", [])
                    except (OSError, ValueError):
                        steps = []
                    runs[kind, run] = {
                        (s.get("result") or {}).get("frame", {}).get("frame_id"): s
                        for s in steps
                    }
                step = runs[kind, run].get(fid)
                info.update(
                    ga_detail(kind, run, step)
                    if step
                    else {"after": frame_url(kind, run, fid)}
                )
            elif k == "McpToolCall" and tool in ("ga_inspect", "ga_capabilities"):
                value = tool_value(it.get("result"))
                kind, run = value.get("target", "vm"), ""
                fid = value.get("source_frame_id")
                if fid:
                    for (known_kind, known_run), steps_by_frame in runs.items():
                        if fid in steps_by_frame:
                            kind, run = known_kind, known_run
                            break
                info.update(ga_detail(kind, run, dict(tool=tool, result=value, arguments=args)))
            events.append(
                event(
                    "GA 工具" if tool.startswith("ga_") else "其他工具",
                    name + (" · " + label if label else ""),
                    start,
                    end,
                    **info,
                )
            )
    try:
        events.extend(http_events(thread))
    except (OSError, sqlite3.Error):
        pass
    return row[0] or thread, events


def timeline(key):
    kind, identifier = key.split("/", 1)
    if kind == "codex":
        title, rows = codex_events(identifier)
    elif kind == "dsh":
        from workbench.timeline_sessions import events as dsh_events
        title, rows = dsh_events(identifier)
    else:
        title, rows = ga_events(kind, identifier)
    unlocated = [r for r in rows if r["start"] is None]
    rows = [r for r in rows if r["start"] is not None]
    rows.sort(key=lambda r: (r["start"], -r["end"]))
    mark_rechecks(rows)
    if kind == "dsh":
        for row in rows:
            group = summary_group(row)
            if group and group != "回合":
                row["summary_group"] = group
    activity = activity_windows(rows)
    if not activity["available"] and kind in RUNS:
        activity = activity_windows([{**r, "lane":"回合"} for r in rows if r["lane"] == "GA 工具"])
        activity["basis"] = "tools_only"
    return {"key": key, "title": title, "events": rows, "unlocated_events": unlocated,
            "breakdown": summarize(rows), "activity": activity}
