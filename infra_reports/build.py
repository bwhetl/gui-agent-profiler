"""用固定版本的 GuideLLM 展示资源与 AIPerf 导入格式生成两套成品。"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone, timedelta
from html import escape
import json
from pathlib import Path
import re

from data import DEFAULT_SOURCE, OUTPUT, SCOPES, collect, export_aiperf, quantile
from guide_renderer import render_html_report


def val(run, name, statistic='avg'):
    return run['metrics'].get(name, {}).get(statistic)


def metrics_table(runs):
    columns = [('配置 / 阶段', None), ('KV命中 %', 'kv_prefix_hit_rate'),
               ('媒体缓存 %', 'media_cache_hit_rate'), ('MTP接受 %', 'mtp_draft_acceptance_rate'),
               ('接受草稿/轮', 'mtp_accepted_draft_tokens_per_round'),
               ('AICore均值 %', 'ascend_aicore_utilization'), ('HBM GiB/卡', 'ascend_hbm_used_per_npu'),
               ('格式有效 %', 'format_success_rate')]
    header = ''.join('<th>' + label + '</th>' for label, _ in columns)
    rows = []
    for r in runs:
        cells = ['<td>' + escape(r['label']) + '</td>']
        for _, metric in columns[1:]:
            value = val(r, metric)
            cells.append('<td>' + (f'{value:.2f}' if value is not None else '—') + '</td>')
        rows.append('<tr>' + ''.join(cells) + '</tr>')
    return '<table><thead><tr>' + header + '</tr></thead><tbody>' + ''.join(rows) + '</tbody></table>'


def guide_view(runs, label):
    rows = []
    for i, run in enumerate(runs):
        s = run['summary']
        usable = sum(bool(r.get('structurally_usable')) for r in run['rows'])
        failed = sum(not bool(r.get('ok')) for r in run['rows'])
        row = dict(index=i, strategy='external-replay', label=run['label'],
                   request_rate=val(run, 'request_throughput'),
                   concurrency=sum(r['elapsed_s'] for r in run['rows']) / run['duration'],
                   configured_concurrency=run['concurrency'] if run['scope'] not in ('arrivals', 'users') else None,
                   configured_request_rate=run['workload'].get('rate') if run['scope'] == 'arrivals' else None,
                   input_tps=val(run, 'input_token_throughput'),
                   output_tps=val(run, 'output_token_throughput'),
                   total_tps=val(run, 'input_token_throughput') + val(run, 'output_token_throughput'),
                   successful=usable, incomplete=len(run['rows']) - usable - failed,
                   errored=failed, total=len(run['rows']), error_rate=failed / len(run['rows']),
                   prompt_tokens_median=val(run, 'input_sequence_length', 'p50'),
                   prompt_tokens_p95=val(run, 'input_sequence_length', 'p95'),
                   output_tokens_median=val(run, 'output_sequence_length', 'p50'),
                   output_tokens_p95=val(run, 'output_sequence_length', 'p95'))
        for pct in ('p95', 'p99'):
            row['request_latency_' + pct + '_ms'] = val(run, 'request_latency', pct)
            row['ttft_' + pct + '_ms'] = val(run, 'time_to_first_token', pct)
            # GuideLLM 的 ITL 视图接入逐请求平均 TPOT，并在可见标签中明确改名。
            row['itl_' + pct + '_ms'] = val(run, 'time_per_output_token', pct)
            # 上游 TPOT 定义含首token；这里明确展示 E2E/输出token，避免与上一项混称。
            e2e_per_token = [r['elapsed_s'] * 1000 / r['usage']['completion_tokens']
                            for r in run['rows'] if (r.get('usage') or {}).get('completion_tokens')]
            row['tpot_' + pct + '_ms'] = quantile(e2e_per_token, int(pct[1:]) / 100) if pct != 'p99' or len(e2e_per_token) >= 1000 else None
        rows.append(row)
    peak = max(range(len(rows)), key=lambda i: rows[i]['output_tps'])
    stamp = datetime.fromtimestamp(max(r['start_unix'] for r in runs), timezone(timedelta(hours=8))).isoformat()
    details = dict(show_ttfot=False, show_rtt=False, modality_sections={}, benchmark_count=len(rows),
                   extra_latency_rows=[dict(strategy=r['label'], tpot_p95_ms=r['tpot_p95_ms'], tpot_p99_ms=None) for r in rows],
                   request_size_rows=[dict(strategy=r['label'], **{k: r[k] for k in ('prompt_tokens_median', 'prompt_tokens_p95', 'output_tokens_median', 'output_tokens_p95')}) for r in rows])
    return dict(header=dict(model='Qwen3.8-27B BF16', target='NPU 8-card budget',
                            profile=label, timestamp=stamp, guidellm_version='上游报告模板 · 2aeb2fb',
                            peak_index=peak, multi_run=True, has_multi_turn=False, run_count=len(rows)),
                warnings=[], runs=rows, details=details, by_turn=None, turn_note=None,
                turn_agents=None, turn_samples=None, turn_peak_note=None)


def build(source=DEFAULT_SOURCE, output=OUTPUT):
    output.mkdir(parents=True, exist_ok=True)
    runs, excluded = collect(source)
    main = [r for r in runs if r['scope'] == 'main']
    assert len(main) == 42 and sum(len(r['rows']) for r in main) == 2688
    pages = [('GuideLLM.html', '同并发比较 · C8', [r for r in main if r['concurrency'] == 8])]
    for c in (1, 2, 4, 16, 32):
        pages.append((f'GuideLLM_并发{c}.html', f'同并发比较 · C{c}', [r for r in main if r['concurrency'] == c]))
    for config in dict.fromkeys(r['case'] for r in main):
        selected = [r for r in main if r['case'] == config]
        pages.append((f'GuideLLM_{config}.html', '并发扫描 · ' + selected[0]['config_label'], selected))
    for scope, title in SCOPES.items():
        if scope == 'main':
            continue
        selected = [r for r in runs if r['scope'] == scope]
        if selected:
            pages.append((f'GuideLLM_{scope}.html', title, selected))
    for filename, title, selected in pages:
        view = guide_view(selected, title)
        html = render_html_report(view)
        nav = ''.join(f'<option value="{escape(name)}" {"selected" if name == filename else ""}>{escape(label)}</option>' for name, label, _ in pages)
        bar = f'''<aside class="import-bar"><strong>本次vLLM实测 · 两种展示方案</strong>
        <label>分析范围 <select aria-label="分析范围" onchange="location.href=this.value">{nav}</select></label>
        <a href="http://127.0.0.1:18781/">打开AIPerf交互分析</a>
        <details><summary>数据口径</summary><p>外部HTTP回放数据导入，未使用GuideLLM重新压测。TTFT为服务HTTP入口至首token；TPOT为decode/(输出token数−1)，按请求统计；E2E/token含完整请求时间。无逐token ITL；每档不足1000条，P99留空。成功表示格式有效，未验证GUI动作语义。缓存诊断、Profiler与正式配置分开展示。</p></details></aside>'''
        css = '<style>.import-bar{margin:18px auto;padding:14px 20px;max-width:1380px;background:#eef5f2;border:1px solid #c4d5cc;border-radius:8px;font:14px system-ui;color:#18382b;display:flex;gap:14px;align-items:center;flex-wrap:wrap}.import-bar select{max-width:100%;padding:8px;border:1px solid #9eb6a7;border-radius:4px;background:white;color:#18382b}.import-bar details{width:100%}.import-bar p{line-height:1.6;margin:8px 0}.import-bar a{color:#145c44}</style>'
        html = html.replace('</head>', css + '</head>').replace('<body>', '<body>' + bar)
        supplement = '<section class="card" style="margin-top:20px;overflow:auto"><h2>缓存、MTP与NPU采样</h2>' + metrics_table(selected) + '</section>'
        html = html.replace('<footer', supplement + '<footer', 1)
        # 保留上游交互及布局，只修正导入数据的可见指标名称。
        html = html.replace('ITL', 'TPOT均值').replace('TPOT —', 'E2E/token —').replace('TPOT P', 'E2E/token P')
        html = html.replace('average time measured per output token, including the first', 'full request elapsed time divided by output token count')
        html = html.replace('"TPOT"', '"E2E/token"').replace('TTFT, TPOT均值, and TPOT', 'TTFT, TPOT均值, and E2E/token')
        # 上游为短策略名预留14字符；配置名改为更紧凑的轴标签，完整名称仍保留在表格与悬浮提示。
        html = html.replace('var full = String(runCategoryLabel(r));', 'var full = String(runCategoryLabel(r)).replace(/ · C\\d+$/, "").replace(/ × /g, "×").replace(/ · MTP/g, " K");')
        html = html.replace('Benchmark performance report', 'vLLM 推理性能报告')
        html = html.replace('GuideLLM Benchmark Report', 'GuideLLM · 本次vLLM实测')
        assert not re.search(r'__GUIDELLM_[A-Z_]+__', html)
        (output / filename).write_text(html, encoding='utf-8')
    export_aiperf(runs, output / 'aiperf_data')
    manifest = {
        'source': str(source), 'run_count': len(runs), 'request_count': sum(len(r['rows']) for r in runs),
        'main': {'runs': len(main), 'requests': sum(len(r['rows']) for r in main)},
        'scopes': {scope: {'label': title, 'runs': sum(r['scope'] == scope for r in runs),
                           'requests': sum(len(r['rows']) for r in runs if r['scope'] == scope)} for scope, title in SCOPES.items()},
        'excluded': excluded, 'guidellm_pages': [dict(file=name, title=title) for name, title, _ in pages],
        'notes': ['保留原始请求，格式失败未删除。', '旧客户端失效段和预热不参与有效配置比较。',
                  '逐请求平均TPOT不等于流式逐token ITL分布。', '不足1000请求的P99不显示。',
                  '正式配置、复测、缓存诊断与Profiler分别展示。'],
    }
    (output / '数据导入验收.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'output': str(output), 'runs': len(runs), 'requests': manifest['request_count'], 'guide_pages': len(pages)}, ensure_ascii=False))
    return manifest


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--source', type=Path, default=DEFAULT_SOURCE)
    parser.add_argument('--output', type=Path, default=OUTPUT)
    args = parser.parse_args()
    build(args.source, args.output)
