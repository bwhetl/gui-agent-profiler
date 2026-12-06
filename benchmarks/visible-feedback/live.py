"""显式操作入口。先核验本机为操作者指定的无网卡 Hyper-V 客体，再创建测试窗口。"""

import argparse
import ctypes
import json
import os
import secrets
import subprocess
import threading
import time
import uuid
from pathlib import Path

from sentinel import DARK, LIGHT, OFF, ON, decode


def verify_vm(value, confirmation):
    if os.name != "nt" or confirmation != "OWN-WINDOW-ONLY":
        raise SystemExit("需要 Windows 客体和明确确认")
    guest_uuid = uuid.UUID(value)
    if guest_uuid.int in (0, 2**128 - 1):
        raise SystemExit("无效客体 UUID")
    code = """$ErrorActionPreference='Stop'
$c=Get-CimInstance Win32_ComputerSystem
[pscustomobject]@{m=$c.Manufacturer;model=$c.Model;uuid=(Get-CimInstance Win32_ComputerSystemProduct).UUID;nic=@(Get-NetAdapter).Count}|ConvertTo-Json -Compress"""
    p = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", code],
        capture_output=True,
        timeout=12,
        check=True,
    )
    facts = json.loads(p.stdout.decode("utf-8-sig"))
    if (
        facts["m"] != "Microsoft Corporation"
        or facts["model"] != "Virtual Machine"
        or uuid.UUID(facts["uuid"]) != guest_uuid
        or facts["nic"] != 0
    ):
        raise SystemExit("客体身份、UUID 或零网卡条件未满足")
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))


class Fixture:
    def __init__(self):
        import win32api as api
        import win32con as wc
        import win32gui as g

        self.g, self.wc = g, wc
        self.name = "OwnedMarker_" + secrets.token_hex(8)
        self.nonce = secrets.randbelow(65534) + 1
        self.value = 0
        self.target = self.cover = None
        self.hinst = api.GetModuleHandle(None)
        palette = [(27, 38, 43), tuple(ON), tuple(OFF), tuple(DARK), tuple(LIGHT)]
        self.brush = [
            g.CreateSolidBrush(r + 256 * m + 65536 * b) for r, m, b in palette
        ]
        cls = g.WNDCLASS()
        cls.hInstance = self.hinst
        cls.lpszClassName = self.name
        cls.lpfnWndProc = self.proc
        g.RegisterClass(cls)
        self.target = g.CreateWindowEx(
            wc.WS_EX_TOPMOST,
            self.name,
            "Owned marker",
            wc.WS_POPUP,
            120,
            120,
            224,
            112,
            0,
            0,
            self.hinst,
            None,
        )
        self.cover = g.CreateWindowEx(
            wc.WS_EX_TOPMOST | wc.WS_EX_NOACTIVATE,
            self.name,
            "Owned cover",
            wc.WS_POPUP,
            120,
            120,
            224,
            112,
            0,
            0,
            self.hinst,
            None,
        )
        g.ShowWindow(self.target, wc.SW_SHOW)
        if g.GetForegroundWindow() != self.target:
            import pywintypes

            try:
                g.SetForegroundWindow(self.target)
            except pywintypes.error as exc:
                self.close()
                raise RuntimeError("系统拒绝激活自建窗口") from exc
        g.UpdateWindow(self.target)
        if g.GetForegroundWindow() != self.target:
            self.close()
            raise RuntimeError("无法取得自有前台，已停止")

    def proc(self, h, msg, wp, lp):
        g, w = self.g, self.wc
        if msg != w.WM_PAINT:
            return g.DefWindowProc(h, msg, wp, lp)
        dc, ps = g.BeginPaint(h)
        try:
            value = 239 if h == self.cover else self.value
            nonce = self.nonce ^ 65535 if h == self.cover else self.nonce
            g.FillRect(dc, (0, 0, 224, 112), self.brush[0])
            g.FillRect(dc, (8, 38, 45, 71), self.brush[1 if value else 2])
            for n, v, y in [(16, nonce, 8), (8, value, 80)]:
                for k in range(n):
                    x = 8 + 7 * k
                    g.FillRect(dc, (x, y, x + 7, y + 9), self.brush[3 + ((v >> k) & 1)])
            ctypes.windll.gdi32.GdiFlush()
        finally:
            g.EndPaint(h, ps)
        return 0

    def paint(self, value):
        self.value = value
        self.g.RedrawWindow(
            self.target, None, 0, self.wc.RDW_INVALIDATE | self.wc.RDW_UPDATENOW
        )

    def wait(self, seconds):
        end = time.perf_counter() + seconds
        while time.perf_counter() < end:
            self.g.PumpWaitingMessages()
            time.sleep(min(0.004, max(0, end - time.perf_counter())))

    def show_cover(self, show):
        g, w = self.g, self.wc
        if show:
            g.SetWindowPos(
                self.cover,
                w.HWND_TOPMOST,
                120,
                120,
                224,
                112,
                w.SWP_SHOWWINDOW | w.SWP_NOACTIVATE,
            )
            g.UpdateWindow(self.cover)
        else:
            g.ShowWindow(self.cover, w.SW_HIDE)
        ctypes.windll.dwmapi.DwmFlush()

    def close(self):
        g = self.g
        for h in (self.cover, self.target):
            if h and g.IsWindow(h):
                g.DestroyWindow(h)
        g.UnregisterClass(self.name, self.hinst)
        for b in self.brush:
            g.DeleteObject(b)


