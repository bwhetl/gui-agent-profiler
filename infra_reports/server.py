"""独立、只读的 AIPerf 原生 Dash 分析器；不连接NPU或GA后台。"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from urllib.parse import urlparse

import dash
from dash import html
from flask import Flask, redirect, request, send_file
from werkzeug.serving import make_server

from aiperf.plot.config import PlotConfig
from aiperf.plot.constants import PlotTheme, DERIVED_METRIC_DIRECTIONS
from aiperf.plot.core.data_loader import DataLoader
from aiperf.plot.core.mode_detector import VisualizationMode
from aiperf.plot.dashboard.builder import DashboardBuilder
from aiperf.plot.dashboard.callbacks import register_all_callbacks
from aiperf.plot.dashboard.styling import get_all_themes_css

from data import OUTPUT, SCOPES

HERE = Path(__file__).resolve().parent
IDENTITY = 'vllm-report-aiperf-20261102'
# 自定义派生指标的方向：按8张NPU折算的吞吐越大越好，不冒充GPU遥测。
DERIVED_METRIC_DIRECTIONS['output_token_throughput_per_npu'] = True


class ReportDashboard(dash.Dash):
    """图表显隐只通过plot-state-store更新，避免重建时被CSS回调误隐藏。"""

    def callback(self, *args, **kwargs):
        def decorate(function):
            # 上游同时注册了显隐状态更新和MATCH样式更新。后者不校验点击值，
            # 新按钮的None/0事件也会写display:none，并与整张网格的重建竞态。
            # 保留上游hide/show状态回调及网格渲染，去掉第二个显隐写入者。
            if function.__name__ == 'toggle_plot_visibility_css':
                return function
            return super(ReportDashboard, self).callback(*args, **kwargs)(function)

        return decorate


def create_server(output=OUTPUT):
    server = Flask(__name__)
    initialized = {}
    manifest = json.loads((output / '数据导入验收.json').read_text(encoding='utf-8'))

    @server.get('/health')
    def health():
        return {'identity': IDENTITY, 'pid': os.getpid(), 'output': str(output),
                'ready': True, 'initialized_scopes': list(initialized)}

    @server.get('/')
    def home():
        # 上游下钻使用根路径 ?run_idx=N；保留查询和当前实验范围。
        ref = urlparse(request.headers.get('Referer', '')).path.strip('/').split('/')
        scope = ref[1] if len(ref) > 1 and ref[0] == 'aiperf' and ref[1] in SCOPES else 'main'
        suffix = '?' + request.query_string.decode() if request.query_string else ''
        return redirect('/aiperf/' + scope + '/' + suffix)

    @server.get('/open')
    def open_scope():
        scope = request.args.get('scope', 'main')
        if scope not in SCOPES:
            return '未知实验范围', 400
        return redirect('/aiperf/' + scope + '/')

    @server.get('/assets/bootstrap.min.css')
    def bootstrap():
        return send_file(HERE / 'assets/bootstrap.min.css', mimetype='text/css')

    @server.get('/guide/<name>')
    def guide(name):
        allowed = {p['file'] for p in manifest['guidellm_pages']}
        if name not in allowed:
            return '未知报告', 404
        return send_file(output / name)

    for scope in SCOPES:
        initialized[scope] = make_dashboard(server, scope, output, manifest)
    return server


def make_dashboard(server, scope, output, manifest):
    directories = sorted((output / 'aiperf_data' / scope).iterdir())
    loader = DataLoader()
    runs = [loader.load_run(p, load_per_request_data=True) for p in directories if p.is_dir()]
    for run in runs:
        run.metadata.run_name = run.metadata.run_name.split('__', 1)[-1]
    # 不修改模型名来伪造分组：上游直接按experiment_group区分TP/MTP配置。
    config = PlotConfig(HERE / 'aiperf_plots.yaml', artifact_dirs=directories)
    if scope in ('arrivals', 'observation', 'client'):
        for preset in config.config['visualization']['multi_run_plots'].values():
            preset['labels'] = ['run_name']
    theme = PlotTheme.LIGHT
    mode = VisualizationMode.MULTI_RUN
    app = ReportDashboard('infra_' + scope, server=server,
                    url_base_pathname=f'/aiperf/{scope}/',
                    suppress_callback_exceptions=True,
                    external_stylesheets=['/assets/bootstrap.min.css'],
                    title='AIPerf · vLLM实测分析',
                    assets_folder=str(HERE / 'assets'))
    css = get_all_themes_css()
    app.index_string = '''<!DOCTYPE html><html><head>{%metas%}<title>{%title%}</title>{%favicon%}{%css%}
    <style>''' + css + '''
    .source-bar{display:flex;gap:16px;align-items:center;flex-wrap:wrap;padding:10px 20px;background:#f1f6e8;border-bottom:1px solid #b9cd9e;color:#263b16;font:14px system-ui}
    .source-bar form{display:flex;gap:8px;align-items:center}.source-bar select{max-width:420px;padding:5px;border:1px solid #9fb28c;border-radius:4px;background:white}.source-bar button{padding:5px 12px;border:1px solid #7b985f;border-radius:4px;background:white}.source-bar details{font-size:12px}.source-bar details[open]{width:100%}.source-bar p{margin:6px 0}
    @media(max-width:1000px){#plots-grid>.plot-container.size-half{grid-column:span 2}}
    </style></head><body>{%app_entry%}<footer>{%config%}{%scripts%}{%renderer%}</footer></body></html>'''
    native = DashboardBuilder(runs, mode, theme, config).build()
    options = [html.Option(title, value=key, selected=key == scope) for key, title in SCOPES.items()]
    metric_columns = [('KV命中 %', 'kv_prefix_hit_rate'), ('媒体缓存 %', 'media_cache_hit_rate'),
                      ('MTP接受 %', 'mtp_draft_acceptance_rate'),
                      ('接受草稿/轮', 'mtp_accepted_draft_tokens_per_round'),
                      ('AICore均值 %', 'ascend_aicore_utilization'), ('HBM GiB/卡', 'ascend_hbm_used_per_npu'),
                      ('格式有效 %', 'format_success_rate')]
    metric_rows = []
    for run in runs:
        cells = [html.Td(run.metadata.experiment_group + ' · ' + run.metadata.run_name)]
        for _, tag in metric_columns:
            value = (run.get_metric(tag) or {}).get('avg')
            cells.append(html.Td('—' if value is None else f'{value:.2f}'))
        metric_rows.append(html.Tr(cells))
    metric_table = html.Table([html.Thead(html.Tr([html.Th('配置 / 阶段')] + [html.Th(label) for label, _ in metric_columns])),
                              html.Tbody(metric_rows)], className='table table-sm', style={'fontSize': '12px', 'whiteSpace': 'nowrap'})
    source_bar = html.Div([
        html.Strong('本次vLLM实测 · AIPerf原生分析'),
        html.Form([html.Select(options, name='scope', **{'aria-label': '分析范围'}), html.Button('打开', type='submit')], action='/open', method='get'),
        html.A('GuideLLM报告', href='/guide/GuideLLM.html', target='_blank'),
        html.Span(f"范围合计：{manifest['scopes'][scope]['runs']}组 · {manifest['scopes'][scope]['requests']}请求"),
        html.Details([html.Summary('缓存、MTP与NPU采样'), html.Div(metric_table, style={'maxHeight': '300px', 'overflow': 'auto'})]),
        html.Details([html.Summary('数据口径'), html.P('外部HTTP回放数据导入，未使用AIPerf重新压测。8-card NPU budget。TTFT从服务HTTP入口计；TPOT=decode/(输出token−1)。无逐token ITL，不足1000请求不展示P99。时间线的Prefill Phase包含首token前的排队等耗时，Decode Phase为其余请求耗时。格式有效不代表GUI语义正确。')]),
    ], className='source-bar')
    app.layout = html.Div([source_bar, native])
    register_all_callbacks(app, runs, directories, mode, theme, config, loader)
    return app


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=18781)
    parser.add_argument('--output', type=Path, default=OUTPUT)
    args = parser.parse_args()
    app = create_server(args.output)
    make_server('127.0.0.1', args.port, app, threaded=True).serve_forever()


if __name__ == '__main__':
    main()
