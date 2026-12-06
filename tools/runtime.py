"""独立控制器的配置、通道注册与后台启动。"""
import argparse
import ctypes
from datetime import datetime
import json
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time
from urllib.parse import urlsplit
import winreg

import requests
import psutil

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'runtime/app'))
from runtime_config import RUNTIME_KIND, validate_config
from record_storage import atomic_json
from vm_lease import VmLease

REGISTRY = r'SOFTWARE\Microsoft\Windows NT\CurrentVersion\Virtualization\GuestCommunicationServices'


def configuration():
    path = ROOT/'config/connection.json'
    config = json.loads(path.read_text(encoding='utf-8'))
    config.setdefault('records_root', str(ROOT/'data/runs'))
    config.setdefault('session_timeout_s', 12)
    config.setdefault('controller_token', secrets.token_hex(32))
    config = validate_config(config)
    atomic_json(path, config)
    config['maintenance_source'] = str(ROOT)
    atomic_json(ROOT/'state/runtime.json', config)
    return config


def registration(config, apply=False):
    label = 'GA Windows MCP ' + config['service_id']
    path = REGISTRY + '\\' + config['service_id']
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
            if winreg.QueryValueEx(key, 'ElementName')[0] != label:
                raise RuntimeError('Hyper-V 通道已被其他服务注册')
        return {'registered': True, 'service_id': config['service_id']}
    except FileNotFoundError:
        if not apply:
            raise PermissionError('独立通道尚未注册；请双击“注册GA通道.cmd”完成一次管理员注册')
    with winreg.CreateKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
        winreg.SetValueEx(key, 'ElementName', 0, winreg.REG_SZ, label)
    return {'registered': True, 'service_id': config['service_id']}


def session(config):
    http = requests.Session()
    http.trust_env = False
    http.headers['Authorization'] = 'Bearer ' + config['controller_token']
    return http


def status(config):
    with session(config) as http:
        response = http.get(config['controller_url']+'/api/status', timeout=(2,6))
        response.raise_for_status()
        value = response.json()
    if (value.get('runtime_kind') != RUNTIME_KIND or value.get('vm_id') != config['vm_id']
            or value.get('service_id') != config['service_id']):
        raise RuntimeError('端口上的服务身份不符；未停止任何服务')
    return value


def launch_background(command, directory):
    """由本机 WMI 创建独立进程，避免 MCP 退出时的进程树清理带走控制器。"""
    import pythoncom
    import win32com.client
    pythoncom.CoInitialize()
    service=startup=parameters=result=None
    try:
        service=win32com.client.Dispatch('WbemScripting.SWbemLocator').ConnectServer('.', 'root\\cimv2')
        startup=service.Get('Win32_ProcessStartup').SpawnInstance_()
        startup.ShowWindow=0
        parameters=service.Get('Win32_Process').Methods_('Create').InParameters.SpawnInstance_()
        parameters.CommandLine=subprocess.list2cmdline(command)
        parameters.CurrentDirectory=str(directory);parameters.ProcessStartupInformation=startup
        result=service.ExecMethod('Win32_Process','Create',parameters)
        if result.ReturnValue!=0:raise RuntimeError('创建独立 GA 后台失败：'+str(result.ReturnValue))
        return psutil.Process(result.ProcessId)
    finally:
        result=parameters=startup=service=None
        pythoncom.CoUninitialize()


