"""独立 Hyper-V 客体执行进程；空闲时无输入钩子，连接丢失不重放动作。"""
import argparse
import base64
import ctypes
from ctypes import wintypes as w
from datetime import datetime
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
import uuid
import pixel_window

from background_runtime import facts
from desktop_backend import DesktopControl, DesktopMonitor, initialize_dpi
from input_gate import InputGate
from record_storage import atomic_json
from runtime_config import RUNTIME_KIND, VERSION
from system_desktop import SystemSession
from vm_session import session_details
from vm_transport import Peer, hv_socket
import observation
import capabilities


def input_desktop():
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    session_id = w.DWORD()
    if not kernel.ProcessIdToSessionId(os.getpid(), ctypes.byref(session_id)):
        raise ctypes.WinError(ctypes.get_last_error())
    session = session_details(session_id.value)
    if session['lock_state'] != 'unlocked' or session['connect_state'] != 'active':
        raise RuntimeError('客体登录会话不可交互：' + session['connect_state'] + '/' + session['lock_state'])
    user = ctypes.WinDLL('user32', use_last_error=True)
    user.OpenInputDesktop.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    user.OpenInputDesktop.restype = w.HANDLE
    user.GetUserObjectInformationW.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD)]
    user.CloseDesktop.argtypes = [w.HANDLE]
    handle = user.OpenInputDesktop(0, False, 1)
    if not handle:
        raise RuntimeError('无法访问客体输入桌面')
    try:
        text, size = ctypes.create_unicode_buffer(256), w.DWORD()
        if not user.GetUserObjectInformationW(handle, 2, text, ctypes.sizeof(text), ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        if text.value != 'Default':
            raise RuntimeError('客体处于锁屏或安全桌面：' + text.value)
        return text.value
    finally:
        user.CloseDesktop(handle)


def environment(config):
    code = ("[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false);"
            "$s=Get-CimInstance Win32_ComputerSystem;[pscustomobject]@{computer=$env:COMPUTERNAME;"
            "manufacturer=$s.Manufacturer;model=$s.Model}|ConvertTo-Json -Compress")
    process = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', code],
                             capture_output=True, text=True, encoding='utf-8', timeout=20,
                             creationflags=subprocess.CREATE_NO_WINDOW)
    if process.returncode:
        raise RuntimeError('无法核实客体硬件身份：' + process.stderr[:300])
    value = json.loads(process.stdout)
    if value['manufacturer'].lower() != 'microsoft corporation' or value['model'] != 'Virtual Machine':
        raise RuntimeError('执行器只允许运行在 Hyper-V 客体，禁止宿主机桌面')
    session_id = w.DWORD()
    if not ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session_id)) or not session_id.value:
        raise RuntimeError('执行器需要已登录的客体用户会话，禁止 Session 0')
    if value['computer'].casefold() != config['expected_computer'].casefold():
        raise RuntimeError('客体计算机名与部署配置不符')
    if os.environ.get('USERNAME', '').casefold() != config['expected_user'].casefold():
        raise RuntimeError('客体用户与部署配置不符')
    if config.get('required_session_id') is not None and session_id.value != config['required_session_id']:
        raise RuntimeError('执行器不在指定交互会话，未安装输入钩子')
    value['administrator']=bool(ctypes.windll.shell32.IsUserAnAdmin())
    if config.get('require_administrator') and not value['administrator']:
        raise RuntimeError('要求管理员执行器，但当前令牌未提升')
    value.update(vm_id=str(uuid.UUID(config['vm_id'])), service_id=str(uuid.UUID(config['service_id'])),
                 runtime_kind=RUNTIME_KIND, version=VERSION, session_id=session_id.value,
                 user=os.environ.get('USERNAME'), process=facts(), source_root=str(Path(__file__).resolve().parents[1]))
    return value


