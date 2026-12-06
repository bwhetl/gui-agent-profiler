"""独立 VM 控制器：仅 Hyper-V RPC、占用与记录，不导入宿主机桌面输入。"""
import argparse
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
import socket
import sys
from pathlib import Path
import threading
import time
from urllib.parse import urlsplit
import uuid

from background_runtime import facts
from record_storage import atomic_json
from runtime_config import RUNTIME_KIND, VERSION, validate_config
from vm_lease import VmLease, VmBusy
from vm_transport import Peer, RemoteError, hv_socket
import capabilities
import pixel_window

METHODS = {'system_open', 'system_status', 'system_observe', 'system_windows', 'system_window',
           'system_act', 'system_close'}


class Controller:
    def __init__(self, config, directory):
        self.config = validate_config(config)
        self.directory = Path(directory).resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.peer = None
        self.session = None
        self.deadline = 0
        self.guard = threading.RLock()
        self.rpc_lock = threading.RLock()
        self.done = threading.Event()
        self.lease = VmLease(config['lease_root'], config['vm_id'])
        self.process = facts()
        self.error = None
        self.listening = False
        self.channel_phase = 'starting'
        self.channel_error = None

    def event(self, kind, **values):
        with self.guard:
            with (self.directory / 'events.jsonl').open('a', encoding='utf-8') as stream:
                stream.write(json.dumps({'time': time.time(), 'kind': kind, **values}, ensure_ascii=False) + '\n')

    def connected(self):
        return self.peer is not None and not self.peer.closed.is_set()

    def guest_rpc(self, method, params=None, timeout=30):
        peer = self.peer
        if peer is None or peer.closed.is_set():
            raise ConnectionError('独立客体执行器未连接；不会改用旧服务')
        return peer.request(method, params or {}, timeout=timeout)

    @staticmethod
    def clean(guest):
        inputs = guest.get('owned_inputs', {})
        return (guest.get('system_session_id') is None and guest.get('paused') is True
                and guest.get('hooks_active') is False and not inputs.get('keys') and not inputs.get('buttons'))

    def status(self):
        guest = None
        problem = self.error or self.channel_error
        if self.connected():
            try:
                guest = self.guest_rpc('status', timeout=4)
                if (guest.get('vm_id') != self.config['vm_id'] or guest.get('runtime_kind') != RUNTIME_KIND
                        or guest.get('service_id') != self.config['service_id']):
                    raise RuntimeError('客体身份不符')
            except Exception as error:
                problem = str(error)
        result = {'version': VERSION, 'runtime_kind': RUNTIME_KIND, 'pixel_window_protocol': pixel_window.PROTOCOL, 'vm_id': self.config['vm_id'],
                  'service_id': self.config['service_id'], 'connected': self.connected(),
                  'hvsock_listening': self.listening, 'guest': guest, 'guest_error': problem,
                  'channel_phase':self.channel_phase,'channel_error':self.channel_error,
                  'session_id': self.session, 'lease': self.lease.snapshot(), 'process': self.process,
                  'source_root': str(Path(__file__).resolve().parents[2]),
                  'host_input_injection': False, 'time': time.time()}
        atomic_json(self.directory / 'controller.json', result)
        return result

    def store_frame(self, result, session):
        if 'png_base64' not in result:
            return result
        result = dict(result)
        raw = base64.b64decode(result.pop('png_base64'), validate=True)
        frame = dict(result['frame'])
        if hashlib.sha256(raw).hexdigest() != frame['sha256']:
            raise ValueError('独立客体截图哈希不符')
        folder = self.directory / 'sessions' / uuid.UUID(session).hex / 'frames' / uuid.UUID(frame['frame_id']).hex
        folder.mkdir(parents=True, exist_ok=False)
        image = folder / 'screenshot.png'
        image.write_bytes(raw)
        frame.update(guest_image=frame['image'], image=str(image), vm_id=self.config['vm_id'], session_id=session)
        atomic_json(folder / 'frame.json', frame)
        result.update(frame=frame, frame_path=str(folder / 'frame.json'))
        history = pixel_window.take_history(result, image) if 'pixel_observation' in result or 'history_png_base64' in result else None
        atomic_json(folder / 'result.json', result)
        if history is not None:
            result['history_png_base64'] = history['data']
        return result

    def require_owner(self, session):
        if not self.session or session != self.session or self.lease.stream is None:
            raise VmBusy('会话未持有虚拟机；不能操作或控制其他会话')

    def open(self, session):
        session = uuid.UUID(session).hex
        with self.guard:
            if self.session:
                raise VmBusy('独立控制器已有会话占用虚拟机')
            self.lease.acquire(session)
            self.session = session
            self.deadline = time.monotonic() + self.config['session_timeout_s']
        try:
            guest = self.guest_rpc('status', timeout=4)
            if not self.clean(guest):
                raise VmBusy('客体仍在清理上一次会话；本次未发送输入')
            result = self.guest_rpc('system_open', {'session_id': session}, timeout=10)
            self.event('session_open', session_id=session)
            return result
        except Exception:
            # 可能已经打开的会话只通过明确清理回执释放，超时不推定失败。
            self.close(session)
            raise

    def close(self, session):
        with self.guard:
            self.require_owner(session)
        try:
            result = self.guest_rpc('system_close', {'session_id': session}, timeout=10)
            if not self.clean(result):
                raise RuntimeError('客体尚未确认按键与输入钩子已释放')
        except Exception as error:
            # 保留共享锁，等待重连/看门狗确认清理；不让下一方接手未知桌面。
            self.error = '清理未确认：' + str(error)
            self.deadline = 0
            raise
        with self.guard:
            if self.session not in (None, session):
                raise VmBusy('清理回执已过期；不会释放新会话的锁')
            if self.session == session:
                self.session = None
                self.lease.release()
                self.error = None
        self.event('session_closed', session_id=session)
        return result

    def heartbeat(self, session):
        with self.guard:
            self.require_owner(session)
        result = self.guest_rpc('session_heartbeat', {'session_id': session}, timeout=4)
        with self.guard:
            self.require_owner(session)
            self.deadline = time.monotonic() + self.config['session_timeout_s']
        return result

    def rpc(self, method, params):
        if method not in METHODS:
            raise ValueError('独立控制器不提供此方法')
        session = uuid.UUID(params['session_id']).hex
        # 结束和暂停一样需要先中断动作，不能等待当前动作占着的串行 RPC 锁。
        if method == 'system_close':
            return self.close(session)
        with self.rpc_lock:
            if method == 'system_open':
                return self.open(session)
            with self.guard:
                self.require_owner(session)
            self.heartbeat(session)
            value = self.guest_rpc(method, params, timeout=45)
            return self.store_frame(value, session)

    def display(self, data):
        action=data.get('action')
        if action not in ('list','set'):
            raise ValueError('显示配置命令无效')
        with self.rpc_lock:
            lease=VmLease(self.config['lease_root'],self.config['vm_id'])
            with self.guard:
                if self.session:
                    raise VmBusy('请先结束占用虚拟机的任务，再调整桌面分辨率')
                lease.acquire('display-'+uuid.uuid4().hex)
            try:
                guest=self.guest_rpc('status',timeout=4)
                if not self.clean(guest):
                    raise VmBusy('客体尚未释放输入，暂不能配置分辨率')
                if action=='list':
                    return self.guest_rpc('display_modes',timeout=6)
                if type(data.get('width')) is not int or type(data.get('height')) is not int:
                    raise ValueError('分辨率必须是整数')
                result=self.guest_rpc('display_set',{'width':data['width'],'height':data['height']},timeout=20)
                self.event('display_changed',**result)
                return result
            finally:
                lease.release()

    def execute(self,data):
        with self.rpc_lock:
            lease=VmLease(self.config['lease_root'],self.config['vm_id'])
            with self.guard:
                if self.session:raise VmBusy('请先交还 GUI 控制权，再执行管理命令')
                lease.acquire('admin-command-'+uuid.uuid4().hex)
            try:
                guest=self.guest_rpc('status',timeout=4)
                if not self.clean(guest):raise VmBusy('客体仍持有 GUI 输入，暂不能执行管理命令')
                if guest.get('administrator') is not True:raise PermissionError('客体执行器尚未以管理员身份启动')
                result=self.guest_rpc('admin_exec',data,timeout=40)
                self.event('admin_command',script=data.get('script'),result=result)
                return result
            finally:lease.release()

    def capabilities(self, data):
        request = capabilities.validate_request(data)
        # 不调用 guest.status()/system_open，也不触碰已有会话、输入门禁或 VM 占用。
        with self.rpc_lock:
            try:
                identity = self.guest_rpc('capabilities_identity', timeout=4)
            except RemoteError as error:
                # 已有旧 Guest 将未知方法送入 session 分派并明确拒绝；其他错误不可冒充旧协议。
                if error.remote_type != 'KeyError' or error.remote_message != "'session_id'":
                    raise
                return {**capabilities.unsupported(), 'vm_id': self.config['vm_id'],
                    'service_id': self.config['service_id'], 'runtime_kind': RUNTIME_KIND,
                    'identity_verified': False}
            self.capabilities_identity(identity)
            if identity.get('protocol') != capabilities.PROTOCOL:
                return {**capabilities.unsupported(), 'vm_id': self.config['vm_id'],
                    'service_id': self.config['service_id'], 'runtime_kind': RUNTIME_KIND,
                    'identity_verified': True}
            result = self.guest_rpc('capabilities_query', request, timeout=10)
            self.capabilities_identity(result)
            if (result.get('protocol') != capabilities.PROTOCOL or result.get('target') != 'vm'
                    or result.get('status') != 'ok'):
                raise ValueError('客体能力查询协议不符')
            return {**result, 'identity_verified': True}

    def capabilities_identity(self, value):
        if (not isinstance(value, dict) or value.get('vm_id') != self.config['vm_id']
                or value.get('service_id') != self.config['service_id']
                or value.get('runtime_kind') != RUNTIME_KIND or value.get('model') != 'Virtual Machine'):
            raise ValueError('客体能力查询身份不符，未切换目标')

    def control(self, session, action):
        if action not in ('pause', 'resume', 'takeover'):
            raise ValueError('控制命令无效')
        with self.guard:
            self.require_owner(session)
        return self.guest_rpc('session_control', {'session_id': session, 'action': action}, timeout=12)

    def watchdog(self):
        while not self.done.wait(.5):
            with self.guard:
                session, expired = self.session, self.session is not None and time.monotonic() >= self.deadline
            if not expired or not self.connected():
                continue
            try:
                guest = self.guest_rpc('status', timeout=3)
                with self.guard:
                    if self.session != session or time.monotonic() < self.deadline:
                        continue
                if self.clean(guest):
                    with self.guard:
                        if self.session == session:
                            self.session = None
                            self.lease.release()
                            self.error = None
                    self.event('expired_session_clean', session_id=session)
                else:
                    self.close(session)
            except Exception as error:
                self.error = str(error)

    def accept(self):
        """重建失效监听和连接；既有 RPC 失败由调用方处理，不重放动作。"""
        delay=0.5
        while not self.done.is_set():
            listener=None
            try:
                self.channel_phase='binding'
                listener=hv_socket()
                listener.bind((self.config['vm_id'],self.config['service_id']))
                listener.listen(1);listener.settimeout(1)
                self.listening=True;self.channel_error=None;self.channel_phase='waiting_guest';delay=.5
                self.event('listening',vm_id=self.config['vm_id'],service_id=self.config['service_id'])
                while not self.done.is_set():
                    try:stream,address=listener.accept()
                    except socket.timeout:continue
                    if str(uuid.UUID(address[0]))!=self.config['vm_id']:
                        stream.close();continue
                    stream.settimeout(None)
                    peer=Peer(stream,lambda *_: (_ for _ in ()).throw(ValueError('不提供反向操作')),
                              lambda reason:self.event('guest_disconnected',reason=reason))
                    self.peer=peer;self.channel_error=None;self.channel_phase='connected'
                    self.event('guest_connected')
                    while not peer.closed.wait(.5):
                        if self.done.is_set():peer.close('controller stopping');break
                    if self.peer is peer:self.peer=None
                    self.channel_phase='waiting_guest'
            except Exception as error:
                self.channel_error=str(error)
                transient=isinstance(error,OSError) and getattr(error,'winerror',None) in (10004,10049,10050,10051,10052,10053,10054,10060,10064,10065)
                self.channel_phase='retrying' if transient else 'failed'
                self.event('listener_error',error=str(error),retrying=transient)
                if not transient:return
            finally:
                self.listening=False
                if listener is not None:listener.close()
            if self.done.wait(delay):break
            delay=min(delay*2,5)