def trial(f, method, case, duration, value):
    from samplers import QPC, OwnedDesktopROI, WindowNotice

    result = {
        "action_id": uuid.uuid4().hex,
        "case": case,
        "ms": duration,
        "expected": value,
        "nonce": f.nonce,
        "method": method,
        "rows": [],
    }
    aid = result["action_id"]
    ready = threading.Event()
    go = threading.Event()

    def observe():
        roi = ticks = None
        try:
            roi = OwnedDesktopROI(f)
            if method == "notice":
                ticks = WindowNotice(f.target)
            base = roi.read(aid, {"kind": "baseline"})
            if base["owner"] != "target" or decode(bytes.fromhex(base["pixels"])) != (
                f.nonce,
                0,
            ):
                raise RuntimeError("基线哨兵未通过")
            ready.set()
            if not go.wait(3):
                raise TimeoutError("起点握手超时")
            start = QPC()
            end = start + 650_000_000
            while QPC() < end:
                if ticks:
                    signal = ticks.next(start, end)
                    if signal is None:
                        break
                    source = {
                        "kind": "window_notice",
                        "notice_seq": signal[0],
                        "notice_qpc": signal[1],
                    }
                else:
                    source = {"kind": "roi_timer", "tick_qpc": QPC()}
                row = roi.read(aid, source)
                result["rows"].append(row)
                if (
                    row["owner"] == "target"
                    and row["sha256"] != base["sha256"]
                    and "candidate" not in result
                ):
                    result["candidate"] = row["frame_id"]
                if not ticks:
                    time.sleep(0.055)
            current = roi.read(aid, {"kind": "end"})
            result["current"] = current
            if current["owner"] != "target":
                result.pop("candidate", None)
        except Exception as e:  # noqa: BLE001 - 子线程必须把所有采样失败写入本动作拒绝回执。
            result.pop("candidate", None)
            result["refused"] = f"{type(e).__name__}: {e}"
        finally:
            if ticks:
                ticks.close()
            if roi:
                roi.close()
            ready.set()

    t = threading.Thread(target=observe, daemon=True)
    t.start()
    limit = time.monotonic() + 5
    while not ready.is_set() and time.monotonic() < limit:
        f.wait(0.01)
    if not ready.is_set():
        raise TimeoutError("采样器未就绪")
    go.set()
    if "refused" not in result:
        f.wait(0.08)
        if case == "cover":
            f.show_cover(True)
        if case == "move":
            f.g.SetWindowPos(
                f.target, f.wc.HWND_TOPMOST, 155, 135, 224, 112, f.wc.SWP_NOACTIVATE
            )
        f.wait(0.12)
        f.paint(value)
        f.wait(duration / 1000)
        f.paint(0)
    limit = time.monotonic() + 3
    while t.is_alive() and time.monotonic() < limit:
        f.wait(0.01)
    if t.is_alive():
        raise TimeoutError("采样器未退出")
    f.show_cover(False)
    f.g.SetWindowPos(
        f.target, f.wc.HWND_TOPMOST, 120, 120, 224, 112, f.wc.SWP_NOACTIVATE
    )
    f.paint(0)
    f.wait(0.12)
    return result


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--vm-uuid", required=True)
    ap.add_argument("--confirm", required=True)
    ap.add_argument("--method", choices=["poll", "notice"], required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    if args.out.exists():
        ap.error("输出必须为新文件")
    verify_vm(args.vm_uuid, args.confirm)
    f = Fixture()
    records = []
    try:
        for case, ms in [
            ("visible", 33),
            ("visible", 67),
            ("visible", 180),
            ("cover", 180),
            ("move", 180),
        ]:
            records.append(trial(f, args.method, case, ms, secrets.randbelow(210) + 1))
    finally:
        f.close()
        with args.out.open("x", encoding="utf8") as out:
            json.dump(records, out, indent=2, ensure_ascii=False)
    for r in records:
        candidate = next(
            (x for x in r["rows"] if x["frame_id"] == r.get("candidate")), None
        )
        hit = candidate and decode(bytes.fromhex(candidate["pixels"])) == (
            r["nonce"],
            r["expected"],
        )
        print(r["case"], r["ms"], "命中" if hit else "未命中", r.get("refused", ""))


if __name__ == "__main__":
    main()
