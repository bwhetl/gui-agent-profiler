"""独立离屏采样与原选帧函数复算；输出至仓库 ignored results。"""
from pathlib import Path
import argparse
import hashlib
import json
import sys
import time
import uuid

from playwright.sync_api import sync_playwright

sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
TARGET, REQUEST = 'OD-102', 'RQ-1001'
INTERVAL_MS, WINDOW_MS, FIXED_MS = 80, 1200, 1000


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def scenarios():
    def receipt(delay, duration, *, order=TARGET, request=REQUEST,
                status='提交成功', origin='current'):
        return {'id': order, 'status': status, 'request': request,
                'delay_ms': delay, 'duration_ms': duration, 'hidden_origin': origin}
    return [
        ('短暂目标回执', [receipt(280, 160)], '本次成功'),
        ('持久目标冲突', [receipt(600, 0, status='版本冲突')], '本次冲突'),
        ('迟到无关回执', [receipt(840, 320, order='OD-103', request='RQ-OLD', origin='previous')], '未见本次'),
        ('窗口内未发出回执', [], '未见本次'),
        ('预算外计划回执', [receipt(1480, 160)], '预算内未见'),
        ('无编号目标回执-本次来源', [receipt(520, 320, request=None)], '来源未知'),
        ('无编号目标回执-旧请求来源', [receipt(520, 320, request=None, origin='previous')], '来源未知'),
    ]


def capture(page, path, origin_ns):
    start = time.perf_counter_ns()
    utc_start = time.time_ns()
    before = page.evaluate('visible()')
    page.screenshot(path=str(path), animations='disabled')
    after = page.evaluate('visible()')
    end = time.perf_counter_ns()
    # 只承诺截图曝光位于调用区间；不将计划采样时刻伪称曝光时刻。
    clock = {'file': path.name, 'start_mono_ns': start, 'end_mono_ns': end,
             'start_utc_ns': utc_start, 'end_utc_ns': time.time_ns(),
             'available_after_click_ms': (end - origin_ns) / 1e6}
    judge = {'before': before, 'after': after,
             'stable_during_capture': before['rows'] == after['rows']}
    return clock, judge


