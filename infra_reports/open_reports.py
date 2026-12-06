"""启动或复用独立报告服务；入口退出后服务继续运行。"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import traceback
import urllib.request

from data import ROOT, OUTPUT

PORT = 18781
IDENTITY = 'vllm-report-aiperf-20261102'


def health():
    try:
        with urllib.request.urlopen(f'http://127.0.0.1:{PORT}/health', timeout=1) as r:
            return json.load(r)
    except (OSError, ValueError):
        return None


def prepare():
    manifest = OUTPUT / '数据导入验收.json'
    inputs = list(Path(__file__).parent.glob('*.py'))
    inputs.extend((ROOT / 'results/multiuser_20261102/remote').glob('tp*/*/requests.jsonl'))
    if not manifest.exists() or any(p.stat().st_mtime > manifest.stat().st_mtime for p in inputs):
        print('正在整理已有测试数据…', flush=True)
        from build import build
        build()


def start_server():
    current = health()
    if current:
        if current.get('identity') != IDENTITY or current.get('output') != str(OUTPUT):
            raise RuntimeError(f'{PORT}端口上运行的不是这份报告服务。')
        return current
    pythonw = ROOT / '.venv_infra_reports/Scripts/pythonw.exe'
    if not pythonw.is_file():
        raise RuntimeError('报告环境尚未安装，请按tools/infra_reports/README.md准备。')
    log = OUTPUT / 'AIPerf服务.log'
    with log.open('ab') as stream:
        process = subprocess.Popen([str(pythonw), '-X', 'utf8', str(Path(__file__).with_name('server.py'))],
                                   cwd=ROOT, stdin=subprocess.DEVNULL, stdout=stream, stderr=stream,
                                   creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
                                   close_fds=True)
    print('正在启动AIPerf分析器…', flush=True)
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        current = health()
        if current and current.get('identity') == IDENTITY:
            return current
        if process.poll() is not None:
            raise RuntimeError('AIPerf启动失败，请查看：' + str(log))
        time.sleep(.3)
    raise RuntimeError('AIPerf启动超时，请查看：' + str(log))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=['guide', 'aiperf', 'both'], nargs='?', default='both')
    parser.add_argument('--no-open', action='store_true')
    args = parser.parse_args()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    try:
        prepare()
        if args.mode in ('aiperf', 'both'):
            current = start_server()
            print(f"分析器已就绪，PID {current['pid']}：http://127.0.0.1:{PORT}/", flush=True)
        if not args.no_open:
            if args.mode in ('guide', 'both'):
                os.startfile(str(OUTPUT / 'GuideLLM.html'))
            if args.mode in ('aiperf', 'both'):
                os.startfile(f'http://127.0.0.1:{PORT}/')
        print('报告已就绪。关闭此入口窗口不会停止分析器。', flush=True)
        return 0
    except Exception:
        path = OUTPUT / '启动错误.log'
        path.write_text(traceback.format_exc(), encoding='utf-8')
        print('启动失败，详情：' + str(path), flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
