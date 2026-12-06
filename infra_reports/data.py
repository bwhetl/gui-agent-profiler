"""把本次原始记录转换成展示数据；不调用模型、不修改历史证据。"""
from __future__ import annotations

import json
import math
import re
import statistics
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SOURCE = ROOT / 'results/multiuser_20261102'
OUTPUT = DEFAULT_SOURCE / '展示方案对比'
SCOPES = {
    'main': '首轮 · TP与MTP配置对比',
    'repeats': '候选配置 · 三次复测',
    'arrivals': '候选配置 · 到达负载',
    'users': '候选配置 · 模拟多用户',
    'routing': '候选配置 · 分发策略ABBA',
    'observation': '候选配置 · 指标采样开关',
    'cache64': '诊断实验 · 缓存粒度64',
    'cache1': '诊断实验 · 缓存粒度1',
    'client': '诊断实验 · 客户端与单例重放',
    'profiling': '诊断实验 · 设备Profiler开启',
}


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def quantile(values, q):
    xs = sorted(float(x) for x in values if x is not None and math.isfinite(float(x)))
    if not xs:
        return None
    i = (len(xs) - 1) * q
    lo, hi = math.floor(i), math.ceil(i)
    return xs[lo] + (xs[hi] - xs[lo]) * (i - lo)


def stats(values, *, unit='', header=''):
    xs = [float(x) for x in values if x is not None and math.isfinite(float(x))]
    if not xs:
        return None
    result = dict(unit=unit, header=header, count=len(xs), avg=statistics.mean(xs),
                  min=min(xs), max=max(xs), std=statistics.pstdev(xs), sum=sum(xs))
    for q in (1, 5, 10, 25, 50, 75, 90, 95, 99):
        result['p' + str(q)] = quantile(xs, q / 100) if q != 99 or len(xs) >= 1000 else None
    return result


def scalar(value, unit, header):
    return dict(unit=unit, header=header, avg=value)


def extra_metrics(folder, stage, duration):
    def counters(path, needle):
        if not path.exists():
            return None
        values = []
        for text in read_json(path).values():
            for line in text.splitlines():
                if line.startswith((needle + '{', needle + ' ')):
                    values.append(float(line.split()[-1]))
        return sum(values) if values else None

    def delta(needle):
        before = counters(folder / (stage + '_metrics_before.json'), needle)
        after = counters(folder / (stage + '_metrics_after.json'), needle)
        return after - before if before is not None and after is not None else None

    drafts = delta('vllm:spec_decode_num_draft_tokens_total')
    accepted = delta('vllm:spec_decode_num_accepted_tokens_total')
    rounds = delta('vllm:spec_decode_num_drafts_total')
    media_queries = delta('vllm:mm_cache_queries_total')
    media_hits = delta('vllm:mm_cache_hits_total')
    result = {}
    if drafts and accepted is not None:
        result['mtp_draft_acceptance_rate'] = scalar(100 * accepted / drafts, '%', 'MTP Draft Acceptance Rate')
    if rounds and accepted is not None:
        result['mtp_accepted_draft_tokens_per_round'] = scalar(accepted / rounds, 'tokens/round', 'Accepted Draft Tokens Per Round')
    if media_queries and media_hits is not None:
        result['media_cache_hit_rate'] = scalar(100 * media_hits / media_queries, '%', 'Media Preprocess Cache Hit Rate')
    cores, hbm = [], []
    sample_file = folder / stage / 'samples.jsonl'
    if sample_file.is_file():
        for line in sample_file.read_text(encoding='utf-8').splitlines():
            sample = json.loads(line)
            if sample.get('time_s', 0) > duration:
                continue
            for text in sample.get('npu_smi', '').splitlines():
                m = re.search(r'\|\s*(\d+)\s+(\d+)\s*\|\s*[0-9A-Fa-f:.]+\s*\|\s*(\d+)\s+\d+\s*/\s*\d+\s+(\d+)\s*/\s*(\d+)', text)
                if m and 8 <= int(m[2]) <= 15:
                    cores.append(int(m[3])); hbm.append(int(m[4]) / 1024)
    if cores:
        result['ascend_aicore_utilization'] = scalar(statistics.mean(cores), '%', 'Ascend AICore Utilization')
        result['ascend_hbm_used_per_npu'] = scalar(statistics.mean(hbm), 'GiB/NPU', 'Ascend HBM Used Per NPU')
    return result


