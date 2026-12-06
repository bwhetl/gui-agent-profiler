"""Read recorded agent runtime boundaries without guessing unmeasured network or server stages."""
import io
import json
import os
import re
from functools import lru_cache
from pathlib import Path

import zstandard

ACTION_TYPES = frozenset((
    'click', 'drag', 'scroll', 'hover', 'wait', 'press_key', 'type_text', 'fill_text',
    'activate', 'maximize', 'minimize', 'restore', 'move_resize',
))


def failure_message(message, result, arguments):
    error = result.get('error')
    reason = error.get('message') if isinstance(error, dict) else error
    if not reason:
        for part in message.get('content', []):
            if not isinstance(part, dict) or part.get('type') != 'text':
                continue
            raw = part.get('text')
            if isinstance(raw, str) and raw.startswith('Error: '):
                line = raw[len('Error: '):].strip().partition('\n')[0]
                if line and not line.startswith(('{', '[')):
                    reason = line
                    break
    if not isinstance(reason, str) or not reason.strip():
        return None
    # 仅展示错误说明。输入文本、脚本、地址和认证值不属于诊断证据。
    actions = arguments.get('actions')
    for field in [arguments, *(actions if isinstance(actions, list) else [])]:
        if not isinstance(field, dict):
            continue
        for key in ('text', 'script', 'cwd'):
            value = field.get(key)
            if isinstance(value, str) and value:
                reason = reason.replace(value, '[已省略]')
    reason = re.sub(r'(?i)(?:https?|wss?)://[^\s<>，。；]+', '[地址已省略]', reason)
    reason = re.sub(r'''(?i)(?:[a-z]:[\\/]|\\\\)[^\r\n<>"'，。；]*''', '[路径已省略]', reason)
    reason = re.sub(r'''(?i)((?:token|api[-_ ]?key|password|secret)["']?\s*[:=]\s*)(?:"[^"]*"|'[^']*'|[^\s,;，。；]+)''', r'\1[认证已省略]', reason)
    reason = re.sub(r'(?i)\bBearer\s+[\w.+/=-]+', 'Bearer [认证已省略]', reason)
    return ' '.join(reason.split())[:500] or None


def ga_call_detail(request, message, tool):
    from workbench.timeline_data import frame_run, ga_detail, tool_value

    arguments = request.get('arguments')
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            arguments = None
    if not isinstance(arguments, dict):
        arguments = {}
    result = tool_value(message)
    match = frame_run(result)
    failed = bool(message.get('isError') or result.get('error'))
    if match:
        kind, run, _ = match
        detail = ga_detail(kind, run, {'tool': tool, 'arguments': arguments, 'result': result})
    elif failed:
        receipt_result = {k: result[k] for k in ('receipts', 'error') if k in result}
        detail = ga_detail(None, '', {'tool': tool, 'result': receipt_result})
    else:
        detail = {}
    if failed:
        action_rows = arguments.get('actions')
        action_rows = action_rows if isinstance(action_rows, list) else [arguments]
        requested = [row['action'] for row in action_rows if isinstance(row, dict)
                     and isinstance(row.get('action'), str) and row['action'] in ACTION_TYPES]
        error = result.get('error')
        sent = [receipt.get('输入已发送') for receipt in detail.get('actions', [])]
        declared = error.get('task_input_sent') if isinstance(error, dict) else None
        if True in sent or declared is True:
            input_sent = True
        elif declared is False or (sent and all(value is False for value in sent)):
            input_sent = False
        else:
            input_sent = None
        detail.update(requested_actions=requested, input_sent=input_sent, status='failed',
                      stop_reason=failure_message(message, result, arguments))
    return detail


def session_root():
    configured = os.environ.get('GAP_AGENT_HOME') or os.environ.get('DSH_HOME')
    if configured:
        return Path(configured) / 'sessions'
    env_runs = os.environ.get('GAP_SELFHOSTED_RUNS') or os.environ.get('GA_DSH_RUNS')
    root = Path(env_runs).parent if env_runs else (Path(__file__).resolve().parents[1] / 'examples/sample_agent_runs')
    pointer = root / 'active-runtime.json'
    if pointer.is_file():
        return Path(json.loads(pointer.read_text(encoding='utf8'))['home']) / 'sessions'
    return root / 'home/sessions'


