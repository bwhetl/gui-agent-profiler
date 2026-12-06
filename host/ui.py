"""原生确认窗与排除捕获的小提示窗，窗口创建/销毁均在所属线程。"""
from contextlib import contextmanager
import ctypes
import queue
import sys
import threading
import time
import uuid


class HostUI:
    def __init__(self):
        if sys.getwindowsversion().build < 19041:
            raise RuntimeError('本机提示层要求 Windows 10 2004 或更新系统，以支持排除捕获')
        self.commands = queue.Queue()
        self.ready = threading.Event()
        self.error = None
        self.hwnd = None
        self.capture_exclusion = False
        self.closed = False
        self.thread = threading.Thread(target=self._run, name='ga-host-ui', daemon=True)
        self.thread.start()
        if not self.ready.wait(5) or self.error:
            raise RuntimeError(self.error or '本机提示层初始化超时')

    def request(self, command, timeout=125):
        result, done = {}, threading.Event()
        self.commands.put((command, result, done))
        if not done.wait(timeout):
            raise RuntimeError('本机用户确认或提示层响应超时')
        if 'error' in result:
            raise RuntimeError(result['error'])
        return result.get('value')

    def confirm(self):
        return self.request('confirm')

    def show(self):
        return self.request('show', 5)

    def hide(self):
        return self.request('hide', 5)

    def event(self, *_args, **_kwargs):
        pass

    @contextmanager
    def capture(self):
        if not self.capture_exclusion or not self.thread.is_alive() or self.error:
            raise RuntimeError('本机提示层未确认排除捕获，禁止截图和输入')
        yield  # 不隐藏、不闪烁；Windows 合成器直接将该窗口排除捕获。

    @contextmanager
    def input_pass_through(self):
        yield

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.commands.put(('close', {}, threading.Event()))
        self.thread.join(3)

    def _run(self):
        import win32api as api
        import win32con as con
        import win32gui as gui
        try:
            from desktop_backend import initialize_dpi
            initialize_dpi()
            name = 'GAHostHUD_' + uuid.uuid4().hex
            brush = gui.CreateSolidBrush(api.RGB(39, 34, 30))

            def procedure(hwnd, message, wp, lp):
                if message == con.WM_NCHITTEST:
                    return con.HTTRANSPARENT
                if message == con.WM_MOUSEACTIVATE:
                    return con.MA_NOACTIVATE
                if message == con.WM_PAINT:
                    dc, paint = gui.BeginPaint(hwnd)
                    try:
                        gui.SetTextColor(dc, api.RGB(255, 231, 194))
                        gui.SetBkMode(dc, con.TRANSPARENT)
                        font = gui.GetStockObject(17)  # DEFAULT_GUI_FONT
                        gui.SelectObject(dc, font)
                        gui.DrawText(dc, 'GA 操作中 · 长按 Esc 接管', -1,
                                     (10, 0, 212, 26), con.DT_SINGLELINE | con.DT_VCENTER)
                    finally:
                        gui.EndPaint(hwnd, paint)
                    return 0
                return gui.DefWindowProc(hwnd, message, wp, lp)

            cls = gui.WNDCLASS()
            cls.hInstance = api.GetModuleHandle(None)
            cls.lpszClassName = name
            cls.lpfnWndProc = procedure
            cls.hbrBackground = brush
            gui.RegisterClass(cls)
            x, y, right, bottom = api.GetMonitorInfo(api.MonitorFromPoint((0, 0), con.MONITOR_DEFAULTTOPRIMARY))['Work']
            self.hwnd = gui.CreateWindowEx(con.WS_EX_TOOLWINDOW | con.WS_EX_NOACTIVATE |
                con.WS_EX_TRANSPARENT | con.WS_EX_LAYERED, name, 'GUI-Agent 操作提示 · 本机',
                con.WS_POPUP, right - 230, y + 10, 220, 26, 0, 0, cls.hInstance, None)
            gui.SetLayeredWindowAttributes(self.hwnd, 0, 165, con.LWA_ALPHA)
            gui.SetWindowRgn(self.hwnd, gui.CreateRoundRectRgn(0, 0, 221, 27, 14, 14), True)
            affinity = ctypes.WinDLL('user32', use_last_error=True).SetWindowDisplayAffinity
            affinity.argtypes = [ctypes.c_void_p, ctypes.c_uint]
            affinity.restype = ctypes.c_int
            # WDA_EXCLUDEFROMCAPTURE 要求 Windows 10 2004+；失败就拒绝启用本机控制。
            if not affinity(self.hwnd, 0x11):
                raise ctypes.WinError(ctypes.get_last_error())
            get_affinity = ctypes.WinDLL('user32', use_last_error=True).GetWindowDisplayAffinity
            get_affinity.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint)]
            value = ctypes.c_uint()
            if not get_affinity(self.hwnd, ctypes.byref(value)) or value.value != 0x11:
                raise RuntimeError('Windows 未确认提示层排除捕获')
            self.capture_exclusion = True
            self.ready.set()
            while not self.closed:
                gui.PumpWaitingMessages()
                try:
                    command, result, done = self.commands.get(timeout=.02)
                except queue.Empty:
                    continue
                try:
                    if command == 'confirm':
                        # 原生非模态循环，确认等待时不安装钩子；120秒超时默认取消。
                        result['value'] = self._confirm(gui, api, con, cls.hInstance)
                    elif command == 'show':
                        gui.SetWindowPos(self.hwnd, con.HWND_TOPMOST, 0, 0, 0, 0,
                            con.SWP_NOMOVE | con.SWP_NOSIZE | con.SWP_NOACTIVATE | con.SWP_SHOWWINDOW)
                        gui.UpdateWindow(self.hwnd)
                        ctypes.windll.dwmapi.DwmFlush()
                    elif command == 'hide':
                        gui.ShowWindow(self.hwnd, con.SW_HIDE)
                    elif command == 'verify_capture_exclusion':
                        result['value'] = self._verify_capture(gui, con, cls.hInstance)
                    elif command == 'close':
                        self.closed = True
                except Exception as error:
                    result['error'] = str(error)
                finally:
                    done.set()
        except Exception as error:
            self.error = str(error)
            self.ready.set()
        finally:
            if self.hwnd:
                gui.DestroyWindow(self.hwnd)
                self.hwnd = None

    def _verify_capture(self, gui, con, instance):
        """只在无输入钩子的独立验收中使用；只采样自建白色窗口区域，不保存桌面图。"""
        import mss
        x, y, right, bottom = gui.GetWindowRect(self.hwnd)
        test = gui.CreateWindowEx(con.WS_EX_TOOLWINDOW | con.WS_EX_NOACTIVATE, 'STATIC',
            'GUI-Agent 操作提示 · 截图排除测试', con.WS_POPUP | con.SS_WHITERECT,
            x, y, right-x, bottom-y, 0, 0, instance, None)
        try:
            gui.ShowWindow(self.hwnd, con.SW_HIDE)
            gui.SetWindowPos(test, con.HWND_TOPMOST, x, y, right-x, bottom-y,
                            con.SWP_NOACTIVATE | con.SWP_SHOWWINDOW)
            gui.UpdateWindow(test); ctypes.windll.dwmapi.DwmFlush()
            region = {'left': x, 'top': y, 'width': right-x, 'height': bottom-y}
            with mss.MSS() as camera:
                before = camera.grab(region).rgb
                gui.SetWindowPos(self.hwnd, con.HWND_TOPMOST, 0, 0, 0, 0,
                    con.SWP_NOMOVE | con.SWP_NOSIZE | con.SWP_NOACTIVATE | con.SWP_SHOWWINDOW)
                gui.UpdateWindow(self.hwnd); ctypes.windll.dwmapi.DwmFlush()
                after = camera.grab(region).rgb
            return {'capture_exclusion': self.capture_exclusion, 'visible': bool(gui.IsWindowVisible(self.hwnd)),
                    'pixels_equal': before == after, 'sampled_size': [right-x, bottom-y],
                    'sample_not_black': any(before), 'host_input_events': 0}
        finally:
            gui.ShowWindow(self.hwnd, con.SW_HIDE)
            gui.DestroyWindow(test)

    def _confirm(self, gui, api, con, instance):
        accepted = [None]
        name = 'GAHostConsent_' + uuid.uuid4().hex

        def handler(hwnd, msg, wp, lp):
            if msg == con.WM_KEYDOWN and wp == con.VK_ESCAPE:
                accepted[0] = False
                return 0
            if msg == con.WM_COMMAND:
                accepted[0] = (wp & 0xffff) == 101
                return 0
            if msg == con.WM_CLOSE:
                accepted[0] = False
                return 0
            return gui.DefWindowProc(hwnd, msg, wp, lp)

        cls = gui.WNDCLASS()
        cls.hInstance, cls.lpszClassName, cls.lpfnWndProc = instance, name, handler
        cls.hbrBackground = con.COLOR_WINDOW + 1
        gui.RegisterClass(cls)
        left, top, right, bottom = api.GetMonitorInfo(api.MonitorFromPoint((0, 0), con.MONITOR_DEFAULTTOPRIMARY))['Work']
        window = gui.CreateWindowEx(con.WS_EX_TOPMOST, name, 'GUI Agent：本机控制确认',
            con.WS_OVERLAPPED | con.WS_CAPTION | con.WS_SYSMENU,
            left + (right-left-550)//2, top + (bottom-top-220)//2, 550, 220, 0, 0, instance, None)
        try:
            gui.CreateWindow('STATIC', 'GA 即将控制这台电脑的前台桌面并读取截图。\n\n普通键鼠输入将暂时屏蔽。长按 Esc 约 1.2 秒即可接管。\n控制结束、进程退出或异常时自动恢复输入。',
                con.WS_CHILD | con.WS_VISIBLE, 22, 20, 500, 110, window, 0, instance, None)
            gui.CreateWindow('BUTTON', '允许本次控制', con.WS_CHILD | con.WS_VISIBLE | con.WS_TABSTOP,
                             250, 140, 130, 32, window, 101, instance, None)
            gui.CreateWindow('BUTTON', '取消', con.WS_CHILD | con.WS_VISIBLE | con.WS_TABSTOP,
                             395, 140, 95, 32, window, 102, instance, None)
            gui.ShowWindow(window, con.SW_SHOW)
            try: gui.SetForegroundWindow(window)
            except Exception: pass
            deadline = time.monotonic() + 120
            while accepted[0] is None and not self.closed and time.monotonic() < deadline:
                gui.PumpWaitingMessages()
                time.sleep(.02)
            return accepted[0] is True
        finally:
            gui.DestroyWindow(window)
