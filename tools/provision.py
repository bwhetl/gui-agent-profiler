"""通过明确配置的 VM 管理队列一次性安装独立客体目录；运行时不依赖该管理通道。"""
import argparse
import base64
import ctypes
from ctypes import wintypes as w
import hashlib
import io
import inspect
import json
from pathlib import Path, PureWindowsPath
import sys
import time
import uuid
import zipfile

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'runtime/app'))
from record_storage import atomic_json, read_json
from vm_lease import VmLease
from guest_bootstrap import unique_active_session


def shared_json(path):
    """读取其他进程原子替换的状态文件，显式允许 FILE_SHARE_DELETE。"""
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.CreateFileW.argtypes=[w.LPCWSTR,w.DWORD,w.DWORD,ctypes.c_void_p,w.DWORD,w.DWORD,w.HANDLE]
    kernel.CreateFileW.restype=w.HANDLE
    kernel.ReadFile.argtypes=[w.HANDLE,ctypes.c_void_p,w.DWORD,ctypes.POINTER(w.DWORD),ctypes.c_void_p]
    kernel.ReadFile.restype=w.BOOL
    kernel.CloseHandle.argtypes=[w.HANDLE]
    handle=kernel.CreateFileW(str(path),0x80000000,7,None,3,0x08000000,None)
    if handle==ctypes.c_void_p(-1).value:raise ctypes.WinError(ctypes.get_last_error())
    try:
        buffer=ctypes.create_string_buffer(1024*1024);count=w.DWORD()
        if not kernel.ReadFile(handle,buffer,len(buffer),ctypes.byref(count),None):
            raise ctypes.WinError(ctypes.get_last_error())
        if count.value==len(buffer):raise ValueError('管理状态文件过大')
        return json.loads(buffer.raw[:count.value].decode('utf-8-sig'))
    finally:kernel.CloseHandle(handle)


class Management:
    def __init__(self, folder, vm_id):
        self.folder=Path(folder).resolve(strict=True)
        self.vm_id=vm_id

    def submit(self, method, params, timeout=90):
        state=shared_json(self.folder/'host_status.json')
        if (state.get('vm_id')!=self.vm_id or not state.get('connected')
                or time.time()-state.get('updated_at',0)>15 or state.get('gui_enabled') is not False):
            raise RuntimeError('管理通道的 VM 身份、连接或新鲜度不符')
        identifier=uuid.uuid4().hex
        atomic_json(self.folder/'queue'/(identifier+'.json'),
            {'id':identifier,'vm_id':self.vm_id,'session_id':state['session_id'],'method':method,'params':params,
             'submitted_at':time.time(),'expires_at':time.time()+timeout})
        path=self.folder/'results'/(identifier+'.json')
        deadline=time.monotonic()+timeout
        while time.monotonic()<deadline:
            if path.is_file():
                result=read_json(path)
                if not result.get('ok'):raise RuntimeError('管理请求失败：'+str(result.get('error')))
                return result['result']
            time.sleep(.15)
        raise TimeoutError('管理结果未知，未重发：'+identifier)

    def command(self, code, timeout=45):
        result=self.submit('run_powershell',{'script':"$ErrorActionPreference='Stop';$ProgressPreference='SilentlyContinue';"+code,
                                           'timeout':timeout},timeout+30)
        if result['returncode']!=0:
            raise RuntimeError('客体安装命令失败：'+result['stderr'][:1500])
        return result['stdout']

    def upload(self, target, raw):
        quoted=quote(target)
        # 管理通道把脚本转为 UTF-16/Base64 命令行；分片同时满足 Windows 32K 命令行上限。
        for offset in range(0,len(raw),6144):
            data=base64.b64encode(raw[offset:offset+6144]).decode('ascii')
            code=(f'$p={quoted};[IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($p))|Out-Null;'
                  '$s=[IO.File]::Open($p,[IO.FileMode]::OpenOrCreate,[IO.FileAccess]::Write,[IO.FileShare]::None);'
                  f"try{{if($s.Length -ne {offset}){{throw '传输位置变化，未重发'}};$s.Position={offset};"
                  f"$b=[Convert]::FromBase64String('{data}');$s.Write($b,0,$b.Length)}}finally{{$s.Dispose()}}")
            self.command(code)


def quote(value):
    return "'"+str(value).replace("'","''")+"'"


