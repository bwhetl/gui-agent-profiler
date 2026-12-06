"""白名单解析两类 JSONL，按稳定 ID 关联，生成可移植的离线时间线。

这里不读数据库、环境配置、截图或凭据；所有文本标签由本模块生成。
"""
from collections import Counter, defaultdict
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path

MAX_FILE_BYTES = 32 * 1024 * 1024
MAX_LINE_BYTES = 2 * 1024 * 1024
MAX_ROWS = 20000
MAX_EVENTS = 30000
LANES = ['回合', 'HTTP 往返', '响应流', 'GA 工具', '其他工具', '对话', '未细分', '关联说明']
TOOLS = {'ga_status', 'ga_observe', 'ga_act', 'ga_control', 'ga_inspect', 'ga_capabilities', 'mission_next_change', 'map_file', 'map_view', 'map_input', 'map_handoff'}
ACTIONS = {'press_key', 'type_text', 'click', 'double_click', 'right_click', 'scroll', 'drag', 'move', 'fill_text', 'wait'}
STAGES = {'inbox', 'review', 'public', 'editor', 'handoff', 'dispatch'}
NATIVE_EVENTS = {'request', 'headers', 'stream_end', 'response.created', 'response.completed', 'response.failed', 'output_item'}
TOOL_EVENTS = {'call', 'result', 'change_delivered', 'preflight_status'}
FIXTURE_EVENTS = {'request', 'frame', 'error', 'native_open', 'download', 'handoff', 'verified_reopen', 'restore_saved'}


def load_jsonl(path):
    """限制总量和单行；解析错误不回显原始正文。"""
    rows = []
    digest = hashlib.sha256()
    total = 0
    with Path(path).open('rb') as stream:
        while True:
            raw = stream.readline(MAX_LINE_BYTES + 1)
            if not raw:
                break
            total += len(raw)
            if total > MAX_FILE_BYTES or len(raw) > MAX_LINE_BYTES:
                raise ValueError('日志超过大小限制（每文件32 MiB、每行2 MiB）')
            digest.update(raw)
            if not raw.strip():
                continue
            if len(rows) >= MAX_ROWS:
                raise ValueError('日志超过20000行限制')
            try:
                row = json.loads(raw.decode('utf-8-sig' if not rows else 'utf-8'))
            except (ValueError, UnicodeError, RecursionError):
                raise ValueError('日志必须为UTF-8 JSONL；存在无法解析的行') from None
            if not isinstance(row, dict):
                raise ValueError('JSONL每行必须为对象')
            rows.append(row)
    return rows, dict(bytes=total, rows=len(rows), sha256=digest.hexdigest())


