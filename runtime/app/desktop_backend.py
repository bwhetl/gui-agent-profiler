"""本项目独立的 Windows 执行端：Win32 输入和 MSS 截图，不依赖 Codex/Sky。"""
from __future__ import annotations

import argparse
from frame_coordinates import point_on_source
import ctypes as c
from ctypes import wintypes as w
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import threading
import time
import uuid
from contextlib import nullcontext

from project_paths import ROOT, DATA
import observation
INPUT_TAG = 0x47554941
ULONG_PTR = w.WPARAM
LRESULT = w.LPARAM


class DesktopError(RuntimeError):
    pass


class DesktopPaused(DesktopError):
    pass


class ActionRejected(DesktopError):
    """输入发出前拒绝了模型动作，可以用新截图作有界纠正。"""
    pass


class DesktopStopped(DesktopError):
    pass


class MOUSEINPUT(c.Structure):
    _fields_ = [('dx', w.LONG), ('dy', w.LONG), ('mouseData', w.DWORD),
                ('dwFlags', w.DWORD), ('time', w.DWORD), ('dwExtraInfo', ULONG_PTR)]


class KEYBDINPUT(c.Structure):
    _fields_ = [('wVk', w.WORD), ('wScan', w.WORD), ('dwFlags', w.DWORD),
                ('time', w.DWORD), ('dwExtraInfo', ULONG_PTR)]


class HARDWAREINPUT(c.Structure):
    _fields_ = [('uMsg', w.DWORD), ('wParamL', w.WORD), ('wParamH', w.WORD)]


class INPUTUNION(c.Union):
    _fields_ = [('mi', MOUSEINPUT), ('ki', KEYBDINPUT), ('hi', HARDWAREINPUT)]


class INPUT(c.Structure):
    _anonymous_ = ('u',)
    _fields_ = [('type', w.DWORD), ('u', INPUTUNION)]


class KBDLLHOOKSTRUCT(c.Structure):
    _fields_ = [('vkCode', w.DWORD), ('scanCode', w.DWORD), ('flags', w.DWORD),
                ('time', w.DWORD), ('dwExtraInfo', ULONG_PTR)]


class MSLLHOOKSTRUCT(c.Structure):
    _fields_ = [('pt', w.POINT), ('mouseData', w.DWORD), ('flags', w.DWORD),
                ('time', w.DWORD), ('dwExtraInfo', ULONG_PTR)]


class MONITORINFO(c.Structure):
    _fields_ = [('cbSize', w.DWORD), ('rcMonitor', w.RECT), ('rcWork', w.RECT), ('dwFlags', w.DWORD)]


class WNDCLASSEX(c.Structure):
    _fields_ = [('cbSize', w.UINT), ('style', w.UINT), ('lpfnWndProc', c.c_void_p),
                ('cbClsExtra', c.c_int), ('cbWndExtra', c.c_int), ('hInstance', w.HINSTANCE),
                ('hIcon', w.HANDLE), ('hCursor', w.HANDLE), ('hbrBackground', w.HBRUSH),
                ('lpszMenuName', w.LPCWSTR), ('lpszClassName', w.LPCWSTR), ('hIconSm', w.HANDLE)]


_dlls = None
_activation_class_name = None


