"""启动或复用工作台，再打开直播入口，由工作台启动并连接配置 VM。"""
import argparse
import json
from pathlib import Path
import secrets
import subprocess
import sys
import time
import uuid
import webbrowser

import psutil
import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from workbench.store import read_json, save_json

CONFIG = ROOT / 'state/workbench.json'


def configure(vm_access=False):
    value = read_json(CONFIG) if CONFIG.exists() else {
        'port': 18772, 'token': secrets.token_urlsafe(32),
        'records_root': str(ROOT / 'data/runs'), 'data_root': str(ROOT / 'data/workbench'),
        'bind': '127.0.0.1', 'allowed_clients': ['127.0.0.1', '::1'],
        'allowed_hosts': ['127.0.0.1', 'localhost']}
    if vm_access:
        connection = read_json(ROOT / 'config/connection.json')
        vm_id = connection['vm_id']
        # 只发现已配置 VM 的地址，不启动 VM、不改变网络或输入状态。
        script = ("$ErrorActionPreference='Stop';$vm=Get-VM -Id '"+vm_id+
            "';$nic=Get-VMNetworkAdapter -VM $vm;[pscustomobject]@{"
            "guest=@($nic.IPAddresses|Where-Object{$_ -match '^\\d+\\.\\d+\\.\\d+\\.\\d+$'});"
            "host=@(Get-NetIPAddress -AddressFamily IPv4|Where-Object{$_.InterfaceAlias -in @($nic.SwitchName|ForEach-Object{'vEthernet ('+$_+')'})}|Select-Object -ExpandProperty IPAddress)}|ConvertTo-Json")
        response = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script],
                                  capture_output=True, text=True, encoding='utf-8', timeout=20)
        if response.returncode:
            raise RuntimeError('无法发现测试虚拟机网络：' + response.stderr[:500])
        network = json.loads(response.stdout)
        if len(network['host']) != 1 or len(network['guest']) != 1:
            raise RuntimeError('VM 地址不唯一，未开放网络监听')
        value.update(bind='0.0.0.0', allowed_clients=['127.0.0.1', '::1', network['guest'][0]],
                     allowed_hosts=['127.0.0.1', 'localhost', network['host'][0]],
                     vm_address=network['guest'][0], host_address=network['host'][0])
    save_json(CONFIG, value)
    return value


def health(config):
    with requests.Session() as session:
        session.trust_env = False
        response = session.get(f"http://127.0.0.1:{config['port']}/api/health", timeout=(1, 2))
        response.raise_for_status()
        value = response.json()
    if value.get('kind') != 'ga-workbench' or Path(value.get('root', '')).resolve() != ROOT:
        raise RuntimeError('端口由其他程序占用')
    return value


def start(config):
    try:
        return {'reused': True, **health(config)}
    except requests.ConnectionError:
        pass
    # 同时双击入口时，只允许一个启动者；服务绑定失败不会终止已有服务。
    sys.path.insert(0, str(ROOT / 'runtime/app'))
    from vm_lease import VmLease
    lock = VmLease(ROOT / 'state/workbench_start_lock', str(uuid.uuid5(uuid.NAMESPACE_URL, str(ROOT))))
    lock.acquire('workbench-start')
    try:
        try:
            return {'reused': True, **health(config)}
        except requests.ConnectionError:
            pass
        log = ROOT / 'data/workbench/logs'
        log.mkdir(parents=True, exist_ok=True)
        with (log / 'service.log').open('ab') as output:
            child = subprocess.Popen([str(ROOT / '.venv/Scripts/pythonw.exe'), '-B', '-X', 'utf8',
                str(ROOT / 'workbench/app.py'), '--config', str(CONFIG)],
                cwd=ROOT, stdin=subprocess.DEVNULL, stdout=output, stderr=output,
                creationflags=subprocess.CREATE_NO_WINDOW)
        save_json(ROOT / 'state/workbench_process.json', {'pid': child.pid, 'started': time.time()})
        for _ in range(40):
            if child.poll() is not None:
                raise RuntimeError('工作台启动失败，请查看 data/workbench/logs/service.log')
            try:
                return {'reused': False, **health(config)}
            except requests.ConnectionError:
                time.sleep(.15)
        raise TimeoutError('工作台未就绪')
    finally:
        lock.release()


def stop(config):
    value = health(config)
    process = psutil.Process(value['pid'])
    expected = str(ROOT / 'workbench/app.py').casefold()
    if expected not in [x.casefold() for x in process.cmdline()]:
        raise RuntimeError('进程来源不符，未停止')
    process.terminate()
    process.wait(8)
    return {'stopped': True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', nargs='?', choices=['open', 'start', 'status', 'stop'], default='open')
    parser.add_argument('--vm-access', action='store_true', help='仅允许配置的 VM 访问；地址变更后需重启此工作台服务')
    parser.add_argument('--selfhosted', action='store_true', help='打开自部署推理分析')
    args = parser.parse_args()
    config = configure(args.vm_access)
    if args.action in ('open', 'start'):
        value = start(config)
        if args.action == 'open':
            page = '/?tab=infra' if args.selfhosted else '/?live=1'
            webbrowser.open(f"http://127.0.0.1:{config['port']}{page}#token={config['token']}")
        print('GA 工作台已就绪：http://127.0.0.1:'+str(config['port']))
        print('关闭入口窗口后，后台服务继续运行。')
    elif args.action == 'status':
        value = health(config)
        print(json.dumps(value, ensure_ascii=False))
    else:
        print(json.dumps(stop(config), ensure_ascii=False))


if __name__ == '__main__':
    main()