def scope_of(case, stage):
    if stage == 'warmup':
        return None
    if stage.startswith('closed_'):
        return 'main'
    if case.endswith('_validation'):
        if stage.startswith('arrival_'):
            return None  # 旧客户端的失效阶段保留在历史目录，不参与有效配置比较。
        if stage.startswith('repeat'):
            return 'repeats'
        if stage.startswith('users_'):
            return 'users'
        if stage.startswith('observation_'):
            return 'observation'
    if case.endswith('_arrival_recheck'):
        return 'arrivals'
    if case.endswith('_routing_comparison'):
        return 'routing'
    if case.endswith('_diagnostic'):
        return 'cache64' if stage.startswith('cache_') else 'client'
    if case.endswith('_prefix1_profile'):
        return 'profiling' if stage.startswith('profile_') else 'cache1'
    raise ValueError(f'未分类的实验：{case}/{stage}')


def metric_values(row):
    points = row.get('ga_timing', {}).get('engine_points', {})
    usage = row.get('usage') or {}
    n = usage.get('completion_tokens')
    first, last = points.get('first_token'), points.get('last_token')
    decode = last - first if first is not None and last is not None else None
    cached = (usage.get('prompt_tokens_details') or {}).get('cached_tokens')
    result = {
        'request_latency': row.get('elapsed_s', 0) * 1000,
        'time_to_first_token': first * 1000 if first is not None else None,
        'time_per_output_token': decode * 1000 / (n - 1) if decode is not None and n and n > 1 else None,
        'decode_duration': decode * 1000 if decode is not None else None,
        'input_sequence_length': usage.get('prompt_tokens'),
        'output_sequence_length': n,
        'cached_input_tokens': cached,
        'output_token_throughput_per_user': (n - 1) / decode if decode and n and n > 1 else None,
        'queue_duration': (row.get('metrics') or {}).get('queue_time_ms'),
    }
    return {k: v for k, v in result.items() if v is not None}


METRICS = {
    'request_latency': ('ms', 'Request Latency'),
    'time_to_first_token': ('ms', 'Time to First Token'),
    'time_per_output_token': ('ms', 'TPOT · per-request mean'),
    'decode_duration': ('ms', 'Decode Duration'),
    'input_sequence_length': ('tokens', 'Input Sequence Length'),
    'output_sequence_length': ('tokens', 'Output Sequence Length'),
    'cached_input_tokens': ('tokens', 'Cached Input Tokens'),
    'output_token_throughput_per_user': ('tokens/sec', 'Output Token Throughput Per User'),
    'queue_duration': ('ms', 'Initial Engine Queue'),
}


def collect(source=DEFAULT_SOURCE):
    runs, excluded = [], []
    for folder in sorted((source / 'remote').glob('tp*')):
        deployment = read_json(folder / 'deployment.json')
        match = re.match(r'tp(\d+)_r(\d+)_k(\d+)', folder.name)
        tp, replicas, mtp = map(int, match.groups())
        config_label = f'TP{tp} × {replicas} · MTP{mtp}'
        for summary_path in sorted(folder.glob('*/summary.json')):
            stage = summary_path.parent.name
            scope = scope_of(folder.name, stage)
            if scope is None:
                excluded.append({'case': folder.name, 'stage': stage,
                                 'reason': '预热' if stage == 'warmup' else '旧客户端连接错误'})
                continue
            raw_path = summary_path.with_name('requests.jsonl')
            rows = [json.loads(line) for line in raw_path.read_text(encoding='utf-8').splitlines() if line.strip()]
            summary = read_json(summary_path)
            workload = read_json(summary_path.with_name('workload.json'))
            assert len(rows) == summary['requests'], raw_path
            duration = summary['duration_s']
            assert duration > 0
            values = [metric_values(r) for r in rows]
            metrics = {}
            for tag, (unit, header) in METRICS.items():
                metric = stats([v.get(tag) for v in values], unit=unit, header=header)
                if metric:
                    metric['tag'] = tag
                    metrics[tag] = metric
            for tag, value, unit, header in [
                ('request_throughput', summary['completed_rps'], 'requests/sec', 'Request Throughput'),
                ('output_token_throughput', summary['output_tokens_per_s'], 'tokens/sec', 'Output Token Throughput'),
                ('output_token_throughput_per_npu', summary['output_tokens_per_s'] / 8, 'tokens/sec/NPU', 'Output Throughput Per NPU'),
                ('input_token_throughput', sum((r.get('usage') or {}).get('prompt_tokens', 0) for r in rows) / duration, 'tokens/sec', 'Input Token Throughput'),
                ('request_count', len(rows), 'requests', 'Request Count'),
                ('benchmark_duration', duration, 'sec', 'Benchmark Duration'),
                ('format_success_rate', sum(bool(r.get('structurally_usable')) for r in rows) / len(rows) * 100, '%', 'Format Success Rate'),
                ('goodput_5s', summary['goodput_rps']['5'], 'requests/sec', 'Format-valid Goodput Within 5s'),
                ('kv_prefix_hit_rate', 100 * sum((r.get('usage', {}).get('prompt_tokens_details') or {}).get('cached_tokens', 0) or 0 for r in rows) / max(1, sum((r.get('usage') or {}).get('prompt_tokens', 0) for r in rows)), '%', 'KV Prefix Token Hit Rate'),
            ]:
                metrics[tag] = dict(tag=tag, **scalar(value, unit, header))
            metrics.update(extra_metrics(folder, stage, duration))
            conc = workload.get('concurrency')
            label = f'{config_label} · C{conc}' if scope == 'main' else f'{config_label} · {stage}'
            runs.append(dict(id=f'{folder.name}/{stage}', case=folder.name, stage=stage,
                             scope=scope, scope_label=SCOPES[scope], config_label=config_label,
                             label=label, concurrency=conc, tp=tp, replicas=replicas, mtp=mtp,
                             duration=duration, rows=rows, metrics=metrics, summary=summary,
                             workload=workload, deployment=deployment,
                             source_path=raw_path.relative_to(ROOT).as_posix(),
                             start_unix=min(r['started_unix'] for r in rows)))
    runs.sort(key=lambda r: (list(SCOPES).index(r['scope']), r['mtp'], r['tp'], r['concurrency'] or 0, r['stage']))
    return runs, excluded