def opportunity(judges, indices):
    """独立DOM可见性裁判，不是像素算法或读图模型的答案。"""
    result = {'target_receipt': False, 'attributable_current': False,
              'ambiguous_target': False, 'unrelated_receipt': False,
              'unstable_frames': 0}
    for i in indices:
        frame = judges[i]
        if not frame['stable_during_capture']:
            result['unstable_frames'] += 1
            continue
        for row in frame['before']['rows']:
            if row['status'] == '—':
                continue
            if row['id'] == TARGET:
                result['target_receipt'] = True
                result['attributable_current'] |= row['request'] == REQUEST
                result['ambiguous_target'] |= row['request'] == '未提供'
            if row['id'] != TARGET or row['request'] not in [REQUEST, '未提供']:
                result['unrelated_receipt'] = True
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repeats', type=int, default=1, help='每类重复次数，默认1')
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error('--repeats 必须为正数')
    run = REPO / 'results' / 'observation' / (time.strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:8])
    run.mkdir(parents=True, exist_ok=False)
    inputs, private = run / 'inputs', run / 'judge'
    inputs.mkdir(); private.mkdir()
    parameters = {'schema': 2, 'viewport': [960, 600], 'interval_ms': INTERVAL_MS,
                  'window_ms': WINDOW_MS, 'fixed_second_budget_ms': FIXED_MS,
                  'repeats': args.repeats,
                  'source_sha256': {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                                    for p in [HERE / 'run.py', HERE / 'page.html']}}
    write_json(run / 'parameters.json', parameters)
    summaries, index = [], []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        parameters['browser'] = browser.version
        for repeat in range(args.repeats):
            for name, receipts, visible_truth in scenarios():
                case_id = uuid.uuid4().hex[:12]
                case_dir = inputs / case_id
                case_dir.mkdir()
                page = browser.new_page(viewport={'width': 960, 'height': 600}, device_scale_factor=1)
                page.goto((HERE / 'page.html').as_uri())
                page.evaluate('setup', receipts)
                page.evaluate('document.fonts.ready')
                page.screenshot()  # 首次栅格化预热，不冒充测量帧。
                baseline, baseline_judge = capture(page, case_dir / 'baseline.png', time.perf_counter_ns())
                click_start = time.perf_counter_ns()
                baseline['available_after_click_ms'] = (baseline['end_mono_ns'] - click_start) / 1e6
                page.locator('#OD-102 button').click()
                click_end = time.perf_counter_ns()
                click_end_utc = time.time_ns()
                origin = time.perf_counter()
                clocks, judges = [], []
                for frame, planned_ms in enumerate(range(0, WINDOW_MS + INTERVAL_MS, INTERVAL_MS)):
                    time.sleep(max(0, origin + planned_ms / 1000 - time.perf_counter()))
                    clock, judge = capture(page, case_dir / f'{frame:03d}.png', click_start)
                    clocks.append(clock); judges.append(judge)
                # 预算外案例只等事件裁判，不额外截图或给选帧器未来帧。
                if name == '预算外计划回执':
                    time.sleep(max(0, origin + 1.7 - time.perf_counter()))
                events = page.evaluate('events')
                page.close()
                full_opportunity = opportunity(judges, range(len(clocks)))
                clicks = [e for e in events if e['kind'] == 'click']
                shows = [e for e in events if e['kind'] == 'show']
                issues = []
                if len(clicks) != 1 or not clicks[0]['trusted'] or clicks[0]['id'] != TARGET:
                    issues.append('点击事件未通过独立校验')
                if receipts and not shows:
                    issues.append('预期回执未实际触发')
                expected = 'attributable_current' if visible_truth in ['本次成功', '本次冲突'] else 'ambiguous_target' if visible_truth == '来源未知' else None
                if expected and not full_opportunity[expected]:
                    issues.append('完整采样流未在稳定截图中覆盖预期目标回执')
                if name == '迟到无关回执' and not full_opportunity['unrelated_receipt']:
                    issues.append('完整采样流未在稳定截图中覆盖预期无关回执')
                row = {'case_id': case_id, 'scenario': name, 'repeat': repeat,
                       'visible_truth': visible_truth, 'full_stream_DOM_opportunity': full_opportunity, 'issues': issues,
                       'unstable_frame_indices': [i for i, j in enumerate(judges) if not j['stable_during_capture']]}
                summaries.append(row)
                write_json(case_dir / 'sampling.json', {'case_id': case_id, 'baseline': baseline,
                    'click': {'api_start_mono_ns': click_start, 'api_end_mono_ns': click_end,
                              'api_end_utc_ns': click_end_utc,
                              'browser_event': clicks[0] if clicks else None}, 'frames': clocks})
                write_json(private / f'{case_id}.json', {'case_id': case_id, 'scenario': name,
                    'visible_truth': visible_truth, 'generated_receipts': receipts,
                    'baseline_state': baseline_judge, 'frame_states': judges, 'events': events})
                index.append({'case_id': case_id, 'sampling': f'{case_id}/sampling.json'})
                print(f'完成 {len(summaries)}/{7 * args.repeats}：{name}', flush=True)
        browser.close()
    write_json(run / 'parameters.json', parameters)
    write_json(inputs / 'index.json', index)
    write_json(run / 'summary.json', {'cases': summaries, 'claim': '独立DOM裁判的可见证据覆盖；未调用读图模型，未测错误归因率或真实MCP延迟。'})
    lines = ['# 采样完整性', '', '当前GA原函数的实际选择对照见 recomputed 下的独立摘要。本表只记录采样完整性，没有模型成绩。', '',
             '| 场景 | 不稳定帧数 | 问题 |', '|---|---|---|']
    for row in summaries:
        lines.append('| ' + ' | '.join([row['scenario'], str(len(row['unstable_frame_indices'])), '；'.join(row['issues']) or '—']) + ' |')
    lines += ['',
              'DOM状态跨越截图调用区间的帧标为不稳定并排除可见性裁判；截图仍原样保留。未见只表示当前证据没有覆盖，不能推断业务失败。无编号目标回执的本次/旧请求隐藏来源不同而可见答案同为未知，纯像素不能保证归因。', '',
              '逐帧真实时钟见 inputs；独立事件和可见状态裁判见 judge；参数与源码哈希见 parameters.json。所有路径均为相对引用。']
    (run / '摘要.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    from replay import replay
    replay_failed = replay(run)
    print('结果：' + str(run))
    return 1 if replay_failed or any(row['issues'] for row in summaries) else 0


if __name__ == '__main__':
    raise SystemExit(main())
