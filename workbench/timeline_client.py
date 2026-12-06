"""DSH 客户端打点：按会话 ID 关联，用单调时钟计时，包含关系不重复统计。"""
import json
from functools import lru_cache


@lru_cache(maxsize=128)
def read_log(filename, modified, size):
    rows = []
    with open(filename, encoding='utf-8') as stream:
        for line in stream:
            try:
                row = json.loads(line)
                if row.get('version') == 1 and row.get('request_id'):
                    rows.append(row)
            except ValueError:
                pass  # 正在写入的尾行留待下次读取。
    return rows


def enrich(identifier, events, root):
    from workbench.timeline_data import event
    requests = {}
    for path in root.glob('*.jsonl'):
        if not path.resolve().is_relative_to(root.resolve()):
            continue
        stat = path.stat()
        for row in read_log(str(path), stat.st_mtime_ns, stat.st_size):
            if row.get('session_id') == identifier:
                requests.setdefault((row.get('run_id'), row['request_id']), {})[row['phase']] = row
    added, coverage = [], []
    for (_, request_id), marks in requests.items():
        start = marks.get('start')
        if not start:
            continue
        origin = (start['wall_ms'] - start['elapsed_ms']) / 1000
        at = lambda r: origin + r['elapsed_ms'] / 1000
        last = marks.get('end') or max(marks.values(), key=lambda r: r.get('elapsed_ms', 0))
        purpose = start.get('purpose')
        main = purpose == 'agent' and not start.get('parent_request_id')
        background = bool(start.get('background'))
        label = '主请求' if main else (('提前图片摘要' if background else '图片摘要') if purpose == 'image_summary' else '后台请求')
        detail = dict(request_id=request_id, parent_request_id=start.get('parent_request_id'),
                      purpose=purpose, background=background, model=start.get('model'), end_known='end' in marks,
                      outcome=last.get('outcome', '结束未记录'), server_done=last.get('server_done'),
                      request_bytes=marks.get('request_ready', {}).get('request_bytes'),
                      images_sent=marks.get('request_ready', {}).get('images_sent'),
                      summary_ms=marks.get('request_ready', {}).get('summary_ms'),
                      http_status=marks.get('response_headers', {}).get('status'))
        detail['phase_times'] = [dict(name=name, seconds=(marks[b]['elapsed_ms']-marks[a]['elapsed_ms'])/1000)
                                for a,b,name in [('start','request_sent','准备请求'),
                                                 ('request_sent','response_headers','等待响应头'),
                                                 ('response_headers','first_output','等待首段内容'),
                                                 ('first_output','body_end','接收响应内容'),
                                                 ('body_end','end','请求收尾')]
                                if a in marks and b in marks]
        if 'body_end' not in marks:
            for a,b,name in [('first_output','protocol_finish','接收内容至协议结束'),
                             ('protocol_finish','end','协议结束后收尾')]:
                if a in marks and b in marks:
                    detail['phase_times'].append(dict(name=name, seconds=(marks[b]['elapsed_ms']-marks[a]['elapsed_ms'])/1000))
        added.append(event('模型调用' if main else label, label + ' · ' + str(start.get('model', '')),
                           at(start), at(last), **detail, span_id=request_id, summary_ignore=True,
                           meaning=('提前摘要与主请求并行，单独展示资源耗时。' if background else '客户端完整请求区间；前台图片摘要计入请求准备，总览与子阶段共享时间区间。')))
        if not main:
            continue
        coverage.append((at(start), at(last)))
        phases = [
            ('start', 'request_sent', '请求准备', '准备请求', '鉴权、读取附件、图片处理及必要的图片摘要，至调用网络发送接口。'),
            ('request_sent', 'response_headers', 'HTTP 往返', '等待响应头', '调用发送接口至收到响应头；含上传、网络、代理与上游等待，客户端不能再分开。'),
            ('response_headers', 'first_output', '等待首段内容', '等待首段内容', '响应头至首段非空文本、推理或工具内容；不等于服务端首 token。'),
            ('first_output', 'body_end', '响应流', '接收响应内容', '首段有效内容至响应体读取结束，包含网络与流消费。'),
            ('body_end', 'end', '请求收尾', '请求收尾', '响应体读取结束至适配器返回。'),
        ]
        spans = []
        for first, final, lane, name, meaning in phases:
            if first in marks and final in marks:
                a, b = at(marks[first]), at(marks[final])
                if b >= a:
                    spans.append((a,b))
                    added.append(event(lane, name, a,b, **detail, parent_span_id=request_id,
                                       summary_group={'请求准备':'请求准备', 'HTTP 往返':'等待响应头'}.get(lane), meaning=meaning))
        # 缺失边界/失败请求只展示实际观测覆盖，不猜测它属于哪个网络阶段。
        for a,b in subtract(at(start), at(last), spans):
            added.append(event('请求边界缺失', '请求阶段边界缺失', a,b, **detail,
                               parent_span_id=request_id, meaning='请求已记录，但缺少阶段边界；不能归因到等待或生成。'))
    result = []
    for row in events:
        if row['lane'] != '模型调用' or not coverage:
            result.append(row)
            continue
        overlap = [(a,b) for a,b in coverage if a < row['end'] and b > row['start']]
        if not overlap:
            result.append(row)
            continue
        for a,b in subtract(row['start'], row['end'], overlap):
            result.append(event('步骤衔接', '模型步骤与请求之间', a,b,
                                meaning='DSH 步骤边界与已记录请求之间的客户端区间，包含适配器外的编排；没有更细打点。'))
    return result + added


def subtract(start, end, ranges):
    cursor = start
    for a,b in sorted(ranges):
        a,b = max(start,a), min(end,b)
        if b <= cursor:
            continue
        if a > cursor:
            yield cursor,a
        cursor = b
    if cursor < end:
        yield cursor,end