def handler(controller):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reply(self, value, status=200):
            raw = json.dumps(value, ensure_ascii=False).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(raw)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(raw)

        def authorized(self):
            expected = 'Bearer ' + controller.config['controller_token']
            return not self.headers.get('Origin') and hmac.compare_digest(self.headers.get('Authorization', ''), expected)

        def do_GET(self):
            if not self.authorized():
                return self.reply({'error': '独立控制器认证失败'}, 403)
            try:
                if self.path != '/api/status':
                    return self.reply({'error': '路径无效'}, 404)
                self.reply(controller.status())
            except Exception as error:
                self.reply({'error': str(error)}, 409)

        def do_POST(self):
            if not self.authorized():
                return self.reply({'error': '独立控制器认证失败'}, 403)
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 < size <= 128 * 1024:
                    raise ValueError('请求体大小无效')
                data = json.loads(self.rfile.read(size))
                if self.path == '/api/rpc':
                    result = controller.rpc(data['method'], data.get('params', {}))
                elif self.path == '/api/control':
                    result = controller.control(data['session_id'], data['action'])
                elif self.path == '/api/heartbeat':
                    result = controller.heartbeat(data['session_id'])
                elif self.path == '/api/display':
                    result = controller.display(data)
                elif self.path == '/api/exec':
                    result = controller.execute(data)
                elif self.path == '/api/capabilities':
                    result = controller.capabilities(data)
                else:
                    return self.reply({'error': '路径无效'}, 404)
                self.reply(result)
            except Exception as error:
                self.reply({'error': str(error)}, 409)
    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--background-logs',action='store_true')
    args = parser.parse_args()
    if args.background_logs:
        args.output.mkdir(parents=True,exist_ok=True)
        sys.stdout=(args.output/'stdout.log').open('a',encoding='utf-8',buffering=1)
        sys.stderr=(args.output/'stderr.log').open('a',encoding='utf-8',buffering=1)
    config = validate_config(json.loads(args.config.read_text(encoding='utf-8')))
    controller = Controller(config, args.output)
    threading.Thread(target=controller.accept, daemon=True).start()
    threading.Thread(target=controller.watchdog, daemon=True).start()
    server = ThreadingHTTPServer(('127.0.0.1', urlsplit(config['controller_url']).port), handler(controller))
    server.daemon_threads = True
    try:
        server.serve_forever()
    finally:
        controller.done.set()
        if controller.session:
            controller.close(controller.session)


if __name__ == '__main__':
    main()