def apis():
    global _dlls
    if os.name != 'nt':
        raise DesktopError('独立桌面执行器需要 Windows')
    if _dlls:
        return _dlls
    u = c.WinDLL('user32', use_last_error=True)
    k = c.WinDLL('kernel32', use_last_error=True)
    d = c.WinDLL('dwmapi', use_last_error=True)
    signatures = [
        (u, 'EnumWindows', [c.c_void_p, w.LPARAM], w.BOOL),
        (u, 'IsWindow', [w.HWND], w.BOOL),
        (u, 'IsWindowVisible', [w.HWND], w.BOOL),
        (u, 'IsIconic', [w.HWND], w.BOOL),
        (u, 'IsZoomed', [w.HWND], w.BOOL),
        (u, 'GetWindowThreadProcessId', [w.HWND, c.POINTER(w.DWORD)], w.DWORD),
        (u, 'GetWindowTextLengthW', [w.HWND], c.c_int),
        (u, 'GetWindowTextW', [w.HWND, w.LPWSTR, c.c_int], c.c_int),
        (u, 'GetWindowRect', [w.HWND, c.POINTER(w.RECT)], w.BOOL),
        (u, 'GetClientRect', [w.HWND, c.POINTER(w.RECT)], w.BOOL),
        (u, 'ClientToScreen', [w.HWND, c.POINTER(w.POINT)], w.BOOL),
        (u, 'GetForegroundWindow', [], w.HWND),
        (u, 'SetForegroundWindow', [w.HWND], w.BOOL),
        (u, 'GetAncestor', [w.HWND, w.UINT], w.HWND),
        (u, 'WindowFromPoint', [w.POINT], w.HWND),
        (u, 'GetCursorPos', [c.POINTER(w.POINT)], w.BOOL),
        (u, 'ShowWindow', [w.HWND, c.c_int], w.BOOL),
        (u, 'ShowWindowAsync', [w.HWND, c.c_int], w.BOOL),
        (u, 'MonitorFromWindow', [w.HWND, w.DWORD], w.HANDLE),
        (u, 'GetMonitorInfoW', [w.HANDLE, c.POINTER(MONITORINFO)], w.BOOL),
        (u, 'CreateWindowExW', [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, c.c_int, c.c_int,
                              c.c_int, c.c_int, w.HWND, w.HMENU, w.HINSTANCE, c.c_void_p], w.HWND),
        (u, 'DestroyWindow', [w.HWND], w.BOOL),
        (u, 'RegisterClassExW', [c.POINTER(WNDCLASSEX)], w.WORD),
        (u, 'DefWindowProcW', [w.HWND, w.UINT, w.WPARAM, w.LPARAM], LRESULT),
        (u, 'SetWindowPos', [w.HWND, w.HWND, c.c_int, c.c_int, c.c_int, c.c_int, w.UINT], w.BOOL),
        (u, 'GetSystemMetrics', [c.c_int], c.c_int),
        (u, 'GetDpiForWindow', [w.HWND], w.UINT),
        (u, 'SetProcessDpiAwarenessContext', [c.c_void_p], w.BOOL),
        (u, 'GetThreadDpiAwarenessContext', [], c.c_void_p),
        (u, 'GetAwarenessFromDpiAwarenessContext', [c.c_void_p], c.c_int),
        (u, 'SendInput', [w.UINT, c.POINTER(INPUT), c.c_int], w.UINT),
        (u, 'GetAsyncKeyState', [c.c_int], c.c_short),
        (u, 'GetDoubleClickTime', [], w.UINT),
        (u, 'RegisterHotKey', [w.HWND, c.c_int, w.UINT, w.UINT], w.BOOL),
        (u, 'UnregisterHotKey', [w.HWND, c.c_int], w.BOOL),
        (u, 'SetWindowsHookExW', [c.c_int, c.c_void_p, w.HINSTANCE, w.DWORD], w.HANDLE),
        (u, 'UnhookWindowsHookEx', [w.HANDLE], w.BOOL),
        (u, 'CallNextHookEx', [w.HANDLE, c.c_int, w.WPARAM, w.LPARAM], LRESULT),
        (u, 'PeekMessageW', [c.POINTER(w.MSG), w.HWND, w.UINT, w.UINT, w.UINT], w.BOOL),
        (u, 'TranslateMessage', [c.POINTER(w.MSG)], w.BOOL),
        (u, 'DispatchMessageW', [c.POINTER(w.MSG)], LRESULT),
        (u, 'MsgWaitForMultipleObjectsEx', [w.DWORD, c.POINTER(w.HANDLE), w.DWORD, w.DWORD, w.DWORD], w.DWORD),
        (k, 'OpenProcess', [w.DWORD, w.BOOL, w.DWORD], w.HANDLE),
        (k, 'QueryFullProcessImageNameW', [w.HANDLE, w.DWORD, w.LPWSTR, c.POINTER(w.DWORD)], w.BOOL),
        (k, 'GetProcessTimes', [w.HANDLE, c.POINTER(w.FILETIME), c.POINTER(w.FILETIME), c.POINTER(w.FILETIME), c.POINTER(w.FILETIME)], w.BOOL),
        (k, 'CloseHandle', [w.HANDLE], w.BOOL),
        (k, 'CreateMutexW', [c.c_void_p, w.BOOL, w.LPCWSTR], w.HANDLE),
        (k, 'GetModuleHandleW', [w.LPCWSTR], w.HMODULE),
        (d, 'DwmGetWindowAttribute', [w.HWND, w.DWORD, c.c_void_p, w.DWORD], c.c_long),
    ]
    for dll, name, args, result in signatures:
        function = getattr(dll, name)
        function.argtypes, function.restype = args, result
    _dlls = u, k, d
    return _dlls


def initialize_dpi():
    u, _, _ = apis()
    u.SetProcessDpiAwarenessContext(c.c_void_p(-4))
    if u.GetAwarenessFromDpiAwarenessContext(u.GetThreadDpiAwarenessContext()) != 2:
        raise DesktopError('进程必须在创建界面前启用 Per Monitor DPI 感知')


def activation_window_class():
    global _activation_class_name
    if _activation_class_name is None:
        u, k, _ = apis()
        name = 'GUIAgentActivation_' + str(os.getpid())
        definition = WNDCLASSEX(cbSize=c.sizeof(WNDCLASSEX),
            lpfnWndProc=c.cast(u.DefWindowProcW, c.c_void_p), hInstance=k.GetModuleHandleW(None),
            hbrBackground=w.HBRUSH(16), lpszClassName=name)
        if not u.RegisterClassExW(c.byref(definition)):
            raise c.WinError(c.get_last_error())
        _activation_class_name = name
    return _activation_class_name


def process_identity(pid):
    _, k, _ = apis()
    handle = k.OpenProcess(0x1000, False, pid)
    if not handle:
        raise DesktopError(f'不能查询进程 {pid}')
    try:
        size = w.DWORD(32768)
        buffer = c.create_unicode_buffer(size.value)
        if not k.QueryFullProcessImageNameW(handle, 0, buffer, c.byref(size)):
            raise c.WinError(c.get_last_error())
        created, exited, kernel, user = (w.FILETIME() for _ in range(4))
        if not k.GetProcessTimes(handle, c.byref(created), c.byref(exited), c.byref(kernel), c.byref(user)):
            raise c.WinError(c.get_last_error())
        return buffer.value, (created.dwHighDateTime << 32) | created.dwLowDateTime
    finally:
        k.CloseHandle(handle)


