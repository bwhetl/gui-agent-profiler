"""先部署客体只读直播测试端。安装包与 Python wheel 由本机校验后提供。"""
import hashlib
import json
from pathlib import Path
import secrets
import subprocess
import sys
import uuid
import zipfile

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools'))
sys.path.insert(0,str(ROOT/'runtime/app'))
from provision import Management, quote
from vm_lease import VmLease


def powershell(script):
    result=subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-Command',
        "$ErrorActionPreference='Stop';[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false);"+script],
        capture_output=True,encoding='utf-8',timeout=90,creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        raise RuntimeError(result.stderr[:1500])
    return result.stdout.strip()


def encrypted(password):
    from Crypto.Cipher import DES
    key=bytes(int(f'{b:08b}'[::-1],2) for b in [23,82,107,6,35,78,88,7])
    return DES.new(key,DES.MODE_ECB).encrypt(password.encode('ascii')[:8].ljust(8,b'\0')).hex()


def main():
    connection=json.loads((ROOT/'config/connection.json').read_text(encoding='utf-8'))
    provisioning=json.loads((ROOT/'config/provisioning.json').read_text(encoding='utf-8'))
    state=ROOT/'state/live_setup'
    manifest=json.loads((state/'versions.json').read_text(encoding='utf-8'))
    if hashlib.sha256((state/'tightvnc.msi').read_bytes()).hexdigest()!=manifest['tightvnc_sha256']:
        raise RuntimeError('安装包校验失败')
    config_path=state/'guest_config.json'
    if config_path.exists():
        config=json.loads(config_path.read_text(encoding='utf-8'))
    else:
        password=secrets.token_hex(4)
        config={'expected_computer':provisioning['expected_computer'],'name':'Insight 虚拟机',
            'bind':'127.0.0.1','http_port':18773,'ws_port':18774,'vnc_host':'127.0.0.1','vnc_port':5907,
            'view_password':password,'token':secrets.token_urlsafe(32),
            'allowed_clients':['127.0.0.1','::1'],
            'origins':['http://127.0.0.1:18773','http://localhost:18773'],
            'encrypted_passwords':{'Password':encrypted(secrets.token_hex(4)),
                'PasswordViewOnly':encrypted(password),'ControlPassword':encrypted(secrets.token_hex(4))}}
        config_path.write_text(json.dumps(config,ensure_ascii=False,indent=2),encoding='utf-8')
    bundle=state/'guest_live.zip'
    with zipfile.ZipFile(bundle,'w',zipfile.ZIP_DEFLATED) as z:
        z.write(state/'tightvnc.msi','tightvnc.msi')
        z.writestr('config.json',json.dumps(config,ensure_ascii=False))
        z.write(ROOT/'tools/guest_live_setup.py','tools/guest_live_setup.py')
        z.write(ROOT/'workbench/live.py','live.py')
        for name in ['live.html','live.js','live.css']:
            z.write(ROOT/'workbench/static'/name,'static/'+name)
        for path in (ROOT/'workbench/static/vendor/novnc').rglob('*'):
            if path.is_file():
                z.write(path,'static/vendor/novnc/'+path.relative_to(ROOT/'workbench/static/vendor/novnc').as_posix())
        wheel=next(state.glob('websockets-16.0-cp312-cp312-win_amd64.whl'))
        with zipfile.ZipFile(wheel) as lib:
            for name in lib.namelist():
                if name.startswith('websockets/'):
                    z.writestr('lib/'+name,lib.read(name))
        with zipfile.ZipFile(next(state.glob('pycryptodome-3.23.0-*.whl'))) as lib:
            for name in lib.namelist():
                if name.startswith('Crypto/'):
                    z.writestr('lib/'+name,lib.read(name))
        z.writestr('start.py',"import sys\nfrom pathlib import Path\nr=Path(__file__).parent\nsys.path.insert(0,str(r/'lib'))\nsys.path.insert(0,str(r))\nfrom live import standalone\nimport json\nstandalone(json.loads((r/'config.json').read_text(encoding='utf-8')),r/'static')\n")
    manager=Management(provisioning['management_channel'],connection['vm_id'])
    guest=provisioning['guest_root']+r'\live'
    destination=provisioning['guest_root']+r'\staging\guest_live_'+uuid.uuid4().hex[:12]+'.zip'
    lock=VmLease(connection['lease_root'],connection['vm_id'])
    lock.acquire('guest-live-setup')
    previously_enabled=None
    try:
        previously_enabled=json.loads(powershell("$v=Get-VM -Id "+quote(connection['vm_id'])+";Get-VMIntegrationService -VM $v|Where-Object{$_.Name -eq '来宾服务接口'}|Select-Object -ExpandProperty Enabled|ConvertTo-Json -Compress"))
        ps="$v=Get-VM -Id "+quote(connection['vm_id'])+";$s=Get-VMIntegrationService -VM $v|Where-Object{$_.Name -eq '来宾服务接口'};Enable-VMIntegrationService -VMIntegrationService $s;Copy-VMFile -VM $v -SourcePath "+quote(bundle)+" -DestinationPath "+quote(destination)+" -FileSource Host -CreateFullPath"
        powershell(ps)
        digest=hashlib.sha256(bundle.read_bytes()).hexdigest()
        stop=("$task=Get-ScheduledTask -TaskName GAWindowsMCP-Live -ErrorAction SilentlyContinue;"
              "if($task){Stop-ScheduledTask -TaskName GAWindowsMCP-Live};"
              "$entry="+quote(guest+r'\start.py')+";"
              "$processes=@(Get-CimInstance Win32_Process|Where-Object{$_.Name -eq 'pythonw.exe' -and $_.CommandLine -and $_.CommandLine.Contains($entry)});"
              "foreach($p in $processes){Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue};"
              "Start-Sleep -Seconds 2;")
        output=manager.command("if((Get-FileHash -LiteralPath "+quote(destination)+" -Algorithm SHA256).Hash.ToLower() -ne '"+digest+"'){throw '文件校验失败'};"+stop+"Expand-Archive -LiteralPath "+quote(destination)+" -DestinationPath "+quote(guest)+" -Force;& "+quote(provisioning['guest_root']+r'\python\python.exe')+" -X utf8 "+quote(guest+r'\tools\guest_live_setup.py'),timeout=150)
        print(output)
        script=r'''
$task='GAWindowsMCP-Live';$root=__ROOT__;$python=__PYTHON__
$a=New-ScheduledTaskAction -Execute $python -Argument ('-B -X utf8 "'+$root+'\start.py"') -WorkingDirectory $root
$p=New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
$settings=New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 3 -RestartInterval ([TimeSpan]::FromMinutes(1))
Register-ScheduledTask -TaskName $task -Action $a -Principal $p -Settings $settings -Trigger (New-ScheduledTaskTrigger -AtStartup) -Force|Out-Null
Start-ScheduledTask -TaskName $task
[pscustomobject]@{task=$task;guest_only=$true}|ConvertTo-Json -Compress
'''.replace('__ROOT__',quote(guest)).replace('__PYTHON__',quote(provisioning['guest_root']+r'\python\pythonw.exe'))
        print(manager.command(script))
    finally:
        try:
            if previously_enabled is False:
                powershell("$v=Get-VM -Id "+quote(connection['vm_id'])+";$s=Get-VMIntegrationService -VM $v|Where-Object{$_.Name -eq '来宾服务接口'};Disable-VMIntegrationService -VMIntegrationService $s")
        finally:
            lock.release()


if __name__=='__main__':
    main()
