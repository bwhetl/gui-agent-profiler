"""实际 MCP 验收；默认只读状态。--interactive 经用户确认后仅操作自建测试窗口。"""
import argparse
import asyncio
import json
from pathlib import Path
import queue
import threading
import time
import sys

ROOT = Path(__file__).resolve().parents[1]


async def verify(interactive, ui_call=None, input_only=False):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from mcp.types import CallToolResult
    result = {'interactive': interactive}
    parameters = StdioServerParameters(command=str(ROOT / '.venv/Scripts/python.exe'),
        args=['-B', '-X', 'utf8', str(ROOT / 'host/mcp_server.py'), '--config', str(ROOT / 'config/host.json')])
    async with stdio_client(parameters) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result['tools'] = [v.name for v in (await session.list_tools()).tools]
            assert 'ga_exec' not in result['tools']
            async def call(name, args=None):
                response = await session.call_tool(name, args or {})
                text = next(v.text for v in response.content if v.type == 'text')
                if response.is_error: raise RuntimeError(text)
                return json.loads(text)
            state = await call('ga_status')
            assert state['target'] == 'host' and not state['session_open']
            result['target'] = state['target']
            if not interactive: return result
            try:
                print('等待本机确认窗；确认后只操作本程序的空白测试框。' + ('本轮完成后自动交还输入。' if input_only else '输入测试结束后，请长按 Esc 1.2 秒接管。'), flush=True)
                observed = await call('ga_observe', {'monitor': 0})
                windows = (await call('ga_windows'))['windows']
                target = next(v for v in windows if v['title'] == 'GA 本机验收 · 空白测试窗口')
                value = await call('ga_window', {'window_id': target['id'], 'action': 'activate'})
                frame = value['frame']
                x, y = ui_call('point')
                origin, size = frame['capture_origin'], frame.get('size', frame['image_size'])
                point = [round((n - o) * (v - 1) / max(1, s - 1)) for n,o,s,v in zip((x,y), origin, size, frame['image_size'])]
                assert all(0 <= v < edge for v,edge in zip(point, frame['image_size']))
                applied = await call('ga_act', {'frame_id': frame['frame_id'], 'actions': [
                    {'action': 'click', 'point_px': point}, {'action': 'type_text', 'text': 'GA 本机输入验收'}], 'settle_s': .3})
                result['submitted_events'] = sum(v['submitted_events'] for v in applied['receipts'])
                result['entry_value'] = ui_call('text')
                result['entry_matches'] = result['entry_value'] == 'GA 本机输入验收'
                if not result['entry_matches']: raise AssertionError('测试框实际文字与预期不一致：'+repr(result['entry_value']))
                if input_only:
                    result['input_only'] = True
                    return result
                print('短文本输入已核对。现在请长按 Esc 1.2 秒接管；可先尝试移动鼠标，普通输入应被屏蔽。', flush=True)
                deadline = time.monotonic() + 45
                while time.monotonic() < deadline:
                    state = await call('ga_status')
                    if not state['session_open'] and state['cancelled_reason']:
                        break
                    await asyncio.sleep(.1)
                result['long_escape_verified'] = '长按 Esc' in (state.get('cancelled_reason') or '')
                result['human_input_restored'] = not state['session_open'] and state['input']['owner'] == 'human'
                result['cancelled_reason'] = state.get('cancelled_reason')
            finally:
                await call('ga_control', {'action': 'close'})
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--interactive', action='store_true')
    parser.add_argument('--input-only', action='store_true')
    args = parser.parse_args()
    if not args.interactive:
        print(json.dumps(asyncio.run(verify(False)), ensure_ascii=False)); return
    sys.path.insert(0, str(ROOT/'runtime/app'))
    from desktop_backend import initialize_dpi
    initialize_dpi()
    import tkinter as tk
    root = tk.Tk(); root.title('GA 本机验收 · 空白测试窗口'); root.geometry('620x200+150+160')
    tk.Label(root, text='仅供 GA 输入验收，结果不会发往其他程序。\n确认控制后，长按 Esc 约1.2秒接管。', font=('Microsoft YaHei', 12)).pack(pady=18)
    entry = tk.Entry(root, font=('Microsoft YaHei', 14), width=38); entry.pack(pady=8)
    jobs = queue.Queue(); finished = threading.Event(); output = {}
    def ui_call(method):
        done, values = threading.Event(), {}
        jobs.put((method, values, done))
        if not done.wait(5): raise RuntimeError('验收窗口响应超时')
        return values['result']
    def pump():
        while not jobs.empty():
            method, values, done = jobs.get_nowait()
            values['result'] = (entry.winfo_rootx()+60, entry.winfo_rooty()+15) if method == 'point' else entry.get()
            done.set()
        if finished.is_set(): root.destroy()
        else: root.after(20, pump)
    def worker():
        try: output.update(asyncio.run(verify(True, ui_call, args.input_only)))
        except Exception as error: output['error'] = str(error)
        finally: finished.set()
    root.after(200, lambda: threading.Thread(target=worker, daemon=True).start())
    root.after(20, pump); root.mainloop()
    target = ROOT / 'results/host_backend' / ('input-only.json' if args.input_only else 'interactive.json'); target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(output, ensure_ascii=False))


if __name__ == '__main__': main()
