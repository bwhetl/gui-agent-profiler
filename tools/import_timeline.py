"""从两份JSONL生成agent离线时间线，不启动或访问后台服务。"""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import webbrowser

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from workbench.timeline_import import load_jsonl, import_logs, trace_document
from workbench.timeline_render import render_offline


def export_import(first, second, output, schema='auto', *, overwrite=False, allow_html_replace=False):
    first, second, output = Path(first).resolve(), Path(second).resolve(), Path(output).resolve()
    if output.suffix.casefold() != '.html':
        raise ValueError('输出文件必须为.html')
    if first == second:
        raise ValueError('请选择两份不同的日志')
    paths = [output, output.with_suffix('.trace.json'), output.with_suffix('.requests.json'), output.with_suffix('.manifest.json')]
    if first in paths or second in paths:
        raise ValueError('输出不能覆盖输入日志')
    for index,path in enumerate(paths):
        if path.is_dir():
            raise ValueError('输出路径与现有目录冲突')
        if path.exists() and not overwrite and not (index == 0 and allow_html_replace):
            raise ValueError('输出HTML或同名附属文件已存在；请选择新文件名，或明确使用--overwrite替换整组')
    before = [(path.stat().st_size,path.stat().st_mtime_ns) if path.exists() else None for path in paths]
    a, info_a = load_jsonl(first)
    b, info_b = load_jsonl(second)
    result = import_logs(a, b, schema)
    payload = dict(timeline=result['timeline'], images={}, image_refs={})
    banner = '<p class="offline-banner">agent 离线导入 · 无服务与外网 · 秒/字节分开 · 缺结束只画点 · 时长按已知区间并集 · 默认不打包截图像素、目录、标题或请求正文</p>'
    html = render_offline(payload, banner)
    manifest = dict(schema='agent-timeline-v1', sources=[dict(source='日志1', **info_a), dict(source='日志2', **info_b)], metrics=result['metrics'], privacy='白名单事件与数值；不含原始路径、标题、地址、正文或像素')
    values = [html] + [json.dumps(v,ensure_ascii=False,indent=2,allow_nan=False) for v in [trace_document(result),result['requests']]]
    manifest['outputs'] = [dict(role=role,sha256=hashlib.sha256(text.encode('utf-8')).hexdigest(),bytes=len(text.encode('utf-8'))) for role,text in zip(['html','trace','requests'],values)]
    manifest['publication'] = 'manifest最后发布；应按outputs校验同组文件SHA-256'
    values.append(json.dumps(manifest,ensure_ascii=False,indent=2,allow_nan=False))
    output.parent.mkdir(parents=True,exist_ok=True)
    # 先完整写入四份临时文件，任何序列化/磁盘写失败都不会先破坏已有成品。
    with tempfile.TemporaryDirectory(dir=output.parent) as folder:
        pending = [Path(folder)/str(index) for index in range(4)]
        for path,text in zip(pending,values):
            path.write_text(text,encoding='utf-8',newline='\n')
        now = [(path.stat().st_size,path.stat().st_mtime_ns) if path.exists() else None for path in paths]
        if before != now:
            raise ValueError('生成期间输出文件发生变化，已停止发布')
        # 多文件无法做单次原子替换；manifest作为最后提交标记，携带其它三份的SHA。
        for index in [1,2,0,3]:
            pending[index].replace(paths[index])
    return manifest


def choose_files(inputs, output):
    import tkinter as tk
    from tkinter import filedialog
    try:
        root=tk.Tk()
    except tk.TclError:
        raise ValueError('无法打开本地选框；请使用命令行提供两份日志与--output') from None
    root.withdraw()
    try:
        if not inputs:
            first=filedialog.askopenfilename(title='选择请求日志（requests.jsonl 或 route.jsonl）',filetypes=[('JSONL日志','*.jsonl'),('所有文件','*.*')])
            if not first:return None
            second=filedialog.askopenfilename(title='选择工具日志（tools.jsonl 或 events.jsonl）',initialdir=str(Path(first).parent),filetypes=[('JSONL日志','*.jsonl'),('所有文件','*.*')])
            if not second:return None
            inputs=[first,second]
        if output is None:
            selected=filedialog.asksaveasfilename(title='保存agent离线时间线',initialdir=str(Path(inputs[0]).parent),initialfile='agent离线时间线.html',defaultextension='.html',filetypes=[('离线HTML','*.html')])
            if not selected:return None
            output=selected
        return inputs,output
    except tk.TclError:
        raise ValueError('本地文件选框发生错误；请使用命令行提供输入与输出') from None
    finally:
        root.destroy()


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('inputs',nargs='*',help='请求日志、工具日志（按此顺序）；省略时使用选框')
    parser.add_argument('--output',type=Path,help='HTML输出路径；省略时使用保存选框')
    parser.add_argument('--format',choices=['auto','native','route'],default='auto',help='自动识别或显式指定缺事件日志格式')
    parser.add_argument('--no-open',action='store_true',help='只生成，不打开浏览器')
    parser.add_argument('--overwrite',action='store_true',help='明确替换HTML及三份同名附属文件')
    args=parser.parse_args(argv)
    if len(args.inputs) not in (0,2):
        parser.error('需要两份JSONL：先请求日志，再工具日志；也可不传文件使用选框')
    try:
        inputs,output=args.inputs,args.output
        if not inputs or output is None:
            selected=choose_files(inputs,output)
            if selected is None:
                print('已取消，没有生成文件。')
                return 0
            inputs,output=selected
        manifest=export_import(*inputs,output,args.format,overwrite=args.overwrite,allow_html_replace=args.output is None)
        print('已生成agent离线HTML、Trace、逐请求边界与审计清单。')
        print(json.dumps(manifest['metrics'],ensure_ascii=False,indent=2))
        if not args.no_open:
            webbrowser.open(Path(output).resolve().as_uri())
        return 0
    except (OSError,ValueError,RuntimeError) as exc:
        # OSError可能含个人路径，不把异常正文复制到终端/分享材料。
        print('导入失败：'+(str(exc) if isinstance(exc,ValueError) else '无法读取输入、写入输出或打开本地选框。'),file=sys.stderr)
        return 1


if __name__=='__main__':
    raise SystemExit(main())
