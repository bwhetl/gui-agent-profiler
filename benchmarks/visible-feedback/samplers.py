"""只在调用方完成客体核验并创建自有窗口后实例化。两臂均返回实际桌面 ROI。"""

import ctypes
import hashlib
import os
import threading
import time
import uuid
from ctypes import wintypes

from sentinel import ROI, extract

QPC = time.perf_counter_ns


class WindowNotice:
    def __init__(self, hwnd):
        from winrt.windows.graphics.capture import Direct3D11CaptureFramePool
        from winrt.windows.graphics.capture.interop import create_for_window
        from winrt.windows.graphics.directx import DirectXPixelFormat
        from winrt.windows.graphics.directx.direct3d11.interop import (
            D3dDriverType,
            create_direct3d11_device,
        )

        self.signal = threading.Condition()
        self.latest = None
        self.count = 0
        self.error = None
        self.item = create_for_window(hwnd)
        self.device = create_direct3d11_device(driver_type=D3dDriverType.WARP)
        self.pool = Direct3D11CaptureFramePool.create_free_threaded(
            self.device,
            DirectXPixelFormat.B8_G8_R8_A8_UINT_NORMALIZED,
            2,
            self.item.size,
        )
        self.session = self.pool.create_capture_session(self.item)
        self.session.is_cursor_capture_enabled = False

        def on_frame(sender, args):
            stamp = QPC()
            try:
                frame = sender.try_get_next_frame()
                if frame is None:
                    return
                frame.close()
            except Exception as exc:  # noqa: BLE001 - 将回调线程异常传回采集线程并拒绝本动作。
                with self.signal:
                    self.error = repr(exc)
                    self.signal.notify()
                return
            with self.signal:
                self.count += 1
                self.latest = (self.count, stamp)
                self.signal.notify()

        self.token = self.pool.add_frame_arrived(on_frame)
        self.session.start_capture()

    def next(self, start, end):
        with self.signal:
            while QPC() < end:
                if self.error:
                    raise RuntimeError(self.error)
                if self.latest and self.latest[1] >= start:
                    notice, self.latest = self.latest, None
                    return notice
                self.signal.wait(max(0, (end - QPC()) / 1e9))
        return None

    def close(self):
        self.pool.remove_frame_arrived(self.token)
        self.session.close()
        self.pool.close()
        self.device.close()


class OwnedDesktopROI:
    def __init__(self, fixture):
        import mss
        import win32gui as g
        import win32process as proc

        self.g, self.proc, self.fixture = g, proc, fixture
        self.geometry = self.rect(fixture.target)
        if self.geometry[2:] != (224, 112):
            raise RuntimeError("自有客户区尺寸不符")
        x, y = self.geometry[:2]
        dx, dy, w, h = ROI
        self.region = {"left": x + dx, "top": y + dy, "width": w, "height": h}
        self.u = ctypes.WinDLL("user32", use_last_error=True)
        self.u.OpenInputDesktop.restype = wintypes.HANDLE
        self.u.CloseDesktop.argtypes = [wintypes.HANDLE]
        self.u.GetUserObjectInformationW.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        self.checked()
        self.cam = mss.MSS()

    def rect(self, hw):
        return (*self.g.ClientToScreen(hw, (0, 0)), *self.g.GetClientRect(hw)[2:])

    def checked(self):
        desktop = self.u.OpenInputDesktop(0, False, 1)
        if not desktop:
            raise RuntimeError("无法核验交互桌面")
        try:
            name = ctypes.create_unicode_buffer(128)
            used = wintypes.DWORD()
            if (
                not self.u.GetUserObjectInformationW(
                    desktop, 2, name, ctypes.sizeof(name), ctypes.byref(used)
                )
                or name.value != "Default"
            ):
                raise RuntimeError("交互桌面已改变")
        finally:
            self.u.CloseDesktop(desktop)
        g = self.g
        f = self.fixture
        h = f.target
        if (
            not g.IsWindow(h)
            or self.proc.GetWindowThreadProcessId(h)[1] != os.getpid()
            or g.GetClassName(h) != f.name
        ):
            raise RuntimeError("窗口身份变化")
        if g.GetForegroundWindow() != h or self.rect(h) != self.geometry:
            raise RuntimeError("前台或位置尺寸变化")
        r = self.region
        x, y, w, ht = r["left"], r["top"], r["width"], r["height"]
        cursor = g.GetTopWindow(0)
        cover = False
        while cursor and cursor != h:
            if g.IsWindowVisible(cursor) and not g.IsIconic(cursor):
                a, b, c, d = g.GetWindowRect(cursor)
                if a < x + w and x < c and b < y + ht and y < d:
                    if (
                        cursor != f.cover
                        or self.proc.GetWindowThreadProcessId(cursor)[1] != os.getpid()
                        or g.GetClassName(cursor) != f.name
                    ):
                        raise RuntimeError("其他窗口与 ROI 相交")
                    cover = True
            cursor = g.GetWindow(cursor, 2)
        if cursor != h:
            raise RuntimeError("无法验证窗口层级")
        expected = f.cover if cover else h
        for i in (0, w // 2, w - 1):
            for j in (0, ht // 2, ht - 1):
                if g.WindowFromPoint((x + i, y + j)) != expected:
                    raise RuntimeError("ROI 归属不一致")
        return "cover" if cover else "target"

    def read(self, action_id, source):
        owner = self.checked()
        start = QPC()
        shot = self.cam.grab(self.region)
        end = QPC()
        if self.checked() != owner:
            raise RuntimeError("采样期间遮挡改变")
        buf = shot.raw
        return {
            "action_id": action_id,
            "frame_id": uuid.uuid4().hex,
            "source": source,
            "owner": owner,
            "scope": "visible_desktop_roi",
            "start_qpc": start,
            "end_qpc": end,
            "pixels": extract(buf, shot.width).hex(),
            "sha256": hashlib.sha256(buf).hexdigest(),
        }

    def close(self):
        self.cam.close()
