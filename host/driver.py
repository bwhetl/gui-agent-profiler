"""Windows 本机前台执行器：显式目标、用户确认、独占门禁、Esc 接管。"""
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import sys
import threading
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'runtime/app'))
from desktop_backend import DesktopControl, DesktopMonitor, DesktopStopped, apis, initialize_dpi
from system_desktop import SystemSession, SystemDesktopBackend
from vm_lease import VmLease
from record_storage import atomic_json
from action_schema import validate_act_arguments
from mcp_image import encode_frame, compact_result
from frame_inspection import FrameInspection
import pixel_window
import capabilities
import application_reference
from .gate import HostInputGate
from .ui import HostUI


def interactive_session():
    import ctypes as c
    from ctypes import wintypes as w
    kernel = c.WinDLL('kernel32', use_last_error=True)
    session = w.DWORD()
    if not kernel.ProcessIdToSessionId(os.getpid(), c.byref(session)) or session.value == 0:
        raise RuntimeError('本机执行器必须运行在当前用户的交互会话，不能使用会话0')
    return session.value


def desktop_check():
    import ctypes as c
    from ctypes import wintypes as w
    from vm_session import session_details
    value = session_details(interactive_session())
    if value['lock_state'] != 'unlocked' or value['connect_state'] != 'active':
        raise RuntimeError('本机桌面已锁定或断开，已停止控制')
    user = c.WinDLL('user32', use_last_error=True)
    user.OpenInputDesktop.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    user.OpenInputDesktop.restype = w.HANDLE
    user.CloseDesktop.argtypes = [w.HANDLE]
    user.GetUserObjectInformationW.argtypes = [w.HANDLE, c.c_int, c.c_void_p, w.DWORD, c.POINTER(w.DWORD)]
    handle = user.OpenInputDesktop(0, False, 1)
    if not handle:
        raise RuntimeError('无法访问本机交互桌面，可能处于安全桌面')
    try:
        name, needed = c.create_unicode_buffer(256), w.DWORD()
        if not user.GetUserObjectInformationW(handle, 2, name, c.sizeof(name), c.byref(needed)) or name.value.casefold() != 'default':
            raise RuntimeError('本机进入安全桌面，已停止控制')
    finally:
        user.CloseDesktop(handle)


class HostSession(SystemSession):
    def __init__(self, owner, identifier):
        self.guest, self.id = owner, identifier
        # 输入和紧急释放共享锁，避免接管后仍有新的 SendInput 批次。
        self.backend = HostBackend(owner.control, owner.directory / 'system_frames', owner.action_overlay, owner.desktop_check)
        self.frames = {}; self.last_frame_id = None; self.known_windows = {}


class HostBackend(SystemDesktopBackend):
    def __init__(self, *args):
        super().__init__(*args)
        self.input_lock = threading.RLock()

    def _send(self, events, epoch):
        with self.input_lock:
            return super()._send(events, epoch)

    def release_owned_inputs(self):
        with self.input_lock:
            return super().release_owned_inputs()