def window_identity(hwnd):
    u, _, _ = apis()
    if not u.IsWindow(hwnd):
        raise DesktopError('目标窗口已关闭')
    pid = w.DWORD()
    u.GetWindowThreadProcessId(hwnd, c.byref(pid))
    app, created = process_identity(pid.value)
    buffer = c.create_unicode_buffer(u.GetWindowTextLengthW(hwnd) + 1)
    u.GetWindowTextW(hwnd, buffer, len(buffer))
    return {'id': int(hwnd), 'pid': pid.value, 'app': app, 'process_created': created, 'title': buffer.value}


def list_windows(executable='mindstudio-insight.exe'):
    initialize_dpi()
    u, _, _ = apis()
    windows = []
    callback_type = c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)

    @callback_type
    def visit(hwnd, _):
        if u.IsWindowVisible(hwnd):
            try:
                item = window_identity(hwnd)
                if Path(item['app']).name.lower() == executable.lower() and item['title'] == 'MindStudio Insight':
                    windows.append(item)
            except (DesktopError, OSError):
                pass
        return True

    if not u.EnumWindows(visit, 0):
        raise c.WinError(c.get_last_error())
    return windows


def absolute_point(x, y, virtual_rect):
    left, top, right, bottom = virtual_rect
    if right - left < 2 or bottom - top < 2 or not (left <= x < right and top <= y < bottom):
        raise ValueError('输入点超出多屏桌面范围')
    return [int((x - left) * 65535 / (right - left - 1) + .5),
            int((y - top) * 65535 / (bottom - top - 1) + .5)]


def geometry_matches(frame, info):
    return (frame['window'] == info['window'] and frame['capture_rect'] == info['rect']
            and frame['dpi'] == info['dpi'] and frame['maximized'] == info['maximized']
            and not info['minimized'])


class DesktopControl:
    """停止和暂停独立于网络请求；epoch 阻止暂停前的迟到动作。"""
    def __init__(self, notify=None):
        self.stop_event = threading.Event()
        self.resume_event = threading.Event()
        self.resume_event.set()
        self.lock = threading.Lock()
        self.epoch = 0
        self.reason = ''
        self.notify = notify or (lambda _: None)

    def stop(self, reason='用户停止'):
        with self.lock:
            self.epoch += 1
            self.reason = reason
            self.stop_event.set()
            self.resume_event.set()
        self.notify({'state': 'stopping', 'message': reason, 'occurred_at': time.time()})

    def pause(self, reason='用户暂停'):
        with self.lock:
            if self.stop_event.is_set() or not self.resume_event.is_set():
                return
            self.epoch += 1
            self.reason = reason
            self.resume_event.clear()
        self.notify({'state': 'paused', 'message': reason, 'occurred_at': time.time()})

    def resume(self):
        if not self.stop_event.is_set():
            self.resume_event.set()
            self.notify({'state': 'resuming', 'message': '继续前重新观察', 'occurred_at': time.time()})

    def checkpoint(self, epoch=None):
        if self.stop_event.is_set():
            raise DesktopStopped(self.reason)
        if not self.resume_event.is_set() or (epoch is not None and epoch != self.epoch):
            raise DesktopPaused(self.reason or '观察已过期，需要重新截图')

    def wait(self, seconds, epoch=None):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.checkpoint(epoch)
            self.stop_event.wait(min(.05, max(0, end - time.monotonic())))

    def wait_until_resumed(self, deadline):
        while not self.resume_event.wait(.05):
            if self.stop_event.is_set():
                raise DesktopStopped(self.reason)
            if time.monotonic() >= deadline:
                raise DesktopError('暂停等待超过任务总时间上限')
        self.checkpoint()


