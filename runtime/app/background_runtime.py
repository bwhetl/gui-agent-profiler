"""由后台进程自身报告解释器、控制台和可见窗口状态。"""
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import sys


def facts():
    kernel=ctypes.WinDLL('kernel32',use_last_error=True);user=ctypes.WinDLL('user32',use_last_error=True)
    kernel.GetConsoleWindow.restype=wintypes.HWND
    buffer=(wintypes.DWORD*32)();count=kernel.GetConsoleProcessList(buffer,32)
    visible=[];pid=os.getpid()
    callback=ctypes.WINFUNCTYPE(wintypes.BOOL,wintypes.HWND,wintypes.LPARAM)
    def inspect(hwnd,_):
        owner=wintypes.DWORD();user.GetWindowThreadProcessId(hwnd,ctypes.byref(owner))
        if owner.value==pid and user.IsWindowVisible(hwnd):visible.append(int(hwnd))
        return True
    user.EnumWindows(callback(inspect),0)
    return {'pid':pid,'executable':str(Path(sys.executable)),'console_window':int(kernel.GetConsoleWindow() or 0),
            'console_process_count':count,'visible_windows':visible}
