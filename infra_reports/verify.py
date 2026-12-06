"""核对历史证据导入和实际页面；验收结果写入报告目录。"""
from __future__ import annotations

import argparse
import json
import math

from data import OUTPUT, SCOPES, collect, metric_values


def save(name, result):
    folder = OUTPUT / '验收'
    folder.mkdir(exist_ok=True)
    (folder / name).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(result, ensure_ascii=False), flush=True)


def verify_data():
    from aiperf.common.models import MetricRecordInfo
    from aiperf.plot.core.data_loader import DataLoader

    runs, excluded = collect()
    assert len(runs) == 99
    assert sum(len(r['rows']) for r in runs) == 7201
    main = [r for r in runs if r['scope'] == 'main']
    assert len(main) == 42 and sum(len(r['rows']) for r in main) == 2688
    count = 0
    for run in runs:
        folder = OUTPUT / 'aiperf_data' / run['scope'] / (run['case'] + '__' + run['stage'])
        loaded = DataLoader().load_run(folder, load_per_request_data=True)
        assert loaded.metadata.model == 'qwen38-27b'
        aggregate = json.loads((folder / 'profile_export_aiperf.json').read_text(encoding='utf-8'))
        assert math.isclose(aggregate['request_throughput']['avg'], run['summary']['completed_rps'])
        if run['scope'] == 'main':
            assert math.isclose(aggregate['request_latency']['p95'], run['summary']['elapsed_s']['p95'] * 1000)
        assert 'inter_token_latency' not in aggregate
        for record, raw in zip((folder / 'profile_export.jsonl').read_text(encoding='utf-8').splitlines(), run['rows'], strict=True):
            row = json.loads(record)
            MetricRecordInfo.model_validate(row)
            expected = metric_values(raw)
            assert row['metadata']['x_request_id'] == raw['request_id']
            assert row['metrics']['request_latency']['value'] == raw['elapsed_s'] * 1000
            for tag, value in expected.items():
                assert row['metrics'][tag]['value'] == value
            count += 1
    k4 = next(r for r in main if r['mtp'] == 4 and r['concurrency'] == 8)
    assert math.isclose(k4['metrics']['mtp_draft_acceptance_rate']['avg'], 74.24118129614438)
    assert all('mtp_draft_acceptance_rate' not in r['metrics'] for r in main if r['mtp'] == 0)
    save('数据一致性.json', dict(runs=len(runs), requests=count, main_runs=len(main),
                                main_requests=2688, upstream_schema='passed',
                                latency_throughput_against_original='passed', excluded=excluded))


def verify_browser():
    from playwright.sync_api import sync_playwright

    folder = OUTPUT / '验收'
    folder.mkdir(exist_ok=True)
    manifest = json.loads((OUTPUT / '数据导入验收.json').read_text(encoding='utf-8'))
    failures, external, pages = [], [], []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={'width': 1550, 'height': 1050}, device_scale_factor=1)
        context.on('page', lambda page: page.on('pageerror', lambda error: failures.append(str(error))))
        context.on('request', lambda req: external.append(req.url) if not req.url.startswith(('file:', 'http://127.0.0.1:', 'data:')) else None)
        page = context.new_page()
        for item in manifest['guidellm_pages']:
            page.goto((OUTPUT / item['file']).as_uri())
            assert page.locator('svg').count() >= 4, item['file']
            assert page.get_by_text('缓存、MTP与NPU采样', exact=True).count() == 1
            pages.append(item['file'])
        page.goto((OUTPUT / 'GuideLLM.html').as_uri())
        page.screenshot(path=str(folder / 'GuideLLM.png'), full_page=True)
        for scope in SCOPES:
            page.goto(f'http://127.0.0.1:18781/aiperf/{scope}/')
            page.wait_for_function("document.querySelectorAll('.js-plotly-plot').length===4 && [...document.querySelectorAll('.js-plotly-plot')].every(n=>n._fullLayout)")
            pages.append('/aiperf/' + scope + '/')
        page.goto('http://127.0.0.1:18781/aiperf/main/')
        page.wait_for_selector('.js-plotly-plot .point')
        page.screenshot(path=str(folder / 'AIPerf.png'), full_page=True)
        assert page.locator('.js-plotly-plot').first.evaluate('(n)=>n._fullData.filter(t=>t.showlegend).length') == 7
        assert page.locator('.js-plotly-plot').first.evaluate('(n)=>n._fullData.filter(t=>t.showlegend).every(t=>t.x.length===6)')
        page.locator('#sidebar-toggle-btn').click()
        group = page.locator('label').filter(has_text='TP2 × 4 · MTP0').first.locator('input')
        group.uncheck()
        page.wait_for_function("document.querySelector('.js-plotly-plot')._fullData.filter(t=>t.showlegend).length===6")
        group.check()
        page.wait_for_function("document.querySelector('.js-plotly-plot')._fullData.filter(t=>t.showlegend).length===7")
        page.locator('#sidebar-toggle-btn').click()
        page.locator('.js-plotly-plot .point').first.click(force=True)
        page.locator('#btn-view-single-run').wait_for(state='visible')
        with page.expect_popup() as event:
            page.locator('#btn-view-single-run').click()
        single = event.value
        single.wait_for_load_state('networkidle')
        single.wait_for_function("document.querySelectorAll('.js-plotly-plot').length===4 && [...document.querySelectorAll('.js-plotly-plot')].every(n=>n._fullLayout)")
        assert 'run_idx=0' in single.url
        single.screenshot(path=str(folder / 'AIPerf_单组请求.png'), full_page=True)
        narrow = context.new_page()
        narrow.set_viewport_size({'width': 900, 'height': 1000})
        narrow.goto('http://127.0.0.1:18781/aiperf/main/')
        narrow.wait_for_selector('.js-plotly-plot .point')
        narrow.screenshot(path=str(folder / 'AIPerf_窄屏.png'), full_page=True)
        overflow = narrow.evaluate('document.documentElement.scrollWidth > innerWidth + 2')
        assert not failures, failures
        assert not external, external
        browser.close()
    save('页面验收.json', dict(pages=pages, javascript_errors=failures, external_requests=external,
                              native_drilldown='passed', seven_config_curves='passed', run_filter='passed', narrow_overflow=overflow))