def number(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1e12 and math.isfinite(value):
        return float(value)
    return None


def stamp(row):
    value = number(row.get('wall'))
    if value is not None:
        return value
    raw = row.get('time')
    if isinstance(raw, str) and len(raw) <= 64:
        try:
            dt = datetime.fromisoformat(raw.replace('Z', '+00:00'))
            return number(dt.timestamp()) if dt.tzinfo is not None else None
        except (ValueError, OverflowError, OSError):
            pass
    return None


def tag(row, field):
    value = row.get(field)
    return value if isinstance(value, str) and len(value) <= 128 else None


def stable_id(row, field):
    value = row.get(field)
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    if isinstance(value, str) and (not value or len(value) > 128):
        return None
    # 字符串ID不进入输出；整数与字符串严格区分，不猜测二者等价。
    return type(value).__name__, value


def size(value):
    value = number(value)
    return int(value) if value is not None and value.is_integer() else None


def union(spans):
    end = None
    result = 0.0
    for a, b in sorted(spans):
        if b <= a:
            continue
        result += max(0.0, b - max(a, end if end is not None else a))
        end = max(b, end if end is not None else b)
    return result


class Builder:
    def __init__(self, schema):
        self.schema = schema
        self.events = []
        self.unlocated = []
        self.requests = []
        self.counts = Counter()
        self.spans = defaultdict(list)
        self.warnings = Counter()

    def add(self, lane, name, start, end=None, **detail):
        event = dict(lane=lane, name=name, start=start, end=start if end is None else end, detail=detail)
        (self.events if start is not None else self.unlocated).append(event)
        if len(self.events) + len(self.unlocated) > MAX_EVENTS:
            raise ValueError('支持的事件超过30000条限制')
        return event

    def boundary(self, group, kind, predicate, start):
        candidates = [r for r in group if predicate(r)]
        if len(candidates) != 1:
            if len(candidates) > 1:
                self.warnings['ambiguous_' + kind] += 1
            return None
        value = stamp(candidates[0])
        if start is None or value is None or value < start:
            self.warnings['invalid_' + kind] += 1
            return None
        return value

    def request(self, row, group, index, kind, start_unique, header_predicate, end_predicate=None):
        start = stamp(row)
        header = self.boundary(group, 'headers', header_predicate, start) if start_unique else None
        end = self.boundary(group, 'end', end_predicate, start) if start_unique and end_predicate else None
        if header is not None and end is not None and end < header:
            self.warnings['inverted_end'] += 1
            end = None
        d = dict(request_index=index, request_bytes=size(row.get('bytes')), image_blocks=size(row.get('image_blocks')), headers_known=header is not None, stream_end_known=end is not None, association='stable-id' if start_unique else 'unknown', explanation='只按稳定ID唯一关联；响应头之后无结束记录时不补造时长。模型请求包含网络和服务端等待，不能分离纯计算。')
        name = {'catalog':'目录 GET /models', 'agent-step':'agent POST', 'history-summary':'摘要 POST', 'unknown':'请求'}[kind] + f' #{index}'
        lane = '其他工具' if kind == 'catalog' else 'HTTP 往返'
        self.add(lane, name + (' → 响应头' if header is not None else '（响应头未知）'), start, header if header is not None else end, **d)
        if header is not None:
            self.add('其他工具' if kind == 'catalog' else '响应流', name + (' → 流终止' if end is not None else '（流结束未知）'), header, end, **d)
        self.requests.append(dict(index=index, kind=kind, start=start, headers=header, stream_end=end, bytes=d['request_bytes'], image_blocks=d['image_blocks'], association=d['association']))
        if start is not None and (end is not None or header is not None):
            span = (start, end if end is not None else header)
            self.spans['known'].append(span)
            self.spans['catalog' if kind == 'catalog' else 'model_observed'].append(span)
            if end is not None and kind != 'catalog':
                self.spans['model_complete'].append(span)
            if kind == 'history-summary':
                self.spans['summary_observed'].append(span)
        self.counts[kind] += 1
        self.counts['known_headers'] += header is not None
        self.counts['known_stream_ends'] += end is not None

    def finish(self):
        self.events.sort(key=lambda e: e['start'])
        start = min((e['start'] for e in self.events), default=None)
        end = max((e['end'] for e in self.events), default=None)
        window = end - start if start is not None else None
        known = union(self.spans['known'])
        metrics = dict(schema=self.schema, request_window_s=window, known_union_s=known, unattributed_s=max(0, window-known) if window is not None else None, model_observed_union_s=union(self.spans['model_observed']), model_complete_union_s=union(self.spans['model_complete']) if self.schema == 'native' else None, ga_known_union_s=union(self.spans['ga']) if self.schema == 'native' else None, catalog_union_s=union(self.spans['catalog']), summary_observed_union_s=union(self.spans['summary_observed']), counts=dict(self.counts), warnings=dict(self.warnings), unlocated=len(self.unlocated), script_window_s=None)
        if self.schema == 'native':
            metrics['model_ga_overlap_s'] = union(self.spans['model_complete']) + union(self.spans['ga']) - union(self.spans['model_complete']+self.spans['ga'])
        if window is not None:
            self.add('回合', '日志观测窗口', start, end, explanation='支持事件的最早时刻至最后边界，不等于脚本生命周期。已知时长按墙钟并集统计；空洞包含未知流、工具与调度。')
            self.events.sort(key=lambda e: e['start'])
        timeline = dict(key='codex/imported', title='agent 导入时间线', events=self.events, unlocated_events=self.unlocated, breakdown={'已知区间墙钟并集': known, '未归因（含未观测流）': metrics['unattributed_s'] or 0}, measurement=metrics)
        return dict(timeline=timeline, requests=self.requests, metrics=metrics)


def grouped(rows, field):
    result = defaultdict(list)
    for r in rows:
        key = stable_id(r, field)
        if key is not None:
            result[key].append(r)
    return result


def import_native(requests, tools):
    b = Builder('native')
    groups = grouped(requests, 'num')
    starts = {key:sum(tag(r, 'event') == 'request' for r in values) for key,values in groups.items()}
    supported = [r for r in requests if tag(r, 'event') == 'request']
    for index, row in enumerate(supported, 1):
        key = stable_id(row, 'num')
        group = groups.get(key, [])
        unique = key is not None and starts.get(key) == 1
        route = row.get('route')
        kind = 'catalog' if route == '/models' else 'agent-step' if route in ('/responses', '/v1/responses') else 'unknown'
        b.request(row, group, index, kind, unique, lambda r:tag(r, 'event') == 'headers', lambda r:tag(r, 'event') == 'stream_end')
    b.counts['unsupported_request_rows'] = sum(tag(r, 'event') not in NATIVE_EVENTS for r in requests)
    b.counts['orphan_request_rows'] = sum(tag(r, 'event') != 'request' and (stable_id(r,'num') is None or not starts.get(stable_id(r,'num'))) for r in requests if tag(r, 'event') in NATIVE_EVENTS)
    for row in requests:
        if tag(row, 'event') in ('headers', 'stream_end') and not starts.get(stable_id(row,'num')):
            b.add('关联说明', '孤立响应头' if tag(row,'event') == 'headers' else '孤立流终止', stamp(row), explanation='缺少相同稳定ID的请求起点，不推算请求耗时。')
    groups = grouped(tools, 'index')
    starts = {key:sum(tag(r, 'event') == 'call' for r in values) for key,values in groups.items()}
    for row in tools:
        if tag(row, 'event') == 'result' and not starts.get(stable_id(row,'index')):
            b.add('关联说明', '孤立工具结果', stamp(row), explanation='缺相同稳定ID的call，只保留结果发生点。')
            b.counts['orphan_tool_results'] += 1
    for index, row in enumerate((r for r in tools if tag(r, 'event') == 'call'), 1):
        key = stable_id(row, 'index')
        group = groups.get(key, [])
        unique = key is not None and starts.get(key) == 1
        start = stamp(row)
        end = b.boundary(group, 'tool_end', lambda r:tag(r, 'event') == 'result', start) if unique else None
        raw_name = tag(row, 'name')
        name = raw_name if raw_name in TOOLS else '未分类工具'
        is_ga = raw_name in TOOLS and raw_name.startswith('ga_')
        actions = row.get('arguments', {}).get('actions', []) if isinstance(row.get('arguments'), dict) else []
        action_counts = Counter(tag(a, 'action') if tag(a, 'action') in ACTIONS else 'unknown' for a in actions if isinstance(a, dict)) if isinstance(actions, list) else Counter()
        matched = [r for r in group if tag(r, 'event') == 'result'] if unique else []
        if len(matched) == 1 and tag(matched[0], 'name') is not None and tag(matched[0], 'name') != raw_name:
            b.warnings['conflicting_tool_name'] += 1
            end = None
            matched = []
        content = matched[0].get('content', []) if len(matched) == 1 else []
        images = sum(isinstance(v, dict) and v.get('type') == 'image' for v in content) if isinstance(content, list) else 0
        b.add('GA 工具' if is_ga else '其他工具', name + f' #{index}', start, end, call_index=index, end_known=end is not None, association='stable-id' if unique else 'unknown', action_counts=dict(action_counts), image_blocks=images, explanation='call→result；工具正文、输入文本、路径、窗口标题与截图像素均不导出。缺result只显示点。')
        b.counts['tool_calls'] += 1
        b.counts['tool_results_known'] += end is not None
        b.counts['image_blocks'] += images
        b.counts['actions'] += sum(action_counts.values())
        if is_ga and start is not None and end is not None:
            b.spans['ga'].append((start, end))
            b.spans['known'].append((start, end))
        elif start is not None and end is not None:
            b.spans['known'].append((start,end))
    for row in tools:
        if tag(row, 'event') == 'change_delivered':
            b.add('关联说明', '追加需求已交付', stamp(row), explanation='独立change_delivered事件，不当作工具result。')
            b.counts['change_delivered'] += 1
    b.counts['unsupported_tool_rows'] = sum(tag(r, 'event') not in TOOL_EVENTS for r in tools)
    return b.finish()


def import_route(route, events):
    b = Builder('route')
    groups = grouped(route, 'n')
    starts = {key:sum(tag(r, 'kind') in ('agent-step', 'history-summary') for r in values) for key,values in groups.items()}
    agent_seen = 0
    first_summary = None
    for index, row in enumerate((r for r in route if tag(r, 'kind') in ('agent-step', 'history-summary')), 1):
        key = stable_id(row, 'n')
        group = groups.get(key, [])
        unique = key is not None and starts.get(key) == 1
        if row['kind'] == 'agent-step':
            agent_seen += 1
        elif first_summary is None:
            first_summary = dict(post=index, after_agent_steps=agent_seen)
        b.request(row, group, index, row['kind'], unique, lambda r:'status' in r)
    for row in route:
        if 'rejected' in row:
            b.add('关联说明', '请求拒绝记录', stamp(row), explanation='该记录未作为真实POST计数。')
            b.counts['rejected'] += 1
    for row in route:
        if 'status' in row and not starts.get(stable_id(row,'n')):
            b.add('关联说明', '孤立HTTP状态记录', stamp(row), explanation='没有唯一可关联的请求起点，不推算请求耗时。')
            b.counts['orphan_status'] += 1
    names = {'request':'动作请求', 'frame':'真实截图生成', 'error':'动作错误', 'native_open':'初始工作文件打开', 'download':'文件交付', 'handoff':'人工交还', 'verified_reopen':'已验证重开（fixture记录）', 'restore_saved':'已保存版本恢复'}
    dispatch_seen = False
    for index, row in enumerate(events, 1):
        kind = tag(row, 'event')
        if kind not in FIXTURE_EVENTS:
            b.counts['unsupported_event_rows'] += 1
            continue
        # fixture缺少共享call ID，不把邻接frame/error伪装成完整工具返回。
        d = dict(source_event_index=index, event_type=kind, end_known=False, stage=tag(row, 'stage') if tag(row, 'stage') in STAGES else 'unknown', tool=tag(row, 'tool') if tag(row, 'tool') in TOOLS else 'unknown', explanation='独立发生点；无可靠工具结束边界。verified_reopen表示fixture记录的重开验证；未关联到最终交付文件，不能单独证明整任务完成。native_open是初次打开。')
        b.add('GA 工具' if kind in ('request', 'frame', 'error') else '关联说明', names[kind], stamp(row), **d)
        if d['stage'] == 'dispatch' and not dispatch_seen:
            b.add('关联说明', '进入 dispatch 阶段', stamp(row), explanation='首条明确标注dispatch阶段的受控事件；不据此补造调度卡阅读或工具结束。')
            dispatch_seen = True
            b.counts['dispatch_milestone'] += 1
        b.counts['fixture_' + kind] += 1
    result = b.finish()
    result['metrics']['first_summary'] = first_summary
    return result


def import_logs(first, second, schema='auto'):
    """参数为JSON对象列表；不保留原始对象或未知文本。"""
    if len(first) > MAX_ROWS or len(second) > MAX_ROWS:
        raise ValueError('日志超过20000行限制')
    if schema == 'auto':
        route = any(tag(r, 'kind') in ('agent-step', 'history-summary') or ('status' in r and 'n' in r) for r in first) or any(tag(r, 'event') in FIXTURE_EVENTS for r in second)
        native = any(tag(r, 'event') in NATIVE_EVENTS for r in first) or any(tag(r, 'event') in ('call', 'result', 'change_delivered') for r in second)
        if route and native:
            raise ValueError('日志格式混杂，请分别导入')
        schema = 'route' if route else 'native' if native else 'empty'
    if schema == 'native':
        return import_native(first, second)
    if schema == 'route':
        return import_route(first, second)
    if schema == 'empty':
        b = Builder('empty')
        b.warnings['unsupported_or_empty'] = len(first) + len(second) or 1
        return b.finish()
    raise ValueError('不支持的日志格式')


def trace_document(result):
    timeline = result['timeline']
    events = [dict(ph='M', name='thread_name', pid=1, tid=i+1, args=dict(name=lane)) for i,lane in enumerate(LANES)]
    origin = min((e['start'] for e in timeline['events']), default=0)
    for e in timeline['events']:
        item = dict(name=e['name'], cat=e['lane'], pid=1, tid=LANES.index(e['lane'])+1, ts=round((e['start']-origin)*1e6), args=e['detail'])
        duration = round((e['end']-e['start'])*1e6)
        item.update(dict(ph='X',dur=duration) if duration else dict(ph='i',s='t'))
        events.append(item)
    return dict(traceEvents=events, displayTimeUnit='ms', metadata=dict(schema='agent-timeline-v1', timestamp_unit='microseconds', metrics=result['metrics'], unlocated_events=timeline['unlocated_events']))
