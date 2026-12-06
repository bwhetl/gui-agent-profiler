"""为配置的测试 VM 放行工作台端口；首次需要管理员确认。"""
import argparse
import ctypes
import ipaddress
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from workbench.store import read_json, save_json


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    config = read_json(ROOT / 'state/workbench.json')
    guest = str(ipaddress.IPv4Address(config['vm_address']))
    host = str(ipaddress.IPv4Address(config['host_address']))
    port = int(config['port'])
    if not 1024 <= port <= 65535:
        raise ValueError('端口无效')
    if not ctypes.windll.shell32.IsUserAnAdmin():
        if args.apply:
            raise PermissionError('管理员确认尚未完成')
        shell = ctypes.WinDLL('shell32', use_last_error=True)
        shell.ShellExecuteW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p,
                                        ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_int]
        shell.ShellExecuteW.restype = ctypes.c_void_p
        result = shell.ShellExecuteW(None, 'runas', str(ROOT / '.venv/Scripts/pythonw.exe'),
            subprocess.list2cmdline(['-B', '-X', 'utf8', str(Path(__file__).resolve()), '--apply']), str(ROOT), 0) or 0
        if result <= 32:
            raise PermissionError('管理员设置未启动：' + str(result))
        print('已请求管理员确认；结果保存在 state/workbench_network.json')
        return
    rule = 'GA-Windows-MCP-Workbench-Preview'
    code = (f"$ErrorActionPreference='Stop';$rule=Get-NetFirewallRule -Name '{rule}' -ErrorAction SilentlyContinue;"
        f"if($rule){{Remove-NetFirewallRule -Name '{rule}'}};"
        f"New-NetFirewallRule -Name '{rule}' -DisplayName 'GA 工作台：测试虚拟机预览' -Direction Inbound -Action Allow "
        f"-Protocol TCP -LocalAddress '{host}' -LocalPort {port} -RemoteAddress '{guest}' -Profile Any|Out-Null")
    result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', code],
                            capture_output=True, text=True, encoding='utf-8')
    save_json(ROOT / 'state/workbench_network.json', {'ok': result.returncode == 0, 'guest': guest,
        'host': host, 'port': port, 'rule': rule, 'error': result.stderr[:2000] if result.returncode else None})


if __name__ == '__main__':
    main()