def export_aiperf(runs, destination):
    """生成上游 DataLoader 可直接读取的真实数据导入件。"""
    for run in runs:
        folder = destination / run['scope'] / (run['case'] + '__' + run['stage'])
        folder.mkdir(parents=True, exist_ok=True)
        group = run['config_label']
        if run['scope'] == 'repeats':
            group = '复测' + str(int(re.search(r'repeat(\d+)', run['stage'])[1]) + 1)
        elif run['scope'] in ('cache64', 'cache1'):
            group = re.sub(r'^cache_c\d+_', '', run['stage'])
        elif run['scope'] == 'routing':
            group = re.sub(r'_c\d+', '', run['stage'])
        elif run['scope'] in ('client', 'observation'):
            group = re.sub(r'_c\d+$', '', run['stage'])
        aggregate = {
            **{tag: {k: v for k, v in metric.items() if k not in ('tag', 'header') and v is not None}
               for tag, metric in run['metrics'].items()},
            'input_config': {'models': {'items': [{'name': 'qwen38-27b'}]},
                             'phases': [{'name': 'profiling', 'concurrency': run['concurrency'], 'requests': len(run['rows'])}],
                             'endpoint': {'type': 'chat'},
                             'deployment': {'host': 'npu-node-8card', 'npu_devices': list(range(8, 16)),
                                            'tp': run['tp'], 'replicas': run['replicas'], 'mtp': run['mtp']},
                             'import_source': run['source_path']},
            'metadata': {'model': 'qwen38-27b', 'variation_label': group,
                         'source': 'external HTTP replay, not collected by AIPerf',
                         'scope': run['scope_label']},
        }
        (folder / 'profile_export_aiperf.json').write_text(json.dumps(aggregate, ensure_ascii=False, indent=2), encoding='utf-8')
        records = []
        for i, row in enumerate(run['rows']):
            values = metric_values(row)
            start_ns = round(row['started_unix'] * 1e9)
            end_ns = start_ns + round(row['elapsed_s'] * 1e9)
            records.append({
                'metadata': {'session_num': i, 'x_request_id': row['request_id'],
                             'source_trace_id': row.get('sample_id'), 'source_kind': row.get('group'),
                             'request_start_ns': start_ns, 'request_end_ns': end_ns,
                             'worker_id': 'external-import', 'record_processor_id': 'external-import',
                             'benchmark_phase': 'profiling'},
                'metrics': {k: {'value': v, 'unit': METRICS[k][0]} for k, v in values.items()},
                'import_evidence': {'sample_id': row.get('sample_id'), 'schema_valid': row.get('schema_valid'),
                                    'structurally_usable': row.get('structurally_usable'),
                                    'finish_reason': row.get('finish_reason')},
            })
        (folder / 'profile_export.jsonl').write_text(''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in records), encoding='utf-8')
        (folder / 'source.json').write_text(json.dumps({'source': run['source_path'], 'requests': len(records),
                                                     'metric_notes': 'TTFT=服务HTTP入口至首token；TPOT=decode/(输出token数-1)；无逐token ITL；不足1000条不展示P99。'}, ensure_ascii=False, indent=2), encoding='utf-8')