def verify_visibility():
    from playwright.sync_api import sync_playwright

    snapshots, failures = [], []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={'width': 1550, 'height': 1050})
        page = context.new_page()
        context.on('page', lambda page: page.on('pageerror', lambda error: failures.append(str(error))))
        page.on('pageerror', lambda error: failures.append(str(error)))
        # 原来的样式回调把None/0也处理成隐藏。现在显隐只有状态更新这一条路径。
        for scope in SCOPES:
            response = context.request.get(f'http://127.0.0.1:18781/aiperf/{scope}/_dash-dependencies')
            assert not any('plot-container' in d['output'] and d['output'].endswith('.style') for d in response.json())

        def exercise(page, mode):
            page.wait_for_selector('.js-plotly-plot .point')
            page.wait_for_load_state('networkidle')
            ids = page.locator('#plots-grid>.plot-container').evaluate_all('(ns)=>ns.map(n=>JSON.parse(n.id).index)')
            assert len(ids) == 4

            def check(expected, label):
                page.wait_for_function('''expected => {
                    const nodes = [...document.querySelectorAll('#plots-grid>.plot-container')];
                    const visible = nodes.filter(n=>getComputedStyle(n).display!=='none');
                    return nodes.length===4 && visible.length===expected.length &&
                      visible.every(n=>expected.includes(JSON.parse(n.id).index) &&
                        n.querySelector('.js-plotly-plot')?._fullData?.length>0);
                }''', arg=expected)
                snapshots.append(dict(mode=mode, operation=label, visible=expected))

            def theme(expected):
                page.locator('#theme-toggle').click()
                dark = page.locator('#theme-toggle').is_checked()
                page.wait_for_function('(dark)=>document.querySelector("#app-root-container").classList.contains(dark?"theme-dark":"theme-light")', arg=dark)
                page.wait_for_load_state('networkidle')
                check(expected, 'dark' if dark else 'light')

            check(ids, 'initial')
            theme(ids)
            theme(ids)
            for plot in ids:
                expected = [i for i in ids if i != plot]
                page.locator('[title="Hide plot"]').nth(ids.index(plot)).click(force=True)
                page.wait_for_load_state('networkidle')
                check(expected, 'hide ' + plot)
                theme(expected)
                theme(expected)
                page.locator('#sidebar-toggle-btn').click()
                page.locator('[id*=show-plot-btn]').click()
                page.wait_for_load_state('networkidle')
                check(ids, 'restore ' + plot)
                page.locator('#sidebar-toggle-btn').click()

        page.goto('http://127.0.0.1:18781/aiperf/main/')
        exercise(page, 'multi-run')
        page.locator('.js-plotly-plot .point').first.click(force=True)
        with page.expect_popup() as event:
            page.locator('#btn-view-single-run').click()
        single = event.value
        exercise(single, 'single-run')
        assert not failures, failures
        browser.close()
    save('主题与显隐验收.json', dict(checks=snapshots, javascript_errors=failures, zero_click_style_writer='removed'))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('part', choices=['data', 'browser', 'visibility'])
    args = parser.parse_args()
    {'data': verify_data, 'browser': verify_browser, 'visibility': verify_visibility}[args.part]()