def start_controller(config):
    """仅确保控制器进程存在；完整就绪由 vm_readiness 统一判断。"""
    registration(config)
    try:
        value = status(config)
        return {'reused': True, **value}
    except requests.ConnectionError:
        pass
    startup = VmLease(ROOT/'state/start_locks', config['service_id'])
    startup.acquire('controller-start')
    try:
        with socket.socket() as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            probe.bind(('127.0.0.1', urlsplit(config['controller_url']).port))
        output = ROOT/'data/controllers'/(datetime.now().strftime('%Y%m%d_%H%M%S_%f'))
        output.mkdir(parents=True)
        atomic_json(output/'runtime.json',config)
        executable = ROOT/'.venv/Scripts/pythonw.exe'
        if not executable.is_file():
            raise FileNotFoundError('请先在本仓库创建 .venv 并安装 requirements.txt')
        command = [str(executable), '-B', '-X', 'utf8', str(ROOT/'runtime/app/plugin_controller.py'),
                   '--config', str(output/'runtime.json'), '--output', str(output), '--background-logs']
        child=launch_background(command,ROOT)
        atomic_json(output/'started.json', {'pid': child.pid, 'command': command, 'time': time.time()})
        deadline = time.monotonic()+10
        while time.monotonic()<deadline:
            if not child.is_running():
                raise RuntimeError('控制器启动失败，日志：'+str(output/'stderr.log'))
            try:
                value = status(config)
                return {'reused': False, **value}
            except requests.ConnectionError:
                pass
            time.sleep(.2)
        raise TimeoutError('独立控制器未就绪，日志：'+str(output))
    finally:
        startup.release()


def start(config):
    from vm_readiness import ensure_ready
    return ensure_ready(config)


def register_elevated(config):
    if ctypes.windll.shell32.IsUserAnAdmin():
        return registration(config, apply=True)
    executable = ROOT/'.venv/Scripts/pythonw.exe'
    args = subprocess.list2cmdline(['-B', '-X', 'utf8', str(Path(__file__).resolve()), 'register', '--apply'])
    shell=ctypes.WinDLL('shell32',use_last_error=True)
    shell.ShellExecuteW.argtypes=[ctypes.c_void_p,ctypes.c_wchar_p,ctypes.c_wchar_p,ctypes.c_wchar_p,ctypes.c_wchar_p,ctypes.c_int]
    shell.ShellExecuteW.restype=ctypes.c_void_p
    result = shell.ShellExecuteW(None, 'runas', str(executable), args, str(ROOT), 0) or 0
    if result <= 32:
        raise PermissionError('管理员注册未启动：'+str(result))
    return {'administrator_registration_requested': True, 'result': str(ROOT/'state/registration.json')}


def stop(config):
    value=status(config)
    guest=value.get('guest') or {}
    if value.get('session_id') or value.get('lease',{}).get('held') or guest.get('system_session_id') or guest.get('hooks_active'):
        raise RuntimeError('独立任务或清理仍在进行，拒绝停止控制器')
    process=psutil.Process(value['process']['pid'])
    expected=str(ROOT/'runtime/app/plugin_controller.py').casefold()
    if expected not in [part.casefold() for part in process.cmdline()]:
        raise RuntimeError('控制器进程路径变化，未停止进程')
    process.terminate();process.wait(8)
    return {'stopped':True,'pid':value['process']['pid'],'old_services_modified':False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['prepare','register','start','status','stop'])
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--human', action='store_true')
    args = parser.parse_args()
    try:
        config = configuration()
        if args.action == 'prepare':
            value = {'prepared': True, 'vm_id': config['vm_id'], 'service_id': config['service_id']}
        elif args.action == 'register':
            value = registration(config, apply=True) if args.apply else register_elevated(config)
            target='registration_request.json' if value.get('administrator_registration_requested') else 'registration.json'
            atomic_json(ROOT/'state'/target, {'ok': True, **value})
        elif args.action == 'start':
            value = start(config)
        elif args.action == 'stop':
            value = stop(config)
        else:
            value = status(config)
        if args.human:
            if args.action=='start':
                print('独立 GA 执行器已启动。')
                print('虚拟机：'+('已连接。' if value.get('connected') else '等待客体登录并连接。'))
                print('关闭本窗口不会停止后台服务。')
            elif args.action=='register':
                print('请完成 Windows 管理员确认。' if value.get('administrator_registration_requested') else '独立通道已注册。')
            else:print(json.dumps(value,ensure_ascii=False))
        else:print(json.dumps(value, ensure_ascii=False))
    except Exception as error:
        if args.action == 'register':
            atomic_json(ROOT/'state/registration.json', {'ok': False, 'error': str(error)})
        raise


if __name__ == '__main__':
    main()
