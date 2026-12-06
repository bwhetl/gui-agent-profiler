"""仅供已认证、持 VM 锁的客体会话运行管理员 PowerShell。"""
import base64
import ctypes
from pathlib import Path
import subprocess
import tempfile


def execute(script,timeout_s=20,cwd=None):
    if not ctypes.windll.shell32.IsUserAnAdmin():
        raise PermissionError('客体执行器尚未以管理员身份启动')
    if not isinstance(script,str) or not 1<=len(script)<=12000:
        raise ValueError('PowerShell 命令长度必须为 1～12000 字符')
    if type(timeout_s) is not int or not 1<=timeout_s<=30:
        raise ValueError('命令超时范围为 1～30 秒')
    directory=Path(cwd).resolve(strict=True) if cwd else None
    if directory and not directory.is_dir():raise ValueError('客体工作目录无效')
    code="[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false);$ErrorActionPreference='Stop';$ProgressPreference='SilentlyContinue';"+script
    args=['powershell.exe','-NoProfile','-NonInteractive','-EncodedCommand',base64.b64encode(code.encode('utf-16-le')).decode()]
    with tempfile.TemporaryFile() as output,tempfile.TemporaryFile() as errors:
        process=subprocess.Popen(args,cwd=directory,stdin=subprocess.DEVNULL,stdout=output,stderr=errors,creationflags=subprocess.CREATE_NO_WINDOW)
        timed_out=False
        try:process.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out=True;process.kill();process.wait(5)
        output.seek(0);errors.seek(0)
        stdout=output.read(65537);stderr=errors.read(65537)
        return {'pid':process.pid,'returncode':process.returncode,'timed_out':timed_out,
            'outcome_unknown':timed_out,'stdout':stdout[:65536].decode('utf-8',errors='replace'),
            'stderr':stderr[:65536].decode('utf-8',errors='replace'),'truncated':len(stdout)>65536 or len(stderr)>65536,
            'administrator':True,'host_execution':False}