def files():
    root = session_root()
    return sorted((p for p in root.glob('*/session-*/session.v4.jsonl*')
                   if p.resolve().is_relative_to(root.resolve())), key=lambda p: p.stat().st_mtime, reverse=True)


@lru_cache(maxsize=256)
def records(filename, modified, size):
    path = Path(filename)
    raw = path.open('rb')
    try:
        stream = zstandard.ZstdDecompressor().stream_reader(raw, read_across_frames=True) if path.suffix == '.zstd' else raw
        with io.TextIOWrapper(stream, encoding='utf-8') as text:
            result = []
            total = 0
            for line in text:
                total += len(line)
                if total > 64 * 1024 * 1024:
                    raise ValueError('DSH 会话超过读取上限')
                if line.strip():
                    result.append(json.loads(line))
            return result
    finally:
        raw.close()


def read(path):
    stat = path.stat()
    return records(str(path), stat.st_mtime_ns, stat.st_size)


def has_ga(rows):
    return any(r.get('type') == 'tool/call' and r.get('data', {}).get('name', '').rsplit('__', 1)[-1] in ('ga_act','ga_observe','ga_window','ga_inspect','ga_exec') for r in rows)


def catalog(query='', include_other=False):
    result = []
    for path in files():
        try:
            rows = read(path)
            active = has_ga(rows)
            if not active and not include_other:
                continue
            title = next((r['data']['title'] for r in reversed(rows) if r.get('type') == 'session/title'), path.parent.name)
            if query.casefold() not in (title + path.parent.name).casefold():
                continue
            result.append(dict(key='dsh/' + path.parent.name, title=title, time=path.stat().st_mtime, has_ga=active))
            if len(result) == 100:
                break
        except (OSError, ValueError, zstandard.ZstdError):
            continue
    return result


def events(identifier):
    from workbench.timeline_data import event
    paths = [p for p in files() if p.parent.name == identifier]
    if len(paths) != 1:
        raise ValueError('DSH 会话不存在或标识不唯一')
    rows = read(paths[0])
    output, turns, steps, calls = [], {}, {}, {}
    title = identifier
    for row in rows:
        data = row.get('data', {})
        stamp = row.get('time')
        typ = row.get('type')
        if typ == 'session/title':
            title = data.get('title', title)
        if not isinstance(stamp, (int, float)):
            continue
        at = stamp / 1000
        key = (data.get('turn'), data.get('step'))
        if typ == 'turn/start':
            turns[data.get('turn')] = at
        elif typ == 'turn/end' and data.get('turn') in turns:
            output.append(event('回合', 'DSH 执行回合', turns.pop(data['turn']), at, turn_id=data['turn']))
        elif typ == 'step/start':
            steps[key] = at
        elif typ == 'assistant/message' and key in steps:
            output.append(event('模型调用', '模型步骤 → 返回消息', steps.pop(key), at,
                                meaning='DSH 步骤开始至助手消息记录，含请求准备、传输与生成；没有服务端分段证据。'))
        elif typ == 'tool/call':
            calls[data.get('callId')] = (at, data)
        elif typ == 'tool/result':
            message = data.get('message', {})
            call = calls.pop(message.get('toolCallId'), None)
            if call:
                start, request = call
                name = request.get('name', '工具')
                tool = name.rsplit('__', 1)[-1]
                lane = 'GA 工具' if tool.startswith('ga_') else '其他工具'
                detail = dict(call_id=message.get('toolCallId'),
                              status='failed' if message.get('isError') else 'completed', turn_id=request.get('turn'))
                if lane == 'GA 工具':
                    detail.update(ga_call_detail(request, message, tool))
                output.append(event(lane, name, start, at, **detail))
    for start, request in calls.values():
        name = request.get('name', '工具')
        output.append(event('GA 工具' if name.rsplit('__', 1)[-1].startswith('ga_') else '其他工具', name,
                            start, start, end_known=False, meaning='没有对应结束记录，时长未知'))
    from workbench.timeline_client import enrich
    return title, enrich(identifier, output, session_root().parent / 'logs/client-timing')
