"""构建 GA 工作台程序并在桌面 hw 目录创建快捷方式。"""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from workbench_desktop import APP_ID, DESKTOP_STATE, ICON, ROOT, TITLE


def create_icon():
    from PIL import Image, ImageDraw

    image = Image.new('RGBA', (256, 256))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((0, 0, 255, 255), radius=56, fill='#27221e')
    draw.line([(64, 192), (192, 64)], fill='#e3a571', width=24)
    draw.line([(96, 64), (192, 64), (192, 160)], fill='#e3a571', width=24)
    image.save(ICON, sizes=[(size, size) for size in (16, 24, 32, 48, 64, 128, 256)])


def create_shortcut(executable):
    import pythoncom
    from win32com.propsys import propsys, pscon
    from win32com.shell import shell, shellcon

    desktop = Path(shell.SHGetFolderPath(0, shellcon.CSIDL_DESKTOPDIRECTORY, None, 0))
    folder = desktop / 'hw'
    folder.mkdir(exist_ok=True)
    shortcut = folder / f'{TITLE}.lnk'
    link = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER,
                                      shell.IID_IShellLink)
    link.SetPath(str(executable))
    link.SetWorkingDirectory(str(ROOT))
    link.SetDescription('GA 工作台 · 执行记录、虚拟机直播与耗时分析')
    link.SetIconLocation(str(executable), 0)
    store = link.QueryInterface(propsys.IID_IPropertyStore)
    store.SetValue(pscon.PKEY_AppUserModel_ID, propsys.PROPVARIANTType(APP_ID))
    store.Commit()
    link.QueryInterface(pythoncom.IID_IPersistFile).Save(str(shortcut), 0)
    return shortcut


def main():
    subprocess.run([sys.executable, '-m', 'pip', 'install', '-r',
                    str(ROOT / 'requirements-workbench-desktop.txt')], check=True)
    from webview.platforms import winforms

    if winforms.renderer != 'edgechromium':
        raise RuntimeError('请安装 Microsoft Edge WebView2 Runtime 后重新运行安装入口。')
    compiler = Path(os.environ['WINDIR']) / 'Microsoft.NET/Framework/v4.0.30319/csc.exe'
    DESKTOP_STATE.mkdir(parents=True, exist_ok=True)
    create_icon()
    executable = ROOT / f'{TITLE}.exe'
    with TemporaryDirectory(dir=DESKTOP_STATE) as temporary:
        compiled = Path(temporary) / executable.name
        subprocess.run([str(compiler), '/nologo', '/target:winexe', '/codepage:65001',
                        '/reference:System.Windows.Forms.dll', f'/win32icon:{ICON}',
                        f'/out:{compiled}', str(ROOT / 'tools/workbench_desktop_entry.cs')], check=True)
        compiled.replace(executable)
    print(f'已安装 {create_shortcut(executable)}')


if __name__ == '__main__':
    main()
