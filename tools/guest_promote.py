"""在专用客体一次性启用提升的执行器；需客体管理员确认。"""
import argparse,ctypes,json,os,subprocess,sys,time,traceback
from pathlib import Path


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--system',action='store_true');args=parser.parse_args()
    root=Path(__file__).resolve().parents[1]
    config=json.loads((root/'guest_connection.json').read_text(encoding='utf-8'))
    if os.environ.get('COMPUTERNAME','').casefold()!=config['expected_computer'].casefold():raise RuntimeError('客体身份不符')
    if not args.system:
        if not ctypes.windll.shell32.IsUserAnAdmin():
            shell=ctypes.WinDLL('shell32',use_last_error=True)
            shell.ShellExecuteW.argtypes=[ctypes.c_void_p,ctypes.c_wchar_p,ctypes.c_wchar_p,ctypes.c_wchar_p,ctypes.c_wchar_p,ctypes.c_int]
            shell.ShellExecuteW.restype=ctypes.c_void_p
            result=shell.ShellExecuteW(None,'runas',str(root/'python/pythonw.exe'),subprocess.list2cmdline([str(Path(__file__).resolve())]),str(root),0) or 0
            if result<=32:raise RuntimeError('管理员启用未获确认')
            return
        script=("$ErrorActionPreference='Stop';$a=New-ScheduledTaskAction -Execute '"+str(root/'python/pythonw.exe')+"' -Argument '"+str(root/'tools/guest_promote.py')+" --system';"
            "$p=New-ScheduledTaskPrincipal -UserId SYSTEM -LogonType ServiceAccount -RunLevel Highest;"
            "Register-ScheduledTask -TaskName GAWindowsMCP-AdminSetup -Action $a -Principal $p -Force|Out-Null;Start-ScheduledTask -TaskName GAWindowsMCP-AdminSetup")
        subprocess.run(['powershell.exe','-NoProfile','-Command',script],check=True,creationflags=subprocess.CREATE_NO_WINDOW)
        return
    import win32ts
    import winreg
    policy=r'SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System'
    with winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE,policy,0,winreg.KEY_READ|winreg.KEY_SET_VALUE) as key:
        try:previous=winreg.QueryValueEx(key,'ConsentPromptBehaviorAdmin')[0]
        except FileNotFoundError:previous=None
        backup=root/'admin_policy_before.json'
        if not backup.exists():backup.write_text(json.dumps({'ConsentPromptBehaviorAdmin':previous}),encoding='utf-8')
        winreg.SetValueEx(key,'ConsentPromptBehaviorAdmin',0,winreg.REG_DWORD,0)
    sessions=[s for s in win32ts.WTSEnumerateSessions() if s['SessionId'] and
        win32ts.WTSQuerySessionInformation(None,s['SessionId'],win32ts.WTSUserName).casefold()==config['expected_user'].casefold()]
    if len(sessions)!=1:raise RuntimeError('目标用户会话不唯一')
    sid=sessions[0]['SessionId']
    console=win32ts.WTSGetActiveConsoleSessionId()
    other=win32ts.WTSQuerySessionInformation(None,console,win32ts.WTSUserName) if console!=0xffffffff else ''
    if other and other.casefold()!=config['expected_user'].casefold():raise RuntimeError('控制台存在其他用户')
    if sid!=console:
        subprocess.run([r'C:\Windows\System32\tscon.exe',str(sid),'/dest:console'],check=True,creationflags=subprocess.CREATE_NO_WINDOW)
    entry=str(root/'runtime/app/plugin_guest.py').replace("'","''")
    task='GAWindowsMCP-'+config['service_id']
    script=("$ErrorActionPreference='Stop';$entry='"+entry+"';Get-CimInstance Win32_Process|Where-Object{$_.Name -eq 'pythonw.exe' -and $_.CommandLine -and $_.CommandLine.Contains($entry)}|ForEach-Object{Stop-Process -Id $_.ProcessId -Force};Start-Sleep -Seconds 1;Start-ScheduledTask -TaskName '"+task+"'")
    subprocess.run(['powershell.exe','-NoProfile','-Command',script],check=True,creationflags=subprocess.CREATE_NO_WINDOW)
    (root/'admin_setup.json').write_text(json.dumps({'ok':True,'session_id':sid,'console':True,'time':time.time()}),encoding='utf-8')


if __name__=='__main__':
    try:main()
    except Exception:
        root=Path(__file__).resolve().parents[1]
        (root/'admin_setup.json').write_text(json.dumps({'ok':False,'error':traceback.format_exc()}),encoding='utf-8')
        raise
