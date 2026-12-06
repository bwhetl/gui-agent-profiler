"""工作台、CLI 与 MCP 共用的虚拟机准备流程；只准备连接，不发送 GUI 输入。"""
import json
from pathlib import Path
import subprocess
import sys
import time
import uuid

import requests
from runtime_config import RUNTIME_KIND
from vm_lease import VmLease, VmBusy
from record_storage import atomic_json

ROOT = Path(__file__).resolve().parents[2]


def powershell(script, timeout=30):
    result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command',
        "$ErrorActionPreference='Stop';[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false);" + script],
        capture_output=True, encoding='utf-8', timeout=timeout, creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode: raise RuntimeError(result.stderr.strip()[:700])
    return json.loads(result.stdout)


def inspect_vm(vm_id, *, network=False):
    vm_id = str(uuid.UUID(vm_id))
    addresses = ";addresses=@(Get-VMNetworkAdapter -VM $v|ForEach-Object{$_.IPAddresses}|Where-Object{$_ -match '^\\d+\\.\\d+\\.\\d+\\.\\d+$'})" if network else ''
    return powershell("$v=Get-VM -ComputerName localhost -Id '"+vm_id+"';[pscustomobject]@{name=$v.Name;state=$v.State.ToString()"+addresses+"}|ConvertTo-Json -Compress")


def ready_status(value, config, require_desktop=True):
    if value is None: return False
    if (value.get('vm_id') != config['vm_id'] or value.get('service_id') != config['service_id']
            or value.get('runtime_kind') != RUNTIME_KIND):
        raise ValueError('控制器身份与配置不一致')
    if not value.get('hvsock_listening') or not value.get('connected'): return False
    guest = value.get('guest') or {}
    if not guest: return False
    if (guest.get('vm_id') != config['vm_id'] or guest.get('service_id') != config['service_id']
            or guest.get('runtime_kind') != RUNTIME_KIND or guest.get('model') != 'Virtual Machine'):
        raise ValueError('虚拟机执行器身份与配置不一致')
    if value.get('guest_error') or guest.get('stopped'): return False
    return not require_desktop or (guest.get('desktop') and 'desktop_error' in guest and guest['desktop_error'] is None)


class Backend:
    def status(self, config):
        with requests.Session() as http:
            http.trust_env=False
            try:
                response=http.get(config['controller_url']+'/api/status',headers={'Authorization':'Bearer '+config['controller_token']},timeout=(2,6))
            except (requests.ConnectionError,requests.Timeout): return None
        response.raise_for_status()
        return response.json()

    def inspect(self, config): return inspect_vm(config['vm_id'])

    def start_vm(self, config):
        # 启动前再核对一次状态；超时后由上层查询结果，不重复发送启动。
        return powershell("$v=Get-VM -ComputerName localhost -Id '"+str(uuid.UUID(config['vm_id']))+"';"
            "if($v.State -in @('Off','Saved')){Start-VM -VM $v};@{requested=$true}|ConvertTo-Json -Compress",timeout=45)

    def start_controller(self, config):
        if str(ROOT) not in sys.path: sys.path.insert(0,str(ROOT))
        from tools.runtime import start_controller
        return start_controller(config)


def ensure_ready(config, *, require_desktop=True, notify=None, timeout=180, backend=None, root=ROOT):
    """同一 VM 跨进程合并准备；超时保留现场、任务占用与人工暂停。"""
    backend=backend or Backend();deadline=time.monotonic()+timeout
    path=Path(root)/'state/readiness'/(uuid.UUID(config['vm_id']).hex+'.json')
    def report(phase,message,**extra):
        state={'phase':phase,'message':message,'ready':phase=='ready','vm_id':config['vm_id'],
               'service_id':config['service_id'],'updated_at':time.time(),**extra}
        atomic_json(path,state)
        if notify:notify(**state)
    def current():
        value=backend.status(config)
        return value, bool(ready_status(value,config,require_desktop))
    value,ready=current()
    if ready:
        if notify:notify(phase='ready',message='GA 执行器已就绪',ready=True)
        return value
    preparation=VmLease(Path(root).resolve()/'state/prepare_locks',config['vm_id'])
    while True:
        try:preparation.acquire('ga-prepare');break
        except VmBusy:
            if notify:notify(phase='waiting_preparation',message='等待同一虚拟机的准备任务',ready=False)
            if time.monotonic()>=deadline:raise TimeoutError('等待虚拟机准备超时')
            time.sleep(.25)
    try:
        value,ready=current()
        if ready:report('ready','GA 执行器已就绪');return value
        report('checking_vm','正在核实虚拟机状态')
        requested=False
        # 上一请求启动结果未知时，后续入口继续查询，避免叠加启动操作。
        pending=path.with_suffix('.start.json')
        if pending.exists():requested=True
        while time.monotonic()<deadline:
            try:info=backend.inspect(config)
            except subprocess.TimeoutExpired:
                report('checking_vm','Hyper-V 查询较慢，正在确认实际状态');time.sleep(1);continue
            state=info['state']
            if state=='Running':pending.unlink(missing_ok=True);break
            if state=='Paused':raise RuntimeError('虚拟机处于人工暂停状态，请先恢复虚拟机')
            if state in ('Off','Saved') and not requested:
                lease=VmLease(config['lease_root'],config['vm_id']);lease.acquire('ga-prepare-start')
                try:
                    report('starting_vm','正在启动或恢复 '+info['name'],vm_state=state)
                    requested=True;atomic_json(pending,{'requested_at':time.time(),'vm_id':config['vm_id']})
                    try:backend.start_vm(config)
                    except subprocess.TimeoutExpired:report('confirming_start','启动请求超时，正在查询实际结果')
                    except Exception:pending.unlink(missing_ok=True);raise
                finally:lease.release()
            elif state not in ('Off','Saved','Starting','Resuming','Saving','Stopping'):
                raise RuntimeError('虚拟机状态需要人工处理：'+state)
            time.sleep(.5)
        else:raise TimeoutError('虚拟机未进入 Running；保留启动结果待核实状态')
        report('starting_controller','虚拟机已运行，正在准备 GA 通道')
        backend.start_controller(config)
        while time.monotonic()<deadline:
            value,ready=current()
            if ready:report('ready','GA 执行器已就绪');return value
            if value and value.get('channel_phase')=='failed':raise RuntimeError(value.get('channel_error') or 'Hyper-V 通道初始化失败')
            if value and value.get('connected'):
                message=(value.get('guest') or {}).get('desktop_error') or value.get('guest_error') or '等待可交互桌面'
                report('waiting_desktop',message)
            elif value and value.get('hvsock_listening'):report('waiting_guest','GA 通道已就绪，等待虚拟机执行器连接')
            else:report('waiting_channel','等待 Hyper-V 通道恢复')
            time.sleep(.5)
        raise TimeoutError('GA 准备超时，请查看当前阶段；保留虚拟机和控制器现场')
    except Exception as error:
        report('failed',str(error));raise
    finally:preparation.release()