class DesktopMonitor:
    """共享桌面检测人工输入；专用客体通过 input_gate 控制输入权属。"""
    def __init__(self, backend, control, *, input_gate=None):
        self.backend, self.control = backend, control
        self.input_gate=input_gate
        self.done = threading.Event()
        self.ready = threading.Event()
        self.error = None
        self.armed = False
        self.focus_guard = True
        self.last_mouse_point = None
        self.last_external_input = None

    def arm(self, *, check_focus=True):
        point = w.POINT()
        if apis()[0].GetCursorPos(c.byref(point)):
            self.last_mouse_point = (point.x, point.y)
        self.focus_guard = check_focus
        self.armed = True

    def __enter__(self):
        self.thread = threading.Thread(target=self._run, name='desktop-input-monitor', daemon=True)
        self.thread.start()
        if not self.ready.wait(5) or self.error:
            self.done.set()
            raise DesktopError(self.error or '输入监控初始化超时')
        return self

    def __exit__(self, *_):
        self.done.set()
        self.thread.join(2)

    def _run(self):
        u, k, _ = apis()
        callback_type = c.WINFUNCTYPE(LRESULT, c.c_int, w.WPARAM, w.LPARAM)

        @callback_type
        def keyboard(code, message, data):
            if code>=0 and self.input_gate is not None:
                item=c.cast(data,c.POINTER(KBDLLHOOKSTRUCT)).contents
                if self.input_gate.keyboard(int(message),int(item.vkCode),int(item.flags),int(item.dwExtraInfo)):
                    return 1
                return u.CallNextHookEx(None,code,message,data)
            if code >= 0 and self.armed:
                item = c.cast(data, c.POINTER(KBDLLHOOKSTRUCT)).contents
                if item.dwExtraInfo != INPUT_TAG:
                    if item.vkCode == 0x1B:
                        self.control.stop('人工按下 Esc')
                    else:
                        self.control.pause('检测到人工键盘输入')
            return u.CallNextHookEx(None, code, message, data)

        @callback_type
        def mouse(code, message, data):
            if code >= 0:
                item = c.cast(data, c.POINTER(MSLLHOOKSTRUCT)).contents
                point = (item.pt.x, item.pt.y)
                if self.input_gate is not None:
                    if self.input_gate.mouse(int(message),point,int(item.flags),int(item.dwExtraInfo)):
                        return 1
                    return u.CallNextHookEx(None,code,message,data)
                moved = point != self.last_mouse_point
                self.last_mouse_point = point
                if self.armed and item.dwExtraInfo != INPUT_TAG and (message != 0x200 or moved):
                    self.last_external_input = {'message': int(message), 'point': list(point), 'flags': int(item.flags)}
                    self.control.pause('检测到人工鼠标输入')
            return u.CallNextHookEx(None, code, message, data)

        hooks = []
        registered = False
        try:
            if self.input_gate is None:
                if not u.RegisterHotKey(None, 0x4741, 0x4003, 0x13):
                    raise DesktopError('Ctrl+Alt+Pause 热键注册失败，无法开始桌面输入')
                registered = True
            for kind, callback in ((13, keyboard), (14, mouse)):
                handle = u.SetWindowsHookExW(kind, callback, k.GetModuleHandleW(None), 0)
                if not handle:
                    raise c.WinError(c.get_last_error())
                hooks.append(handle)
            self.ready.set()
            message = w.MSG()
            while not self.done.is_set():
                while u.PeekMessageW(c.byref(message), None, 0, 0, 1):
                    if message.message == 0x0312:
                        self.control.stop('人工按下 Ctrl+Alt+Pause')
                    u.TranslateMessage(c.byref(message))
                    u.DispatchMessageW(c.byref(message))
                if self.armed and self.focus_guard and self.control.resume_event.is_set() and not self.backend.is_foreground():
                    self.control.pause('Insight 已失去前台，等待人工继续')
                # 低级钩子通过线程消息交付。固定 sleep 会让 SendInput 的每个
                # 事件额外等待一轮；消息到达即唤醒，同时保持停止检查最多 30ms。
                u.MsgWaitForMultipleObjectsEx(0, None, 30, 0x04FF, 0x0004)
        except Exception as error:
            self.error = str(error)
            self.ready.set()
            self.control.stop('输入监控错误：' + str(error))
        finally:
            for handle in hooks:
                u.UnhookWindowsHookEx(handle)
            if registered:
                u.UnregisterHotKey(None, 0x4741)


