"""由客体 SYSTEM 计划任务将独立执行器启动到指定用户的已登录会话，不恢复历史动作。"""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import time


def unique_active_session(expected_user, sessions=None):
    """只读选择启动器支持的唯一活动会话；不输出账户信息。"""
    if sessions is None:
        import win32ts as sessions
    candidates = []
    for session in sessions.WTSEnumerateSessions():
        if session['SessionId'] and session['State'] == sessions.WTSActive:
            user = sessions.WTSQuerySessionInformation(None, session['SessionId'], sessions.WTSUserName)
            if user.casefold() == expected_user.casefold():
                candidates.append(session['SessionId'])
    if len(candidates) != 1:
        raise RuntimeError('目标用户没有唯一的活动会话；未启动或切换执行器')
    return candidates[0]


def launch(root):
    import win32con
    import win32process
    import win32profile
    import win32ts
    import win32security

    path = root/'guest_connection.json'
    config = json.loads(path.read_text(encoding='utf-8'))
    code = ("[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false);"
            "$s=Get-CimInstance Win32_ComputerSystem;[pscustomobject]@{name=$env:COMPUTERNAME;model=$s.Model}|ConvertTo-Json -Compress")
    result = subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-Command',code], capture_output=True,
                            encoding='utf-8', timeout=20, creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        raise RuntimeError('无法核实客体身份')
    identity = json.loads(result.stdout)
    if identity['model'] != 'Virtual Machine' or identity['name'].casefold() != config['expected_computer'].casefold():
        raise RuntimeError('只允许在指定 Hyper-V 客体安装执行器')
    selected = unique_active_session(config['expected_user'])
    config['required_session_id'] = selected
    path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding='utf-8')
    token = win32ts.WTSQueryUserToken(selected)
    # SYSTEM 启动器取得同一用户的完整管理员令牌，不改变宿主机权限。
    if win32security.GetTokenInformation(token,win32security.TokenElevationType)==3:
        elevated=win32security.GetTokenInformation(token,win32security.TokenLinkedToken)
        token.Close();token=elevated
    config['require_administrator']=True
    path.write_text(json.dumps(config,ensure_ascii=False,indent=2),encoding='utf-8')
    try:
        environment = win32profile.CreateEnvironmentBlock(token, False)
        startup = win32process.STARTUPINFO()
        startup.lpDesktop = 'winsta0\\default'
        startup.dwFlags = win32con.STARTF_USESHOWWINDOW
        startup.wShowWindow = win32con.SW_HIDE
        executable = root/'python/pythonw.exe'
        command = subprocess.list2cmdline([str(executable),'-B','-X','utf8',str(root/'runtime/app/plugin_guest.py'),
                                          '--config',str(path)])
        process, thread, pid, tid = win32process.CreateProcessAsUser(token, str(executable), command,
            None, None, False, win32con.CREATE_UNICODE_ENVIRONMENT|win32con.CREATE_NO_WINDOW,
            environment, str(root), startup)
        process.Close();thread.Close()
        return {'pid':pid,'session_id':selected,'command':command,'input_sent':False}
    finally:
        token.Close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    args = parser.parse_args()
    root = args.root.resolve(strict=True)
    if not (root/'runtime/app/plugin_guest.py').is_file():
        raise RuntimeError('独立客体部署目录不完整')
    status = root/'bootstrap_status.json'
    deadline = time.monotonic()+120
    while True:
        try:
            result = launch(root)
            status.write_text(json.dumps({'ok':True,**result},ensure_ascii=False,indent=2),encoding='utf-8')
            return
        except Exception as error:
            status.write_text(json.dumps({'ok':False,'error':str(error),'time':time.time()},ensure_ascii=False),encoding='utf-8')
            if time.monotonic() >= deadline:
                raise
            time.sleep(2)


if __name__=='__main__':main()
