"""客体内验收通过后，接入宿主机工作台；宿主机不安装 VNC 被控服务。"""
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools'))
sys.path.insert(0,str(ROOT/'runtime/app'))
from provision import Management, quote
from vm_lease import VmLease
sys.path.insert(0,str(ROOT))
from tools.workbench import configure


def main():
    connection=json.loads((ROOT/'config/connection.json').read_text(encoding='utf-8'))
    settings=json.loads((ROOT/'config/provisioning.json').read_text(encoding='utf-8'))
    guest=json.loads((ROOT/'state/live_setup/guest_config.json').read_text(encoding='utf-8'))
    workbench=configure(vm_access=True)
    manager=Management(settings['management_channel'],connection['vm_id'])
    lock=VmLease(connection['lease_root'],connection['vm_id'])
    lock.acquire('live-host-connect')
    try:
        script=r'''
if($env:COMPUTERNAME -ne __COMPUTER__){throw '客体身份不符'}
$marker=__MARKER__;if(-not(Test-Path -LiteralPath $marker)){throw '尚未在客体验收安装'}
Stop-ScheduledTask -TaskName GAWindowsMCP-Live
$entry=__ENTRY__
Get-CimInstance Win32_Process|Where-Object{$_.Name -eq 'pythonw.exe' -and $_.CommandLine -and $_.CommandLine.Contains($entry)}|ForEach-Object{Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue}
Stop-Service tvnserver
Set-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\TightVNC\Server' -Name LoopbackOnly -Value 0
$name='GAWindowsMCP-VNC-HostViewer';$rule=Get-NetFirewallRule -Name $name -ErrorAction SilentlyContinue
if($rule){Remove-NetFirewallRule -Name $name}
New-NetFirewallRule -Name $name -DisplayName 'GA 虚拟机直播：仅宿主机观看' -Direction Inbound -Action Allow -Protocol TCP -LocalPort 5907 -RemoteAddress __HOST__ -Profile Any|Out-Null
Start-Service tvnserver
Start-ScheduledTask -TaskName GAWindowsMCP-Live
[pscustomobject]@{vnc_port=5907;read_only=$true;allowed_host=__HOST__}|ConvertTo-Json -Compress
'''.replace('__COMPUTER__',quote(settings['expected_computer'])).replace('__MARKER__',quote(settings['guest_root']+r'\live\installed.json')).replace('__ENTRY__',quote(settings['guest_root']+r'\live\start.py')).replace('__HOST__',quote(workbench['host_address']))
        print(manager.command(script))
        live={'vm_id':connection['vm_id'],'name':'Insight 虚拟机','bind':'127.0.0.1','ws_port':18774,
            'vnc_host':workbench['vm_address'],'vnc_port':5907,'view_password':guest['view_password'],
            'allowed_clients':['127.0.0.1','::1'],
            'origins':['http://127.0.0.1:'+str(workbench['port']),'http://localhost:'+str(workbench['port'])]}
        (ROOT/'state/live.json').write_text(json.dumps(live,ensure_ascii=False,indent=2),encoding='utf-8')
        print('宿主机观看配置已保存；重启本仓库工作台服务后生效。')
    finally:
        lock.release()


if __name__=='__main__':
    main()
