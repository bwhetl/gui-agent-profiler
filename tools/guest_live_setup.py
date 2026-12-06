"""只在配置的 Hyper-V 客体安装只读 VNC 与本地验收页面。由 SYSTEM 管理通道运行。"""
import json
import os
from pathlib import Path
import subprocess
import winreg


def main():
    root = Path(__file__).resolve().parents[1]
    config = json.loads((root/'config.json').read_text(encoding='utf-8'))
    if os.environ.get('COMPUTERNAME','').casefold() != config['expected_computer'].casefold():
        raise RuntimeError('客体身份不符')
    check = subprocess.run(['powershell.exe','-NoProfile','-Command',
        '(Get-CimInstance Win32_ComputerSystem).Model'],capture_output=True,text=True,check=True)
    if check.stdout.strip() != 'Virtual Machine':
        raise RuntimeError('禁止在宿主机安装 VNC')
    installed = Path(r'C:\Program Files\TightVNC\tvnserver.exe').exists()
    marker = root/'installed.json'
    if installed and not marker.is_file():
        raise RuntimeError('存在非本程序安装的 TightVNC，请先人工核实')
    if not installed:
        result = subprocess.run(['msiexec.exe','/i',str(root/'tightvnc.msi'),'/qn','/norestart',
            'ADDLOCAL=Server','SERVER_REGISTER_AS_SERVICE=1','SERVER_ADD_FIREWALL_EXCEPTION=0',
            'SERVER_ALLOW_SAS=0','SET_LOOPBACKONLY=1','VALUE_OF_LOOPBACKONLY=1',
            'SET_ALLOWLOOPBACK=1','VALUE_OF_ALLOWLOOPBACK=1'],timeout=120)
        if result.returncode not in (0,3010):
            raise RuntimeError('TightVNC 安装失败：'+str(result.returncode))
        marker.write_text(json.dumps({'installed_by':'ga-windows-independent'}),encoding='utf-8')
    subprocess.run(['sc.exe','stop','tvnserver'],capture_output=True)
    import time
    time.sleep(2)
    with winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE,r'SOFTWARE\TightVNC\Server',0,winreg.KEY_SET_VALUE) as key:
        values = {'AcceptRfbConnections':1,'RfbPort':5907,'UseVncAuthentication':1,
            'UseControlAuthentication':1,'BlockRemoteInput':1,'LoopbackOnly':1,'AllowLoopback':1,
            'AcceptHttpConnections':0,'RunControlInterface':0,'AlwaysShared':1,
            'DisconnectAction':0,'EnableFileTransfers':0,'RemoveWallpaper':0,
            'IdleTimeout':0,'NeverShared':0,'LogLevel':0}
        for name,value in values.items():
            winreg.SetValueEx(key,name,0,winreg.REG_DWORD,value)
        for name,value in config['encrypted_passwords'].items():
            winreg.SetValueEx(key,name,0,winreg.REG_BINARY,bytes.fromhex(value))
    subprocess.run(['sc.exe','start','tvnserver'],capture_output=True,check=True)
    print(json.dumps({'installed':True,'read_only':True,'vnc_port':5907,'loopback_only':True}))


if __name__=='__main__':
    main()