def session_preflight_code(guest_root, seed, expected_user):
    """在客体运行与启动器同源的只读检查，不依赖已部署版本。"""
    script = (inspect.getsource(unique_active_session) + '\nimport json, sys\ntry:\n'
              + '    unique_active_session(json.loads(' + repr(json.dumps(expected_user)) + '))\n'
              + "except Exception:\n    print('session_preflight_rejected', file=sys.stderr)\n    sys.exit(1)\n")
    encoded = base64.b64encode(script.encode('utf-8')).decode('ascii')
    return (f'$checkPython=Join-Path {quote(guest_root)} "python/python.exe";'
            f'if(-not(Test-Path -LiteralPath $checkPython)){{$checkPython=Join-Path {quote(seed)} "python.exe"}};'
            f'$checkCode=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String(\'{encoded}\'));'
            '$checkCode | & $checkPython -B -X utf8 -;'
            "if($LASTEXITCODE -ne 0){throw '目标用户没有唯一的活动会话，拒绝部署切换'};")


def deploy(connection, settings, *, idle_worker_pid=None):
    guest_root=PureWindowsPath(settings['guest_root'])
    if not guest_root.is_absolute() or guest_root.name!='GA-Windows-MCP':
        raise ValueError('独立客体目录必须是明确命名为 GA-Windows-MCP 的绝对目录')
    seed=PureWindowsPath(settings['python_seed'])
    if not seed.is_absolute() or guest_root==seed or guest_root in seed.parents or seed in guest_root.parents:
        raise ValueError('Python 种子与独立客体目录必须分开')
    channel=Management(settings['management_channel'],connection['vm_id'])
    preflight=session_preflight_code(guest_root,seed,settings['expected_user'])
    channel.command(preflight)
    install_id=uuid.uuid4().hex
    stage=guest_root/'staging'/install_id
    files={p.relative_to(ROOT).as_posix():p.read_bytes() for p in (ROOT/'runtime/app').glob('*.py')}
    files['tools/guest_bootstrap.py']=(ROOT/'tools/guest_bootstrap.py').read_bytes()
    files['tools/guest_promote.py']=(ROOT/'tools/guest_promote.py').read_bytes()
    files['guest_connection.json']=json.dumps({
        'vm_id':connection['vm_id'],'service_id':connection['service_id'],
        'expected_computer':settings['expected_computer'],'expected_user':settings['expected_user'],
        'guest_results':str(guest_root/'data/runs'),'session_timeout_s':connection['session_timeout_s']},
        ensure_ascii=False,indent=2).encode('utf-8')
    manifest={name:hashlib.sha256(raw).hexdigest() for name,raw in files.items()}
    package=io.BytesIO()
    with zipfile.ZipFile(package,'w',compression=zipfile.ZIP_DEFLATED) as archive:
        for name,raw in files.items():
            archive.writestr(name,raw)
    payload=package.getvalue()
    channel.upload(str(stage/'runtime.zip'),payload)
    task_name='GAWindowsMCP-'+connection['service_id']
    # 只写新目录并管理本插件自己的计划任务；不停止旧桌面版服务。
    code=r'''
$root=__ROOT__;$stage=__STAGE__;$seed=__SEED__;$task=__TASK__
$zip=Join-Path $stage 'runtime.zip'
if((Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash.ToLower() -ne '__PACKAGE_SHA__'){throw '安装包传输不完整'}
Add-Type -AssemblyName System.IO.Compression.FileSystem
[IO.Compression.ZipFile]::ExtractToDirectory($zip,$stage)
$manifest=ConvertFrom-Json @'
__MANIFEST__
'@
foreach($p in $manifest.PSObject.Properties){
 $path=Join-Path $stage $p.Name
 if((Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLower() -ne $p.Value){throw '部署文件校验失败'}
}
$existing=Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue
if($existing -and $existing.State -eq 'Running'){throw '独立部署进程仍在运行，不覆盖'}
$workers=@(Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -and $_.CommandLine.Contains($root+'\runtime\app\plugin_guest.py') })
__SESSION_PREFLIGHT__
if(__WORKER__ -gt 0){
 if($workers.Count -ne 1 -or $workers[0].ProcessId -ne __WORKER__){throw '执行器身份变化，未停止'}
 Stop-Process -Id __WORKER__ -Force -ErrorAction Stop
 Wait-Process -Id __WORKER__ -Timeout 8 -ErrorAction SilentlyContinue
}elseif($workers.Count){throw '独立执行器尚未退出，不覆盖运行中的代码'}
if(-not(Test-Path -LiteralPath ($root+'\python\pythonw.exe'))){
 if(-not(Test-Path -LiteralPath ($seed+'\pythonw.exe'))){throw 'Python 种子目录无效'}
 Copy-Item -LiteralPath $seed -Destination ($root+'\python') -Recurse
}
$pth=@(Get-ChildItem -LiteralPath ($root+'\python') -Filter 'python*._pth')
if($pth.Count -ne 1){throw 'Python 搜索路径配置不唯一'}
$zip=@(Get-ChildItem -LiteralPath ($root+'\python') -Filter 'python*.zip')
if($zip.Count -ne 1){throw 'Python 标准库配置不唯一'}
[IO.File]::WriteAllText($pth[0].FullName,($zip[0].Name+"`n.`n../runtime/app`nLib/site-packages`nimport site`n"),[Text.UTF8Encoding]::new($false))
foreach($p in $manifest.PSObject.Properties){
 $target=Join-Path $root $p.Name
 [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($target))|Out-Null
 Copy-Item -LiteralPath (Join-Path $stage $p.Name) -Destination $target -Force
}
$action=New-ScheduledTaskAction -Execute ($root+'\python\pythonw.exe') -Argument ('-B -X utf8 "'+$root+'\tools\guest_bootstrap.py" --root "'+$root+'"') -WorkingDirectory $root
$principal=New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
$trigger=New-ScheduledTaskTrigger -AtLogOn -User __USER__
$settings=New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::FromMinutes(3)) -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName $task -Action $action -Principal $principal -Trigger $trigger -Settings $settings -Description 'Independent GA Windows MCP; no action replay' -Force|Out-Null
Start-ScheduledTask -TaskName $task
[pscustomobject]@{root=$root;task=$task;files=$manifest.PSObject.Properties.Count;old_services_modified=$false}|ConvertTo-Json -Compress
'''
    code=(code.replace('__SESSION_PREFLIGHT__',preflight).replace('__ROOT__',quote(guest_root)).replace('__STAGE__',quote(stage)).replace('__SEED__',quote(seed))
          .replace('__TASK__',quote(task_name)).replace('__USER__',quote(settings['expected_user']))
          .replace('__MANIFEST__',json.dumps(manifest,ensure_ascii=False)).replace('__WORKER__',str(int(idle_worker_pid or 0)))
          .replace('__PACKAGE_SHA__',hashlib.sha256(payload).hexdigest()))
    result=json.loads(channel.command(code,timeout=90))
    atomic_json(ROOT/'state/guest_install.json',{'install_id':install_id,'manifest':manifest,**result})
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['install','update','command','read'])
    parser.add_argument('--script-file',type=Path)
    parser.add_argument('--path')
    args=parser.parse_args()
    connection=read_json(ROOT/'state/runtime.json')
    settings=read_json(ROOT/'config/provisioning.json')
    manager=Management(settings['management_channel'],connection['vm_id'])
    if args.action=='install':result=deploy(connection,settings)
    elif args.action=='update':
        from runtime import status
        lock=VmLease(connection['lease_root'],connection['vm_id'])
        lock.acquire('independent-runtime-update')
        try:
            current=status(connection);guest=current.get('guest') or {}
            if current.get('session_id') or guest.get('system_session_id') or guest.get('hooks_active'):
                raise RuntimeError('独立会话尚未结束，拒绝更新')
            if not guest or guest.get('owned_inputs',{}).get('keys') or guest.get('owned_inputs',{}).get('buttons'):
                raise RuntimeError('尚未确认客体没有持有输入，拒绝更新')
            worker_pid=int(guest['process']['pid'])
            # 连接中断时保留运行中的客体。先完整传输并校验，再在同一客体命令内切换。
            result=deploy(connection,settings,idle_worker_pid=worker_pid)
        finally:lock.release()
    elif args.action=='read':result=manager.submit('read_text',{'path':args.path,'tail_bytes':256*1024})
    else:
        if args.script_file is None:raise ValueError('需要 --script-file UTF-8 文件')
        result=manager.command(args.script_file.read_text(encoding='utf-8'),timeout=90)
    print(json.dumps(result,ensure_ascii=False))


if __name__=='__main__':main()
