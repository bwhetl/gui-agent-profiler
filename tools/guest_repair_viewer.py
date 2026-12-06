"""客体管理员一次性重载独立直播服务；之后服务自动维护访问规则。"""
import json,os,subprocess,sys,traceback
from pathlib import Path
root=Path(__file__).resolve().parent
sys.path.insert(0,str(root));sys.path.insert(0,str(root/'lib'))
try:
    config=json.loads((root/'config.json').read_text(encoding='utf-8'))
    if os.environ.get('COMPUTERNAME','').casefold()!=config['expected_computer'].casefold():
        raise RuntimeError('客体身份不符')
    from live import refresh_viewer_gateway
    refresh_viewer_gateway()
    entry=str(root/'start.py').replace("'","''")
    script=("$ErrorActionPreference='Stop';Stop-ScheduledTask -TaskName GAWindowsMCP-Live;"
        "$entry='"+entry+"';Get-CimInstance Win32_Process|Where-Object{$_.Name -eq 'pythonw.exe' -and $_.CommandLine -and $_.CommandLine.Contains($entry)}|ForEach-Object{Stop-Process -Id $_.ProcessId -Force};"
        "Start-Sleep -Seconds 1;Start-ScheduledTask -TaskName GAWindowsMCP-Live")
    result=subprocess.run(['powershell.exe','-NoProfile','-Command',script],capture_output=True,timeout=30,creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:raise RuntimeError('直播服务重载失败')
    status={'ok':True}
except Exception:
    status={'ok':False,'error':traceback.format_exc()}
(root/'repair_result.json').write_text(json.dumps(status,ensure_ascii=False,indent=2),encoding='utf-8')
