"""以已记录的真实采样时钟复算本仓当前两个选帧原函数。"""
from pathlib import Path
import argparse
import hashlib
import io
import json
import sys
import time
import uuid

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(REPO / 'runtime' / 'app'))
import visual_feedback
import pixel_window
from PIL import Image
from run import opportunity, write_json

BOX = [48, 120, 912, 510]  # 夹具作者预声明的整张列表；不从DOM/标签/结果推导。
BUDGET_MS = 1200
FOREGROUND = {'id': 1, 'title': '离屏夹具'}  # 恒定合成窗口元数据，不查询本机前台。


def replay(run):
    run = Path(run)
    params = json.loads((run / 'parameters.json').read_text(encoding='utf-8'))
    if params['schema'] != 2:
        raise ValueError('需要当前schema=2生成器的数据；请重新运行 run.py')
    out = run / 'recomputed' / (time.strftime('%H%M%S') + '-' + uuid.uuid4().hex[:8])
    out.mkdir(parents=True, exist_ok=False)
    hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in
              [Path(visual_feedback.__file__), Path(pixel_window.__file__), Path(__file__)]}
    results = []
    source_summary = json.loads((run / 'summary.json').read_text(encoding='utf-8'))
    for case in source_summary['cases']:
        cid = case['case_id']; folder = run / 'inputs' / cid
        sampling = json.loads((folder / 'sampling.json').read_text(encoding='utf-8'))
        judge = json.loads((run / 'judge' / f'{cid}.json').read_text(encoding='utf-8'))
        clocks = sampling['frames']; baseline = Image.open(folder / 'baseline.png').convert('RGB')
        default = visual_feedback.VisualFeedback(visual_feedback.signature(baseline), FOREGROUND)
        window = pixel_window.PixelWindow({'size': list(baseline.size), 'capture_origin': [0, 0],
            'window': FOREGROUND}, {'box_px': BOX, 'duration_ms': BUDGET_MS}, baseline)
        window.input_mono = sampling['click']['api_end_mono_ns'] / 1e9
        window.input_unix = sampling['click']['api_end_utc_ns'] / 1e9
        default_result = None; default_index = None; final_index = None
        trace = []
        for i, clock in enumerate(clocks):
            picture = Image.open(folder / clock['file']).convert('RGB')
            elapsed = (clock['end_mono_ns'] - clocks[0]['start_mono_ns']) / 1e9
            default_result = default.sample(picture, FOREGROUND, elapsed, True)
            if default_result is not None:
                default_index = i
                break
        for i, clock in enumerate(clocks):
            picture = Image.open(folder / clock['file']).convert('RGB')
            # 两个原函数各自首次返回即停止；不互相影响，不使用DOM或生成配置。
            done = window.sample(picture, FOREGROUND, True, (0, 0),
                                 clock['end_utc_ns'] / 1e9, clock['end_mono_ns'] / 1e9)
            trace.append({'frame': i, 'available_after_input_ms':
                          (clock['end_mono_ns'] - sampling['click']['api_end_mono_ns']) / 1e6,
                          'pixel_window_done': done})
            if done:  # 包括首次越过预算边界的这一次采样；不再喂未来帧。
                final_index = i
                break
        issues = []
        if default_index is None:
            issues.append('默认原函数未在采样流内返回')
        if final_index is None:
            issues.append('PixelWindow未在采样流内终止')
        if issues:
            results.append({'case_id': cid, 'scenario': case['scenario'], 'issues': issues, 'trace': trace})
            continue
        value = window.result(); value.pop('history_png_base64', None)
        history_index = None; crop_exact = None
        if window.history_png is not None:
            history_index = next(i for i in range(final_index) if
                clocks[i]['end_utc_ns'] / 1e9 == window.history['captured_unix'])
            actual = Image.open(io.BytesIO(window.history_png)).convert('RGB')
            expected = Image.open(folder / clocks[history_index]['file']).convert('RGB').crop(window.box)
            crop_exact = actual.size == expected.size and actual.tobytes() == expected.tobytes()
            if not crop_exact:
                issues.append('历史PNG与原始来源帧裁剪像素不符')
            (out / f'{cid}-history.png').write_bytes(window.history_png)
        reference_end = next((i for i, clock in enumerate(clocks) if
            clock['end_mono_ns'] >= sampling['click']['api_end_mono_ns'] + BUDGET_MS * 1_000_000), len(clocks) - 1)
        eligible_fixed = [i for i in range(reference_end + 1) if
            clocks[i]['end_mono_ns'] <= sampling['click']['api_end_mono_ns'] + 1_000_000_000]
        fixed = sorted(set(eligible_fixed[:1] + eligible_fixed[-1:]))
        if not fixed:
            issues.append('固定1000ms内没有已可用帧')
        policies = {'ga_default_single': [default_index],
                    'ga_opt_in_history_live': ([history_index] if history_index is not None else []) + [final_index],
                    'fixed_two_1000ms': fixed,
                    'observation_opportunity_upper': list(range(reference_end + 1))}
        compared = {}
        for name, indices in policies.items():
            pixels = sum(baseline.width * baseline.height if name != 'ga_opt_in_history_live' or i == final_index
                         else (window.box[2] - window.box[0]) * (window.box[3] - window.box[1]) for i in indices)
            source_files = [f'inputs/{cid}/{clocks[i]["file"]}' for i in indices]
            returned_files = list(source_files)
            if name == 'ga_opt_in_history_live' and history_index is not None:
                returned_files[0] = (out / f'{cid}-history.png').relative_to(run).as_posix()
            compared[name] = {'indices': indices, 'files': returned_files, 'source_files': source_files,
                             'image_count': len(indices), 'pixels': pixels,
                             'last_available_after_input_ms': max(((clocks[i]['end_mono_ns'] - sampling['click']['api_end_mono_ns']) / 1e6 for i in indices), default=None),
                             'target_in_predeclared_roi_DOM_opportunity': opportunity(judge['frame_states'], indices)}
        results.append({'case_id': cid, 'scenario': case['scenario'], 'comparisons': compared,
                        'default_feedback': default_result, 'pixel_window': value,
                        'history_source_index': history_index, 'history_pixels_exact': crop_exact,
                        'terminal_frame_index': final_index, 'trace': trace, 'issues': issues})
    write_json(out / 'selection.json', {'function_sha256': hashes, 'budget_ms': BUDGET_MS,
        'roi_px': BOX, 'roi_provider': '夹具作者预声明的列表区域，非DOM裁判或模型预测',
        'clock': 'default elapsed以首个capture_start为起点；PixelWindow input以真实click API返回为起点；采样mono使用真实capture_end。',
        'scope': '原选帧函数离线复算；物理输入、真实前台、相机、传输、序列化、模型均未测。', 'cases': results})
    lines = ['# 当前GA原函数选帧复算', '', '预算上限1200ms；按实际采样时钟喂当前 VisualFeedback / PixelWindow。允许原函数在首次跨界的已到达采样上终止，实际超出量逐题保留。', '',
             '| 场景 | GA默认单帧 | GA opt-in历史+live | 固定两帧 | 全帧机会参考上限 | 问题 |', '|---|---|---|---|---|---|']
    for row in results:
        cells = []
        for name in ['ga_default_single', 'ga_opt_in_history_live', 'fixed_two_1000ms', 'observation_opportunity_upper']:
            item = row.get('comparisons', {}).get(name)
            if item is None:
                cells.append('未终止'); continue
            if not item['image_count']:
                cells.append('无已可用图'); continue
            op = item['target_in_predeclared_roi_DOM_opportunity']
            cells.append('/'.join('有' if op[k] else '无' for k in ['attributable_current', 'ambiguous_target', 'unrelated_receipt']) + f"；{item['image_count']}图；{item['last_available_after_input_ms']:.1f}ms")
        lines.append('| ' + ' | '.join([row['scenario'], *cells, '；'.join(row['issues']) or '—']) + ' |')
    lines += ['', '每格依次为本次/来源未知/无关回执的DOM证据机会。历史PNG另以原帧裁剪逐像素校验；没有对PNG做业务OCR，因此业务结果只标为固定ROI内DOM机会，不是模型成绩或错误归因率。', '',
              '全帧仅是固定预算及首次跨界采样内的观察机会参考上限，独立于选帧器提前终止，使用更多像素；不是GA取证窗。默认/opt-in的实际选择来自被测原函数，不使用DOM真值选帧。物理输入、真实前台几何变化、相机和传输没有在此复算。']
    (out / '摘要.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    print('原函数复算：' + str(out))
    return any(row['issues'] for row in results)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run_directory', type=Path)
    raise SystemExit(bool(replay(parser.parse_args().run_directory)))