class Guest:
    def __init__(self, config):
        self.config = config
        self.environment = environment(config)
        self.timeout = float(config.get('session_timeout_s', 12))
        if not 6 <= self.timeout <= 60:
            raise ValueError('会话超时范围应为 6～60 秒')
        initialize_dpi()
        self.directory = Path(config['guest_results']) / (datetime.now().strftime('%Y%m%d_%H%M%S_') + uuid.uuid4().hex[:8])
        self.directory.mkdir(parents=True)
        self.task_id = uuid.uuid4().hex
        self.operation_lock = threading.RLock()
        self.state_lock = threading.RLock()
        self.log_lock = threading.Lock()
        self.closed = threading.Event()
        self.system = None
        self.monitor = None
        self.action_overlay = None
        self.input_gate = InputGate()
        self.control = DesktopControl(self.control_changed)
        self.control.pause('独立执行器空闲')
        self.deadline = 0
        self.actions = 0
        self.cleanup_error = None
        self.last_owner = None
        self.action_overlay = None
        self.desktop_check = input_desktop
        self.log('started', environment=self.environment)
        threading.Thread(target=self.watchdog, daemon=True, name='ga-session-watchdog').start()

    def log(self, kind, **values):
        with self.log_lock:
            with (self.directory / 'events.jsonl').open('a', encoding='utf-8') as stream:
                stream.write(json.dumps({'time': time.time(), 'kind': kind, **values}, ensure_ascii=False) + '\n')

    def control_changed(self, event):
        if self.action_overlay:
            self.action_overlay.enable(event['state'] == 'resuming')
        if event['state'] in ('paused', 'stopping') and self.system:
            self.input_gate.transition('blocked')

    def require_owner(self, session):
        if not self.system or session != self.system.id:
            raise RuntimeError('客体会话不持有输入控制权')

    def status(self):
        try:
            desktop, error = input_desktop(), None
        except Exception as problem:
            desktop, error = None, str(problem)
            if self.system:
                self.control.pause(error)
        system = self.system
        backend = system.backend if system else None
        return {**self.environment, 'desktop': desktop, 'desktop_error': error, 'pixel_window_protocol': pixel_window.PROTOCOL,
                'task_id': self.task_id, 'system_session_id': system.id if system else None,
                'paused': not self.control.resume_event.is_set(), 'stopped': False, 'epoch': self.control.epoch,
                'actions': self.actions, 'input_events': backend.input_events if backend else 0,
                'hooks_active': self.monitor is not None, 'input_gate': self.input_gate.snapshot(),
                'owned_inputs': {'keys': sorted(backend.pressed_keys) if backend else [],
                                 'buttons': sorted(backend.pressed_buttons) if backend else []},
                'cleanup_error': self.cleanup_error, 'result_directory': str(self.directory)}

    def image(self, frame_path, frame):
        from PIL import Image, ImageStat
        with Image.open(frame['image']) as picture:
            if max(ImageStat.Stat(picture.convert('RGB').resize((160, 90))).stddev) < .5:
                raise RuntimeError('截图近乎纯色，请核实客体会话，未发送后续输入')
        return {'frame': frame, 'guest_frame_path': str(frame_path),
                'png_base64': base64.b64encode(Path(frame['image']).read_bytes()).decode('ascii')}

    def open(self, session):
        if self.system or self.cleanup_error:
            raise RuntimeError('客体正被占用或上次清理尚未成功')
        input_desktop()
        from action_overlay import ActionOverlay
        self.control = DesktopControl(self.control_changed)
        self.control.pause('准备独立会话')
        self.input_gate = InputGate()
        self.action_overlay = ActionOverlay()
        try:
            self.deadline = time.monotonic() + self.timeout
            self.system = SystemSession(self, session)
            self.monitor = DesktopMonitor(None, self.control, input_gate=self.input_gate)
            self.monitor.__enter__()
            self.monitor.arm(check_focus=False)
            # 与空闲期相比重新读取物理修饰键，避免未观察到的按住输入漏过门禁。
            self.system.backend._released_inputs()
            self.input_gate.transition('agent')
            self.control.resume()
            self.deadline = time.monotonic() + self.timeout
            self.log('session_open', session_id=session)
            return self.system.invoke('system_status', {'session_id': session})
        except BaseException:
            self.cleanup('初始化失败')
            raise

    def cleanup(self, reason, expected_session=None):
        with self.state_lock:
            if expected_session and (not self.system or self.system.id != expected_session):
                return self.status()
            self.control.pause(reason)
        with self.operation_lock:
            if expected_session and (not self.system or self.system.id != expected_session):
                return self.status()
            session = self.system.id if self.system else None
            try:
                if self.system:
                    self.system.backend.release_owned_inputs()
                    self.system.frames.clear()
                if self.monitor:
                    self.monitor.__exit__()
                    if self.monitor.thread.is_alive():
                        raise RuntimeError('输入钩子线程仍未退出')
                    self.monitor = None
                if self.action_overlay:
                    self.action_overlay.close()
                    self.action_overlay = None
                self.system = None
                self.input_gate.transition('human')
                self.last_owner = session or self.last_owner
                self.cleanup_error = None
            except Exception as error:
                self.cleanup_error = str(error)
                raise
            finally:
                self.log('session_cleanup', session_id=session, reason=reason, error=self.cleanup_error)
        return self.status()

    def invoke(self, method, params):
        with observation.collect_timings() as timings:
            result = self._invoke(method, params)
        if isinstance(result, dict):
            result['rpc_timing'] = {key: timings[key] for key in ('duration_s', 'spans')}
        return result

    def _invoke(self, method, params):
        if method in ('capabilities_identity', 'capabilities_query'):
            identity = {key: self.environment[key] for key in ('vm_id', 'service_id', 'runtime_kind', 'model')}
            if method == 'capabilities_identity':
                if params:
                    raise ValueError('只读身份查询不接受参数')
                return {**identity, 'protocol': capabilities.PROTOCOL}
            return {**capabilities.collect(params, target='vm'), **identity}
        if method == 'status':
            return self.status()
        if method=='admin_exec':
            with self.operation_lock:
                if self.system is not None or self.monitor is not None or self.cleanup_error:
                    raise RuntimeError('客体仍有 GUI 任务，暂不能执行管理命令')
                from guest_commands import execute
                result=execute(params.get('script'),params.get('timeout_s',20),params.get('cwd'))
                self.log('admin_command',script=params.get('script'),result=result)
                return result
        if method in ('display_modes','display_set'):
            with self.operation_lock:
                if self.system is not None or self.monitor is not None or self.cleanup_error:
                    raise RuntimeError('虚拟机任务尚未结束，暂不能配置分辨率')
                input_desktop()
                from display_settings import WindowsDisplay
                display=WindowsDisplay()
                if method=='display_modes':
                    return display.info()
                result=display.apply(params.get('width'),params.get('height'))
                self.log('display_changed',**result)
                return result
        session = uuid.UUID(params['session_id']).hex
        if method == 'session_heartbeat':
            with self.state_lock:
                self.require_owner(session)
                self.deadline = time.monotonic() + self.timeout
            return {'alive': True}
        if method == 'system_close':
            if self.system is None:
                return self.status()
            self.require_owner(session)
            # 先使运行中动作到达检查点停止，再等待操作锁。
            return self.cleanup('独立会话结束', session)
        if method == 'session_control':
            self.require_owner(session)
            action = params['action']
            if action in ('pause', 'takeover'):
                self.control.pause('人工' + ('接管' if action == 'takeover' else '暂停'))
            elif action != 'resume':
                raise ValueError('控制命令无效')
            with self.operation_lock:
                self.system.backend.release_owned_inputs()
                self.system.frames.clear()
                if action == 'resume':
                    input_desktop()
                    self.system.backend._released_inputs()
                    self.input_gate.transition('agent')
                    self.control.resume()
                elif action == 'takeover':
                    self.input_gate.transition('human')
                return self.status()
        with self.operation_lock:
            if method == 'system_open':
                return self.open(session)
            self.require_owner(session)
            return self.system.invoke(method, params)

    def watchdog(self):
        while not self.closed.wait(.25):
            if self.system and time.monotonic() >= self.deadline:
                try:
                    with self.state_lock:
                        system = self.system
                        if not system or time.monotonic() < self.deadline:
                            continue
                        # 与心跳在同一把状态锁下决定暂停，暂停后仍需持有操作锁清理。
                        self.control.pause('控制连接心跳超时')
                    self.cleanup('控制连接心跳超时', system.id)
                except Exception as error:
                    self.log('watchdog_cleanup_error', error=str(error))

    def disconnect(self, reason):
        try:
            self.cleanup('宿主机失联：' + reason)
        except Exception as error:
            self.log('disconnect_cleanup_error', error=str(error))

    def close(self):
        self.closed.set()
        self.cleanup('独立执行进程退出')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    args = parser.parse_args()
    config = json.loads(args.config.read_text(encoding='utf-8'))
    root = args.config.resolve().parent
    status_path = root / 'worker_status.json'
    # 与旧执行器不同的进程单例名称；互斥桌面通过宿主机 VM 锁协调。
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, w.BOOL, w.LPCWSTR]
    kernel.CreateMutexW.restype = w.HANDLE
    kernel.CloseHandle.argtypes = [w.HANDLE]
    handle = kernel.CreateMutexW(None, False, 'Local\\GAWindowsMCP_' + str(uuid.UUID(config['service_id'])))
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    if ctypes.get_last_error() == 183:
        kernel.CloseHandle(handle)
        return
    guest = None
    try:
        guest = Guest(config)
        while not guest.closed.is_set():
            atomic_json(status_path, {'state': 'waiting_host', **guest.status()})
            stream = hv_socket()
            try:
                stream.connect((socket.HV_GUID_PARENT, config['service_id']))
            except OSError:
                stream.close()
                guest.closed.wait(1)
                continue
            peer = Peer(stream, guest.invoke, guest.disconnect)
            atomic_json(status_path, {'state': 'connected', **guest.status()})
            peer.closed.wait()
            guest.closed.wait(.5)
    except Exception as error:
        atomic_json(status_path, {'state': 'error', 'error': str(error), 'process': facts()})
        raise
    finally:
        if guest:
            guest.close()
        kernel.CloseHandle(handle)


if __name__ == '__main__':
    main()
