"""在 Windows 应用窗口中打开本机 GA 工作台。"""
from ctypes import WinDLL, WinError, windll, wintypes
from pathlib import Path
import sys
import time
from urllib.parse import urlencode


ROOT = Path(__file__).resolve().parents[1]
DESKTOP_STATE = ROOT / 'state/workbench_desktop'
ICON = DESKTOP_STATE / 'workbench.ico'
TITLE = 'GA 工作台'
APP_ID = 'GA.Windows.Workbench'
USER32 = WinDLL('user32', use_last_error=True)
USER32.GetPropW.argtypes = (wintypes.HWND, wintypes.LPCWSTR)
USER32.GetPropW.restype = wintypes.HANDLE
USER32.SetPropW.argtypes = (wintypes.HWND, wintypes.LPCWSTR, wintypes.HANDLE)
USER32.SetPropW.restype = wintypes.BOOL


def focus_existing():
    import pywintypes
    import win32con
    import win32gui

    def collect(hwnd, matches):
        if USER32.GetPropW(hwnd, APP_ID):
            matches.append(hwnd)
        return True

    for _ in range(50):
        matches = []
        win32gui.EnumWindows(collect, matches)
        if matches:
            hwnd = matches[0]
            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            try:
                win32gui.SetForegroundWindow(hwnd)
            except pywintypes.error:
                win32gui.FlashWindow(hwnd, True)
            return
        time.sleep(.1)


def show_workbench():
    import webview
    from webview.platforms import winforms

    sys.path.insert(0, str(ROOT))
    from tools.workbench import configure, start

    if winforms.renderer != 'edgechromium':
        raise RuntimeError('请安装 Microsoft Edge WebView2 Runtime 后重新打开。')

    config = configure()
    start(config)
    fragment = urlencode({'token': config['token']})
    url = f"http://127.0.0.1:{config['port']}/#{fragment}"
    webview.settings['ALLOW_DOWNLOADS'] = True
    window = webview.create_window(TITLE, url, width=1440, height=920, min_size=(760, 520),
                                   maximized=True, background_color='#f5f2ee')

    def identify_window():
        if not USER32.SetPropW(window.native.Handle.ToInt64(), APP_ID, 1):
            raise WinError()

    window.events.before_show += identify_window
    webview.start(gui='edgechromium', icon=str(ICON), private_mode=False,
                  storage_path=str(DESKTOP_STATE / 'profile'),
                  localization={'windows.fileFilter.allFiles': '所有文件'})


def main():
    import win32api
    import win32event
    import winerror

    windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    instance = win32event.CreateMutex(None, False, f'Local\\{APP_ID}')
    already_open = win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS
    try:
        if already_open:
            focus_existing()
        else:
            show_workbench()
    finally:
        instance.Close()


if __name__ == '__main__':
    try:
        main()
    except ModuleNotFoundError as error:
        windll.user32.MessageBoxW(None, f'缺少 {error.name}，请运行 安装GA工作台应用.cmd。',
                                  f'{TITLE}启动失败', 0x10)
        raise SystemExit(1)
    except Exception as error:
        windll.user32.MessageBoxW(None, str(error), f'{TITLE}启动失败', 0x10)
        raise SystemExit(1)