class HostDriver:
    def __init__(self, config_path):
        initialize_dpi()
        value = json.loads(Path(config_path).read_text(encoding='utf-8'))
        if value.get('target') != 'host' or value.get('runtime_kind') != 'ga-windows-host':
            raise ValueError('本机后端只接受显式 target=host 的专用配置')
        self.timeout = value.get('idle_timeout_s', 180)
        if type(self.timeout) not in (int, float) or not 30 <= self.timeout <= 600:
            raise ValueError('本机空闲超时必须为30～600秒')
        root = Path(value['records_root'])
        if not root.is_absolute():
            raise ValueError('记录目录必须为绝对路径')
        self.session_number = interactive_session()
        lock_root = Path(os.environ['LOCALAPPDATA']) / 'GA-Windows-MCP/host_leases'
        self.lease = VmLease(lock_root, str(uuid.uuid5(uuid.NAMESPACE_URL, 'ga-host-session:' + str(self.session_number))))
        self.id = uuid.uuid4().hex
        self.directory = root / (datetime.now().strftime('%Y%m%d_%H%M%S') + '_' + self.id[:8])
        self.directory.mkdir(parents=True)
        self.inspection = FrameInspection(self.directory)
        self.record = {'runtime_kind': 'ga-windows-host', 'target': 'host', 'session_id': self.id,
            'host_input_injection': True, 'model_requests': 0, 'started_unix': time.time(), 'status': 'created', 'steps': []}
        self.record_lock, self.operation_lock = threading.RLock(), threading.RLock()
        self.lifecycle_lock = threading.RLock()
        self.system = self.monitor = self.action_overlay = self.input_gate = self.control = None
        self.opened = False
        self.last_use = time.monotonic()
        self.cancelled_reason = None
        self.closed = threading.Event()
        self.actions = 0
        self.cleanup_error = None
        import psutil
        self.parent = psutil.Process(os.getppid())
        self.save()
        self.watch_thread = threading.Thread(target=self.watch, name='ga-host-safety', daemon=True)
        self.watch_thread.start()

    def save(self):
        with self.record_lock:
            atomic_json(self.directory / 'session.json', self.record)

    def log(self, kind, **data):
        # 操作回执包含在工具步骤中；安全事件单独留档。
        with (self.directory / 'events.jsonl').open('a', encoding='utf-8') as stream:
            stream.write(json.dumps({'time': time.time(), 'kind': kind, **data}, ensure_ascii=False) + '\n')

    def desktop_check(self):
        if self.cancelled_reason:
            raise DesktopStopped(self.cancelled_reason)
        return desktop_check()

    def open(self):
        if self.opened:
            return
        if self.cancelled_reason:
            # 接管后不得由下一次动作偷偷重新弹窗夺回控制；需要显式 resume。
            raise DesktopStopped(self.cancelled_reason + '；如要重新开始，请显式调用 ga_control(resume)，并由用户再次确认')
        if self.cleanup_error:
            raise RuntimeError('上次本机输入释放尚未确认，拒绝开始新控制：' + self.cleanup_error)
        self.lease.acquire(self.id)
        try:
            self.desktop_check()
            self.action_overlay = HostUI()
            self.record['status'] = 'awaiting_consent'; self.save()
            if not self.action_overlay.confirm():
                self.cancelled_reason = '用户取消或本机控制确认超时'
                raise DesktopStopped(self.cancelled_reason)
            self.desktop_check()
            self.control = DesktopControl()
            self.system = HostSession(self, self.id)
            self.system.backend._released_inputs()
            self.input_gate = HostInputGate(self.cancel)
            self.monitor = DesktopMonitor(None, self.control, input_gate=self.input_gate)
            self.monitor.__enter__()
            self.monitor.arm(check_focus=False)
            self.system.backend._released_inputs()
            self.action_overlay.show()
            self.input_gate.transition('agent')
            self.opened = True
            self.last_use = time.monotonic()
            self.record['status'] = 'running'; self.save()
            self.log('host_control_acquired', consent=True, hold_esc_s=1.2)
        except BaseException:
            self.cleanup()
            raise

    def cancel(self, reason):
        with self.lifecycle_lock:
            if self.cancelled_reason:
                return
            self.cancelled_reason = reason
            if self.control:
                self.control.stop(reason)
            if self.system:
                try: self.system.backend.release_owned_inputs()
                except Exception as error: self.log('release_error', error=str(error))
            if self.input_gate:
                self.input_gate.transition('human')
            if not self.opened and self.action_overlay:
                self.action_overlay.close()
            elif self.action_overlay:
                try: self.action_overlay.hide()
                except Exception as error: self.log('hud_hide_error', error=str(error))
            self.log('human_takeover', reason=reason)
        # 不等正在执行的动作：先停止输入并恢复人工通道，再由安全线程做清理。

    def cleanup(self):
        errors = []
        with self.lifecycle_lock:
            if self.control:
                self.control.stop(self.cancelled_reason or '本机会话结束')
            if self.system:
                try: self.system.backend.release_owned_inputs()
                except Exception as error: errors.append(str(error))
            if self.input_gate:
                self.input_gate.transition('human')
            if self.monitor:
                self.monitor.__exit__(None, None, None)
                self.monitor = None
            if self.action_overlay:
                self.action_overlay.close()
                self.action_overlay = None
            self.opened = False
            if errors:
                # 保留未释放输入及占用，等待显式 close/resume 重试清理。
                self.cleanup_error = '; '.join(errors)
            else:
                self.cleanup_error = None
                self.system = None
                self.lease.release()
            self.record['status'] = 'paused' if self.cancelled_reason else 'closed'
            self.record['finished_unix'] = time.time()
            self.save()
        if errors:
            raise RuntimeError('本机输入释放异常：' + '; '.join(errors))

    def watch(self):
        while not self.closed.wait(.025):
            try:
                if not self.parent.is_running():
                    self.cancel('MCP 父进程退出，已交还用户')
                gate = self.input_gate
                if self.opened and gate:
                    gate.poll()
                    if time.monotonic() - self.last_use > self.timeout:
                        self.cancel('本机控制空闲超时，已交还用户')
                    if self.monitor and self.monitor.error:
                        self.cancel('本机输入钩子异常，已交还用户')
                    if not self.action_overlay or not self.action_overlay.thread.is_alive():
                        self.cancel('本机提示层退出，已交还用户')
                if self.opened and not self.cancelled_reason:
                    # 安全桌面/锁屏检测不在每个hook回调中执行。
                    now = time.monotonic()
                    if now - getattr(self, '_desktop_checked', 0) > .3:
                        self._desktop_checked = now
                        try: desktop_check()
                        except Exception as error: self.cancel(str(error))
                if self.cancelled_reason and self.opened and self.operation_lock.acquire(False):
                    try: self.cleanup()
                    finally: self.operation_lock.release()
            except Exception as error:
                if self.control: self.control.stop('本机安全监控异常')
                if self.input_gate: self.input_gate.transition('human')
                self.log('safety_error', error=str(error))

    def image(self, path, frame):
        frame = dict(frame)
        frame.update(scope='host_desktop', target='host', host_input_injection=True)
        return {'frame': frame, 'frame_path': str(path)}

    def result(self, value, original=False):
        blocks = []
        if 'frame' in value:
            frame = value['frame']
            image = Path(frame['image'])
            raw = image.read_bytes()
            if hashlib.sha256(raw).hexdigest() != frame['sha256']:
                raise RuntimeError('本机截图哈希不符')
            target = self.directory / 'frames' / frame['frame_id']
            target.mkdir(parents=True, exist_ok=True)
            (target / 'screenshot.png').write_bytes(raw)
            frame['image'] = str(target / 'screenshot.png')
            metadata, block = encode_frame(raw, original, target / 'preview.jpg')
            blocks.append(block)
            value['frame'] = {k: frame[k] for k in ('frame_id', 'image', 'size', 'monitor', 'capture_origin', 'window', 'captured_unix', 'scope', 'target')}
            value['frame'].update(**metadata,
                                  source_png_sha256=frame['sha256'],
                                  source_png_verification='driver_file_sha256_match',
                                  coordinate_system='回传整图像素')
            if block['mimeType'] == 'image/jpeg':
                value['frame']['image'] = str(target / 'preview.jpg')
            value.pop('frame_path', None)
            if 'pixel_observation' in value:
                history = pixel_window.take_history(value, Path(frame['image']))
                if history:
                    blocks.insert(0, history)
                value['pixel_observation']['driver_images_prepared_unix'] = time.time()
        blocks.insert(0, {'type': 'text', 'text': json.dumps(compact_result(value), ensure_ascii=False)})
        return {'content': blocks, 'isError': bool(value.get('error'))}

    def invoke(self, name, arguments):
        if name == 'ga_recall':
            return application_reference.invoke(arguments, self.record['steps'], self.save)
        if name == 'ga_act':
            try:
                validate_act_arguments(arguments)
            except ValueError as error:
                self.record['steps'].append({'tool': name, 'arguments': arguments, 'error': str(error), 'time': time.time()})
                self.save()
                raise
        if name == 'ga_control' and arguments.get('action') in ('takeover', 'pause', 'close'):
            self.cancel('用户或调用方交还本机控制')
        with self.operation_lock:
            if name == 'ga_capabilities':
                return capabilities.invoke(arguments, self.record['steps'], self.save,
                    lambda request: capabilities.collect(request, target='host'))
            if name == 'ga_inspect':
                return self.inspection.invoke(arguments, self.record['steps'], self.save)
            began = time.perf_counter()
            try:
                if name == 'ga_act':
                    if ('evidence_window' in arguments and
                            (not self.opened or self.cancelled_reason or self.system is None
                             or arguments['frame_id'] != self.system.last_frame_id)):
                        raise pixel_window.EvidencePreflightError('取证窗需要本次控制最近的可操作整图；未发送输入')
                    try:
                        mapped = self.inspection.action_arguments(arguments)
                        if 'evidence_window' in mapped:
                            pixel_window.region(self.system.frames[mapped['frame_id']], mapped['evidence_window'])
                    except ValueError as error:
                        raise pixel_window.EvidencePreflightError(str(error)) from error
                self.last_use = time.monotonic()
                if name == 'ga_status':
                    monitors = SystemDesktopBackend.monitors(None)
                    value = {'target': 'host', 'runtime_kind': 'ga-windows-host', 'host_input_injection': True,
                        'monitors': monitors,
                        'session_open': self.opened, 'windows_session_id': self.session_number,
                        'lease': self.lease.snapshot(), 'input': self.input_gate.snapshot() if self.input_gate else {'owner': 'human'},
                        'cancelled_reason': self.cancelled_reason, 'consent_required': not self.opened,
                        'cleanup_error': self.cleanup_error,
                        'takeover': '长按 Esc 1.2 秒', 'record_directory': str(self.directory)}
                elif name == 'ga_control':
                    action = arguments['action']
                    if action == 'resume':
                        if not self.opened:
                            self.cleanup(); self.cancelled_reason = None; self.open()
                        value = {'resumed': self.opened, 'observe_required': True, 'target': 'host'}
                    else:
                        self.cleanup()
                        if action == 'close':
                            self.record['status'] = 'closed'; self.save()
                        value = {'closed': action == 'close', 'paused': action != 'close', 'input_owner': 'human', 'target': 'host'}
                else:
                    self.open()
                    params = {'session_id': self.id, 'epoch': self.control.epoch, **(mapped if name == 'ga_act' else arguments), 'coordinate_space': 'source_px'}
                    methods = {'ga_observe': 'system_observe', 'ga_windows': 'system_windows',
                               'ga_window': 'system_window', 'ga_act': 'system_act'}
                    value = self.system.invoke(methods[name], params)
                source_frame = value.get('frame')
                result = self.result(value, original=name=='ga_observe' and arguments.get('original',False))
                self.record['steps'].append({'tool': name, 'arguments': arguments, 'result': value,
                    **({'source_actions': mapped['actions']} if name == 'ga_act' else {}),
                    'time': time.time(), 'elapsed_s': time.perf_counter() - began})
                self.save()
                if source_frame:
                    self.inspection.remember(source_frame, value['frame']['image_size'])
                return result
            except Exception as error:
                self.record['steps'].append({'tool': name, 'arguments': arguments, 'error': str(error), 'time': time.time()})
                self.save()
                if name not in ('ga_status', 'ga_control') and not isinstance(error, pixel_window.EvidencePreflightError):
                    self.cancel('执行异常：' + str(error))
                    self.cleanup()
                raise

    def dispose(self):
        self.cancel('MCP 客户端断开')
        self.closed.set()
        with self.operation_lock:
            self.cleanup()
            self.record['status'] = 'closed'; self.save()
        self.watch_thread.join(2)
