"""按 GA 操作记录和画面变化剪除演示中的空闲段；不改变播放速度。"""
import json
import subprocess
from pathlib import Path

import imageio_ffmpeg
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'results/insight_demo_20261105'
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
SOURCE = OUT / 'Insight演示-原速.webm'
FPS, W, H = 5, 640, 360


def merge(intervals, total, gap=2):
    result = []
    for start, end in sorted(intervals):
        start, end = max(0, start), min(total, end)
        if end <= start:
            continue
        if result and start <= result[-1][1] + gap:
            result[-1][1] = max(end, result[-1][1])
        else:
            result.append([start, end])
    return result


def main():
    segments = json.loads((OUT / 'segments.json').read_text(encoding='utf-8'))
    total = sum(s['duration_s'] for s in segments)
    intervals, operations, changes = [], [], []
    offset = 0
    for segment, run in zip(segments, ['20261105_121304_964f2ef2', '20261105_123115_d8643f48']):
        start = (Path(segment['path']).parent / 'recording.ready').stat().st_mtime
        session = json.loads((ROOT / 'data/runs' / run / 'session.json').read_text(encoding='utf-8'))
        for step in session['steps']:
            if step['tool'] != 'ga_act':
                continue
            end = step['time'] - start
            begin = end - step.get('elapsed_s', 0)
            if begin < segment['duration_s'] and end >= 0:
                intervals.append([offset + begin - 2, offset + end + 5])
                operations.append({'source_s': round(offset + begin, 3), 'actions': step['arguments'].get('actions', [])})
        intervals.extend([[offset, offset + 2], [offset + segment['duration_s'] - 4, offset + segment['duration_s']]])
        offset += segment['duration_s']
    command = [FFMPEG, '-v', 'error', '-i', str(SOURCE), '-vf', f'fps={FPS},scale={W}:{H}', '-pix_fmt', 'gray', '-f', 'rawvideo', 'pipe:1']
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    previous, n = None, 0
    while True:
        raw = process.stdout.read(W * H)
        if not raw:
            break
        if len(raw) != W * H:
            raise RuntimeError('解码帧不完整')
        current = np.frombuffer(raw, dtype=np.uint8).reshape(H, W).astype(np.int16)
        # 排除提示栏和任务栏的闪烁，操作周围的窗口仍由事件时间保留。
        current[:85, 500:] = 0
        current[H - 15:, :] = 0
        if previous is not None:
            fraction = float(np.mean(np.abs(current - previous) > 12))
            if fraction > 0.003:
                t = n / FPS
                intervals.append([t - 1.5, t + 3.5])
                changes.append({'source_s': t, 'changed_fraction': round(fraction, 5)})
        previous = current
        n += 1
    if process.wait() != 0:
        raise RuntimeError('视频分析失败')
    kept = merge(intervals, total)
    report = {'source_duration_s': total, 'output_duration_s': round(sum(b - a for a, b in kept), 3), 'keep_intervals': kept, 'operations': operations, 'visual_changes': changes, 'speed': 1, 'resolution': [2560, 1440]}
    (OUT / 'idle_cut_plan.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({k: v for k, v in report.items() if k not in ['operations', 'visual_changes', 'keep_intervals']}, ensure_ascii=False), flush=True)
    print('保留片段数:', len(kept), '主要画面变化:', len(changes), flush=True)
    parts = OUT / 'idle_cut_parts'
    parts.mkdir(exist_ok=True)
    with (OUT / 'idle_cut_encode.log').open('w', encoding='utf-8') as log:
        for i, (a, b) in enumerate(kept):
            command = [FFMPEG, '-y', '-v', 'error', '-ss', str(a), '-i', str(SOURCE), '-t', str(b - a), '-an', '-vf', 'fps=20', '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '21', '-threads', '6', '-pix_fmt', 'yuv420p', str(parts / f'{i:03d}.mp4')]
            subprocess.run(command, stdout=log, stderr=log, check=True)
            print(f'编码片段 {i + 1}/{len(kept)}', flush=True)
        listing = parts / 'concat.txt'
        listing.write_text(''.join(f"file '{(parts / f'{i:03d}.mp4').as_posix()}'\n" for i in range(len(kept))), encoding='utf-8')
        subprocess.run([FFMPEG, '-y', '-v', 'error', '-f', 'concat', '-safe', '0', '-i', str(listing), '-c', 'copy', '-movflags', '+faststart', str(OUT / 'Insight演示-去空闲-原速.mp4')], stdout=log, stderr=log, check=True)
    print('剪辑完成', flush=True)


if __name__ == '__main__':
    main()