class DesktopBackend:
    def __init__(self, window=None, control=None, frame_root=None, *, expected_executable='mindstudio-insight.exe'):
        initialize_dpi()
        self.u, self.k, self.d = apis()
        if window is None:
            candidates = list_windows()
            if len(candidates) != 1:
                raise DesktopError(f'需要唯一 Insight 窗口，当前发现 {len(candidates)} 个')
            window = candidates[0]
        current = window_identity(window['id'])
        if current != window or Path(current['app']).name.lower() != expected_executable.lower():
            raise DesktopError('窗口身份不匹配，请重新选择')
        self.window = current
        self.hwnd = current['id']
        self.control = control or DesktopControl()
        self.frame_root = Path(frame_root or DATA / 'action_frames')
        self.consumed = set()
        self.pressed_keys = set()
        self.pressed_buttons = set()
        self.input_events = 0
        self.last_activation = None

    def _identity(self):
        now = window_identity(self.hwnd)
        if any(now[k] != self.window[k] for k in ('id', 'pid', 'app', 'process_created')):
            raise DesktopError('原窗口已关闭或 HWND 已被复用')
        return now

    def is_foreground(self):
        foreground = self.u.GetForegroundWindow()
        return bool(foreground and self.u.GetAncestor(foreground, 3) == self.hwnd)

    def get_window_info(self):
        self._identity()
        rect = w.RECT()
        if self.d.DwmGetWindowAttribute(self.hwnd, 9, c.byref(rect), c.sizeof(rect)) != 0:
            raise DesktopError('无法取得窗口可见物理边界')
        client = w.RECT()
        origin = w.POINT(0, 0)
        if not self.u.GetClientRect(self.hwnd, c.byref(client)) or not self.u.ClientToScreen(self.hwnd, c.byref(origin)):
            raise c.WinError(c.get_last_error())
        left, top = self.u.GetSystemMetrics(76), self.u.GetSystemMetrics(77)
        return {'window': self.window, 'rect': [rect.left, rect.top, rect.right, rect.bottom],
                'client_rect': [origin.x, origin.y, origin.x + client.right, origin.y + client.bottom],
                'virtual_rect': [left, top, left + self.u.GetSystemMetrics(78), top + self.u.GetSystemMetrics(79)],
                'dpi': self.u.GetDpiForWindow(self.hwnd), 'minimized': bool(self.u.IsIconic(self.hwnd)),
                'maximized': bool(self.u.IsZoomed(self.hwnd)), 'foreground': self.is_foreground()}

    def _released_inputs(self):
        if any(self.u.GetAsyncKeyState(key) & 0x8000 for key in (0x10, 0x11, 0x12, 0x5B, 0x5C, 1, 2, 4)):
            raise DesktopPaused('检测到仍按住的修饰键或鼠标按钮，请松开后继续')

    def _activation_helper(self, receipt, epoch):
        """点击自有临时窗口取得本进程的前台资格，不点击 Insight 或遮挡它的应用。"""
        monitor = MONITORINFO(cbSize=c.sizeof(MONITORINFO))
        if not self.u.GetMonitorInfoW(self.u.MonitorFromWindow(self.hwnd, 2), c.byref(monitor)):
            raise c.WinError(c.get_last_error())
        area = monitor.rcWork
        scale = max(1, self.u.GetDpiForWindow(self.hwnd) / 96)
        width, height = min(round(320 * scale), area.right - area.left), min(round(64 * scale), area.bottom - area.top)
        if width < 80 or height < 30:
            raise DesktopPaused('目标显示器没有足够的可见空间用于激活窗口')
        left, top = area.left + (area.right - area.left - width) // 2, area.top
        helper = self.u.CreateWindowExW(0x88, activation_window_class(), 'GUI Agent：正在切换到 Insight',
                                       0x80C00000, left, top, width, height, None, None,
                                       self.k.GetModuleHandleW(None), None)
        if not helper:
            raise c.WinError(c.get_last_error())
        receipt['helper'] = {'id': int(helper), 'rect': [left, top, left + width, top + height],
                             'destroyed': False}
        try:
            # SWP_NOACTIVATE：显示本身不视为已经得到前台，必须验证真实点击后的窗口。
            if not self.u.SetWindowPos(helper, w.HWND(-1), left, top, width, height, 0x50):
                raise c.WinError(c.get_last_error())
            self._identity()
            self.control.checkpoint(epoch)
            self._released_inputs()
            x, y = left + width // 2, top + height // 2
            pid = w.DWORD()
            self.u.GetWindowThreadProcessId(helper, c.byref(pid))
            actual = self.u.WindowFromPoint(w.POINT(x, y))
            if pid.value != os.getpid() or not actual or self.u.GetAncestor(actual, 2) != helper:
                raise DesktopPaused('自有激活窗口被遮挡，未发送点击')
            vl, vt = self.u.GetSystemMetrics(76), self.u.GetSystemMetrics(77)
            virtual = [vl, vt, vl + self.u.GetSystemMetrics(78), vt + self.u.GetSystemMetrics(79)]
            ax, ay = absolute_point(x, y, virtual)
            events = [self._mouse(0xC001, ax, ay), self._mouse(2), self._mouse(4)]
            component = {'action': 'activate_executor', 'source': 'program_rule', 'point': [x, y],
                         'target_hwnd': int(helper), 'requested_events': len(events), 'submitted_events': 0}
            receipt['components'].append(component)
            self.pressed_buttons.add('left')
            try:
                count = self.u.SendInput(len(events), (INPUT * len(events))(*events), c.sizeof(INPUT))
                self.input_events += count
                component['submitted_events'] = count
                if count != len(events):
                    raise DesktopPaused(f'激活点击仅提交 {count}/{len(events)} 个事件；未执行任务动作')
                self.pressed_buttons.clear()
                deadline = time.monotonic() + 1
                message = w.MSG()
                while time.monotonic() < deadline:
                    self.control.checkpoint(epoch)
                    while self.u.PeekMessageW(c.byref(message), helper, 0, 0, 1):
                        self.u.TranslateMessage(c.byref(message))
                        self.u.DispatchMessageW(c.byref(message))
                    if self.u.GetForegroundWindow() == helper:
                        component['foreground_confirmed'] = True
                        self._identity()
                        self.control.checkpoint(epoch)
                        accepted = bool(self.u.SetForegroundWindow(self.hwnd))
                        receipt['components'].append({'action': 'set_foreground', 'source': 'program_rule',
                                                       'accepted': accepted})
                        return
                    self.control.wait(.02, epoch)
                raise DesktopPaused('点击自有激活窗口后未取得前台，未执行任务动作')
            finally:
                self.release_owned_inputs()
        finally:
            receipt['helper']['destroyed'] = bool(self.u.DestroyWindow(helper))
            if not receipt['helper']['destroyed']:
                raise DesktopError('临时激活窗口销毁失败；已停止任务输入')

    def activate_window(self):
        receipt = {'schema_version': 1, 'id': uuid.uuid4().hex, 'action': 'activate_window',
                   'source': 'program_rule', 'window': self.window, 'started_unix': time.time(),
                   'foreground_before': int(self.u.GetForegroundWindow() or 0), 'components': [], 'status': 'running'}
        self.last_activation = receipt
        start_events, epoch = self.input_events, self.control.epoch
        observation.emit('window.activation_started', activation_id=receipt['id'], window=self.window)
        try:
            self.control.checkpoint(epoch)
            self._identity()
            self._released_inputs()
            receipt['was_minimized'] = bool(self.u.IsIconic(self.hwnd))
            if receipt['was_minimized']:
                restored = bool(self.u.ShowWindowAsync(self.hwnd, 9))
                receipt['components'].append({'action': 'restore_window', 'source': 'program_rule', 'accepted': restored})
                deadline = time.monotonic() + 1.5
                while self.u.IsIconic(self.hwnd) and time.monotonic() < deadline:
                    self.control.wait(.03, epoch)
                if self.u.IsIconic(self.hwnd):
                    raise DesktopPaused('Insight 仍处于最小化状态，未执行任务动作')
            if not self.is_foreground():
                self._activation_helper(receipt, epoch)
            deadline = time.monotonic() + 1
            while not self.is_foreground() and time.monotonic() < deadline:
                self.control.wait(.03, epoch)
            self.control.checkpoint(epoch)
            if not self.is_foreground():
                raise DesktopPaused('自动激活未确认 Insight 前台状态；任务已暂停，详情见激活记录')
            self._identity()
            info = self.get_window_info()
            if not info['foreground'] or info.get('minimized'):
                raise DesktopPaused('激活检查期间 Insight 状态变化，未执行任务动作')
            receipt.update(status='succeeded', confirmed_window=info)
            return info
        except Exception as error:
            receipt.update(status='stopped' if isinstance(error, DesktopStopped) else 'paused' if isinstance(error, DesktopPaused) else 'error',
                           error=str(error), error_type=type(error).__name__)
            raise
        finally:
            receipt.update(finished_unix=time.time(), foreground_after=int(self.u.GetForegroundWindow() or 0),
                           submitted_events=self.input_events - start_events)
            observation.emit('window.activation_finished', receipt=receipt)

    def set_window_state(self, state):
        self.control.checkpoint()
        values = {'maximize': 3, 'minimize': 6, 'restore': 9}
        if state not in values:
            raise ValueError('窗口状态应为 maximize、minimize 或 restore')
        self._identity()
        self.u.ShowWindow(self.hwnd, values[state])
        self.control.wait(.35)
        info = self.get_window_info()
        if state == 'maximize' and not info['maximized'] or state == 'minimize' and not info['minimized']:
            raise DesktopError('窗口显示状态未按预期改变')
        return info

    def move_resize(self, left, top, width, height):
        self.control.checkpoint()
        self._identity()
        if width < 200 or height < 150:
            raise ValueError('窗口尺寸过小')
        if not self.u.SetWindowPos(self.hwnd, None, left, top, width, height, 0x14):
            raise c.WinError(c.get_last_error())
        self.control.wait(.3)
        return self.get_window_info()

    def observe(self, require_foreground=True):
        with observation.span('截图与编码','capture'):
            return self._observe_impl(require_foreground)

    def _observe_impl(self, require_foreground=True):
        import mss
        from PIL import Image
        self.control.checkpoint()
        before = self.get_window_info()
        if before['minimized'] or require_foreground and not before['foreground']:
            raise DesktopPaused('Insight 不在可执行的前台状态')
        left, top, right, bottom = before['rect']
        vl, vt, vr, vb = before['virtual_rect']
        if not (vl <= left < right <= vr and vt <= top < bottom <= vb):
            raise DesktopError('窗口未完整处于可见多屏范围')
        captured = time.time()
        overlay=getattr(self,'action_overlay',None)
        with (overlay.capture() if overlay else nullcontext()), mss.MSS() as camera:
            shot = camera.grab({'left': left, 'top': top, 'width': right - left, 'height': bottom - top})
            picture = Image.frombytes('RGB', shot.size, shot.rgb)
        after = self.get_window_info()
        if any(before[key] != after[key] for key in ('rect', 'dpi', 'maximized')):
            raise DesktopPaused('截图期间窗口位置或显示状态变化')
        frame_id = uuid.uuid4().hex
        directory = self.frame_root / (datetime.now().strftime('%Y%m%d_%H%M%S_%f') + '_' + frame_id[:8])
        directory.mkdir(parents=True)
        image_path = directory / 'screenshot.png'
        temporary=image_path.with_name(image_path.name+'.writing')
        picture.save(temporary,format='PNG')
        temporary.replace(image_path)
        frame = {'backend': 'win32_mss', 'frame_id': frame_id, 'screenshot_id': frame_id,
                 'window': self.window, 'image': str(image_path.resolve()), 'size': list(picture.size),
                 'sha256': hashlib.sha256(image_path.read_bytes()).hexdigest(), 'captured_unix': captured,
                 'capture_origin': [left, top], 'capture_rect': before['rect'], 'client_rect': before['client_rect'],
                 'virtual_rect': before['virtual_rect'], 'dpi': before['dpi'], 'maximized': before['maximized']}
        if overlay:frame['operation_display']=overlay.snapshot()
        frame['observation_epoch'] = self.control.epoch
        path = directory / 'frame.json'
        path.write_text(json.dumps(frame, ensure_ascii=False, indent=2), encoding='utf-8')
        return path, frame

    def validate_frame(self, frame):
        self.control.checkpoint()
        if frame['frame_id'] in self.consumed:
            raise DesktopError('这张截图对应的动作已经执行，必须重新观察')
        if frame.get('backend') != 'win32_mss' or not geometry_matches(frame, self.get_window_info()):
            raise DesktopPaused('窗口或截图坐标状态变化，旧动作已废弃')
        if not self.is_foreground():
            raise DesktopPaused('Insight 失去前台')
        if time.time() - frame['captured_unix'] > 300:
            raise DesktopPaused('截图已过期')
        if hashlib.sha256(Path(frame['image']).read_bytes()).hexdigest() != frame['sha256']:
            raise DesktopError('截图文件已被修改')

    def _screen_point(self, point, frame):
        x, y = point_on_source(point, frame['size'], frame['size'])
        x, y = x + frame['capture_origin'][0], y + frame['capture_origin'][1]
        left, top, right, bottom = frame['client_rect']
        if not left <= x < right or not top <= y < bottom:
            raise ActionRejected('鼠标点在应用内容区外；没有发出输入，请在新截图上重新定位控件')
        actual = self.u.WindowFromPoint(w.POINT(x, y))
        if not actual or self.u.GetAncestor(actual, 3) != self.hwnd:
            raise DesktopPaused('输入点被其他窗口遮挡，已暂停')
        return x, y

    def _mouse(self, flags, x=0, y=0, data=0):
        return INPUT(type=0, mi=MOUSEINPUT(x, y, data & 0xFFFFFFFF, flags, 0, INPUT_TAG))

    def _key(self, vk=0, scan=0, flags=0):
        # 独立导航键的 E0 前缀用于区分数字小键盘；按下和释放必须标识同一实体键。
        navigation = {0x21:0x49, 0x22:0x51, 0x23:0x4F, 0x24:0x47,
                      0x25:0x4B, 0x26:0x48, 0x27:0x4D, 0x28:0x50,
                      0x2D:0x52, 0x2E:0x53, 0x5B:0x5B, 0x5C:0x5C}
        if vk in navigation:
            scan = navigation[vk]
            flags |= 0x0001  # KEYEVENTF_EXTENDEDKEY
        elif vk and not scan:
            scan = {0x11:0x1D, 0x10:0x2A, 0x12:0x38}.get(vk,0)
        return INPUT(type=1, ki=KEYBDINPUT(vk, scan, flags, 0, INPUT_TAG))

    def _send(self, events, epoch):
        self.control.checkpoint(epoch)
        if not self.is_foreground():
            raise DesktopPaused('输入前 Insight 失去前台')
        count = self.u.SendInput(len(events), (INPUT * len(events))(*events), c.sizeof(INPUT))
        self.input_events += count
        if count != len(events):
            raise DesktopError(f'SendInput 仅提交 {count}/{len(events)} 个事件，结果需重新观察')

    def release_owned_inputs(self):
        events = [self._key(vk=key, flags=2) for key in self.pressed_keys]
        release = {'left': 4, 'right': 16, 'middle': 64}
        events += [self._mouse(release[key]) for key in self.pressed_buttons]
        if events:
            count = self.u.SendInput(len(events), (INPUT * len(events))(*events), c.sizeof(INPUT))
            self.input_events += count
            if count != len(events):
                raise DesktopError(f'释放输入仅提交 {count}/{len(events)}，保留占用，等待清理确认')
        self.pressed_keys.clear()
        self.pressed_buttons.clear()

    def _chord(self, chord, epoch):
        keys = {'Ctrl': 0x11, 'Shift': 0x10, 'Alt': 0x12, 'Enter': 0x0D, 'Tab': 9,
                'Escape': 0x1B, 'Backspace': 8, 'Delete': 0x2E, 'Home': 0x24, 'End': 0x23,
                'Left': 0x25, 'Up': 0x26, 'Right': 0x27, 'Down': 0x28}
        parts = chord.split('+')
        codes = [keys[p] if p in keys else ord(p.upper()) if len(p) == 1 and p.isascii() and p.isalnum() else None for p in parts]
        if None in codes or len(codes) > 3 or any(p in ('Alt',) for p in parts):
            raise ValueError('快捷键不在首版允许范围')
        self.pressed_keys.update(codes)
        try:
            self._send([self._key(vk=key) for key in codes] + [self._key(vk=key, flags=2) for key in reversed(codes)], epoch)
            self.pressed_keys.clear()
        finally:
            self.release_owned_inputs()

    def execute(self, plan, frame, epoch=None):
        with observation.span('桌面输入 · '+plan['action'],'desktop',action=plan['action']):
            return self._execute_impl(plan,frame,epoch)

    def _execute_impl(self, plan, frame, epoch=None):
        epoch = self.control.epoch if epoch is None else epoch
        self.control.checkpoint(epoch)
        self.validate_frame(frame)
        self._released_inputs()
        self.consumed.add(frame['frame_id'])
        start_events = self.input_events
        started = time.time()
        action = plan['action']
        components = []
        try:
            modifier = plan.get('scroll_modifier', '')
            if modifier not in ('', 'Ctrl') or modifier and (action != 'scroll' or plan.get('direction') not in ('up','down')):
                raise ValueError('滚轮修饰键无效')
            overlay = getattr(self, 'action_overlay', None)
            if overlay and action != 'wait':
                preview = {'target':plan.get('target',''), 'goal':plan.get('expected_change',''), 'action':action}
                if plan.get('point') is not None: preview['screen_point']=list(self._screen_point(plan['point'], frame))
                overlay.event('preview', preview, 'started')
                if overlay.enabled: self.control.wait(.25, epoch)
            if action == 'click':
                x, y = self._screen_point(plan['point'], frame)
                ax, ay = absolute_point(x, y, frame['virtual_rect'])
                button = plan.get('button') or 'left'
                down, up = {'left': (2, 4), 'right': (8, 16), 'middle': (32, 64)}[button]
                with observation.component('click', self, components, point=plan['point'], button=button,
                                           click_count=plan.get('click_count') or 1):
                    self.pressed_buttons.add(button)
                    self._send([self._mouse(0xC001, ax, ay), self._mouse(down), self._mouse(up)], epoch)
                    self.pressed_buttons.clear()
                    if plan.get('click_count') == 2:
                        self.control.wait(min(.08, self.u.GetDoubleClickTime() / 2000), epoch)
                        self.pressed_buttons.add(button)
                        self._send([self._mouse(down), self._mouse(up)], epoch)
                        self.pressed_buttons.clear()
            elif action in ('type_text', 'fill_text'):
                if action == 'fill_text':
                    x, y = self._screen_point(plan['point'], frame)
                    ax, ay = absolute_point(x, y, frame['virtual_rect'])
                    self.pressed_buttons.add('left')
                    with observation.component('click', self, components, point=plan['point'], button='left'):
                        self._send([self._mouse(0xC001, ax, ay), self._mouse(2), self._mouse(4)], epoch)
                    self.pressed_buttons.clear()
                    self.control.wait(.15, epoch)
                if plan.get('replace'):
                    with observation.component('replace_selection', self, components, key='Ctrl+A'):
                        self._chord('Ctrl+A', epoch)
                data = plan['text'].encode('utf-16-le')
                events = []
                for offset in range(0, len(data), 2):
                    unit = int.from_bytes(data[offset:offset + 2], 'little')
                    events.extend([self._key(scan=unit, flags=4), self._key(scan=unit, flags=6)])
                with observation.component('type_text', self, components, text=plan['text']):
                    self._send(events, epoch)
            elif action == 'press_key':
                with observation.component('press_key', self, components, key=plan['key']):
                    self._chord(plan['key'], epoch)
            elif action == 'scroll':
                x, y = self._screen_point(plan['point'], frame)
                ax, ay = absolute_point(x, y, frame['virtual_rect'])
                direction = plan['direction']
                delta = 120 * (1 if direction in ('up', 'right') else -1)
                with (overlay.input_pass_through() if overlay else nullcontext()), observation.component('scroll', self, components, point=plan['point'], direction=direction, steps=plan['steps'], scroll_modifier=modifier):
                    self._send([self._mouse(0xC001, ax, ay)], epoch)
                    if modifier:
                        self.pressed_keys.add(0x11)
                        self._send([self._key(vk=0x11)], epoch)
                    try:
                        if modifier: self.control.wait(.08, epoch)
                        for tick in range(plan['steps']):
                            self._send([self._mouse(0x800 if direction in ('up', 'down') else 0x1000, data=delta)], epoch)
                            if tick + 1 < plan['steps']: self.control.wait(.15, epoch)
                        if modifier: self.control.wait(.3, epoch)
                    finally:
                        self.release_owned_inputs()
            elif action == 'drag':
                x, y = self._screen_point(plan['point'], frame)
                tx, ty = self._screen_point(plan['end_point'], frame)
                ax, ay = absolute_point(x, y, frame['virtual_rect'])
                with observation.component('drag', self, components, point=plan['point'], end_point=plan['end_point']):
                    if getattr(self,'action_overlay',None):self.action_overlay.event('drag',{'screen_point':[x,y],'screen_end_point':[tx,ty]},'started')
                    self.pressed_buttons.add('left')
                    self._send([self._mouse(0xC001, ax, ay), self._mouse(2)], epoch)
                    for step in range(1, 21):
                        ax, ay = absolute_point(round(x + (tx - x) * step / 20), round(y + (ty - y) * step / 20), frame['virtual_rect'])
                        self._send([self._mouse(0xC001, ax, ay)], epoch)
                        self.control.wait(.015, epoch)
                    self._send([self._mouse(4)], epoch)
                    self.pressed_buttons.clear()
            elif action == 'hover':
                x,y=self._screen_point(plan['point'],frame);ax,ay=absolute_point(x,y,frame['virtual_rect'])
                with observation.component('hover',self,components,point=plan['point']):
                    self._send([self._mouse(0xC001,ax,ay)],epoch);self.control.wait(.8,epoch)
            elif action == 'wait':
                with observation.component('wait', self, components, seconds=.5):
                    self.control.wait(.5, epoch)
            else:
                raise ValueError('未实现的动作类型')
            return {'action': action, 'input_sent': self.input_events > start_events,
                    'submitted_events': self.input_events - start_events, 'executed_unix': started,
                    'backend': 'win32_sendinput', 'error': None, 'components': components}
        finally:
            self.release_owned_inputs()
