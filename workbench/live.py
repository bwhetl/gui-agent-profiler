"""固定 VNC 目标的只读观看网关；VNC 服务端另行禁止输入。"""
import argparse
from collections import deque
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import secrets
import socket
import struct
import subprocess
import threading
import time
from urllib.parse import urlsplit, parse_qs, unquote

from websockets.sync.server import serve


def refresh_viewer_gateway():
    """由客体 SYSTEM 直播服务维护自己的宿主机访问规则，适应 Default Switch 换网段。"""
    script=r"""
$ErrorActionPreference='Stop'
$rule=Get-NetFirewallRule -Name GAWindowsMCP-VNC-HostViewer -ErrorAction SilentlyContinue
if($rule){
 $routes=@(Get-NetRoute -AddressFamily IPv4 -DestinationPrefix '0.0.0.0/0'|Where-Object{$_.NextHop -ne '0.0.0.0'}|Sort-Object RouteMetric)
 if($routes.Count -lt 1){throw '客体默认网关尚未就绪'}
 $gateway=$routes[0].NextHop
 $filter=$rule|Get-NetFirewallAddressFilter
 if(@($filter.RemoteAddress).Count -ne 1 -or $filter.RemoteAddress[0] -ne $gateway){
  $filter|Set-NetFirewallAddressFilter -RemoteAddress $gateway|Out-Null
 }
}
"""
    result=subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-Command',script],
        capture_output=True,timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:raise RuntimeError('客体宿主机访问规则更新失败')


class CaptureAnchor:
    """只完成 RFB 认证，保持采集会话；不请求画面、不发送输入。仅用于客体。"""
    def __init__(self, config):
        self.config=config
        self.socket=None
        self.connected=threading.Event()
        self.reader=None

    def start(self):
        from Crypto.Cipher import DES
        c=self.config
        if c['vnc_host']!='127.0.0.1':
            raise ValueError('采集保活连接只允许客体回环地址')
        connection=socket.create_connection(('127.0.0.1',c['vnc_port']),timeout=5)
        def read(count):
            data=b''
            while len(data)<count:
                chunk=connection.recv(count-len(data))
                if not chunk:raise ConnectionError('客体采集连接已关闭')
                data+=chunk
            return data
        try:
            if read(12)!=b'RFB 003.008\n':raise ValueError('客体 VNC 协议与部署配置不符')
            connection.sendall(b'RFB 003.008\n')
            count=read(1)[0]
            if not count or 2 not in read(count):raise ValueError('客体未启用 VNC 认证')
            connection.sendall(b'\x02')
            challenge=read(16)
            password=c['view_password'].encode('ascii')[:8].ljust(8,b'\0')
            key=bytes(int(f'{b:08b}'[::-1],2) for b in password)
            connection.sendall(DES.new(key,DES.MODE_ECB).encrypt(challenge))
            if read(4)!=b'\0\0\0\0':raise ValueError('客体只读采集认证失败')
            connection.sendall(b'\x01')  # 与实际观看端共享。
            header=read(24)
            length=struct.unpack('!I',header[20:24])[0]
            if length>4096:raise ValueError('客体名称过长')
            read(length)
            connection.settimeout(None)
            self.socket=connection
            self.connected.set()
            def drain():
                try:
                    while connection.recv(65536):
                        pass  # 丢弃服务端通知，不同步剪贴板，不回应输入。
                except OSError:
                    pass
                finally:
                    self.connected.clear()
            self.reader=threading.Thread(target=drain,daemon=True)
            self.reader.start()
        except Exception:
            connection.close()
            raise

    def stop(self):
        self.connected.clear()
        if self.socket:
            try:
                self.socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self.socket.close()
            self.socket=None
        if self.reader:
            self.reader.join(1)

    def alive(self):
        return self.connected.is_set()


class LiveHub:
    def __init__(self, config):
        self.config = config
        self.tickets = {}
        self.lock = threading.Lock()
        self.server = None
        self.connections = 0
        self.events = deque(maxlen=12)

    def ticket(self, ip):
        with self.lock:
            now = time.monotonic()
            self.tickets = {k:v for k,v in self.tickets.items() if v[0] > now}
            if len(self.tickets) >= 64:
                raise ValueError('连接请求过多')
            token = secrets.token_urlsafe(32)
            self.tickets[token] = (now + 15, ip)
        return token

    def info(self):
        with self.lock:
            recent=list(self.events)
        return {'name': self.config['name'], 'ws_port': self.config['ws_port'],
                'password': self.config['view_password'], 'read_only': True,
                'recent_connections':recent}

    def authorize(self, connection, request):
        parsed = urlsplit(request.path)
        token = parse_qs(parsed.query).get('ticket', [''])[0]
        ip = connection.remote_address[0]
        if (parsed.path != '/live' or ip not in self.config['allowed_clients']
                or request.headers.get('Origin') not in self.config['origins']):
            return connection.respond(HTTPStatus.FORBIDDEN, '访问来源不符')
        with self.lock:
            ticket = self.tickets.pop(token, None)
        if not ticket or ticket[0] < time.monotonic() or ticket[1] != ip:
            return connection.respond(HTTPStatus.UNAUTHORIZED, '连接凭据已失效')

    def bridge(self, ws):
        from websockets.exceptions import ConnectionClosed
        try:
            target = socket.create_connection((self.config['vnc_host'], self.config['vnc_port']), timeout=5)
        except OSError:
            ws.close(1011, '虚拟机直播服务未连接')
            return
        target.settimeout(None)
        trace={'started':time.time(),'from_vnc':0,'to_vnc':0,'end':'client_closed'}
        with self.lock:
            self.connections += 1

        def receive():
            try:
                while data := target.recv(65536):
                    trace['from_vnc'] += len(data)
                    ws.send(data)
                trace['end']='vnc_eof'
            except (OSError, ConnectionClosed) as error:
                trace['receiver_error']=type(error).__name__
            finally:
                ws.close()

        worker = threading.Thread(target=receive, daemon=True)
        worker.start()
        try:
            for message in ws:
                if not isinstance(message, bytes):
                    ws.close(1003, '仅接受 RFB 二进制消息')
                    break
                target.sendall(message)
                trace['to_vnc'] += len(message)
        except (OSError, ConnectionClosed) as error:
            trace['sender_error']=type(error).__name__
        finally:
            try:
                target.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            target.close()
            worker.join(2)
            with self.lock:
                self.connections -= 1
                trace['elapsed_s']=round(time.time()-trace['started'],3)
                self.events.append(trace)

    def start(self):
        self.server = serve(self.bridge, self.config['bind'], self.config['ws_port'],
                            origins=self.config['origins'], process_request=self.authorize,
                            compression=None, max_size=1024*1024, ping_interval=20)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        if self.server:
            self.server.shutdown()


def static_asset(root, path):
    """仅开放直播静态资源，无目录列表与任意文件读取。"""
    path = unquote(urlsplit(path).path)
    name = {'/':'live.html', '/live.html':'live.html', '/live.js':'live.js', '/live.css':'live.css', '/live-recorder.js':'live-recorder.js'}.get(path)
    if name is None:
        if not path.startswith('/vendor/novnc/'):
            raise FileNotFoundError()
        name = path.lstrip('/')
    root = Path(root).resolve()
    target = (root / name).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        raise FileNotFoundError()
    mime = {'.js':'text/javascript', '.html':'text/html', '.css':'text/css'}.get(target.suffix)
    return target.read_bytes(), (mime or mimetypes.guess_type(target.name)[0] or 'application/octet-stream')


def standalone(config, static_root):
    if os.environ.get('COMPUTERNAME','').casefold()!=config['expected_computer'].casefold():
        raise RuntimeError('直播测试服务只允许在配置的客体运行')
    hub = LiveHub(config)
    anchor=CaptureAnchor(config)
    network_error=None
    network_stop=threading.Event()
    def watch_network():
        nonlocal network_error
        while not network_stop.is_set():
            try:
                refresh_viewer_gateway();network_error=None
            except Exception as error:
                network_error=str(error)
            network_stop.wait(20)
    threading.Thread(target=watch_network,daemon=True).start()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            self.route()

        def do_POST(self):
            self.route()

        def route(self):
            status, mime = 200, 'application/json'
            try:
                origin = 'http://' + self.headers.get('Host', '')
                if self.client_address[0] not in config['allowed_clients'] or origin not in config['origins']:
                    raise PermissionError()
                path = urlsplit(self.path).path
                if path == '/api/health':
                    value = {'kind':'ga-live', 'read_only':True, 'capture_anchor':anchor.alive(),'network_error':network_error}
                elif path.startswith('/api/'):
                    token = self.headers.get('X-GA-Token', '')
                    if not token or not secrets.compare_digest(token, config['token']):
                        raise PermissionError()
                    if path == '/api/live/info' and self.command == 'GET':
                        value = hub.info()
                    elif path == '/api/live/ticket' and self.command == 'POST' and self.headers.get('Origin') == origin:
                        value = {'ticket':hub.ticket(self.client_address[0])}
                    else:
                        raise FileNotFoundError()
                elif self.command == 'GET':
                    value, mime = static_asset(static_root, path)
                else:
                    raise FileNotFoundError()
            except PermissionError:
                status, value = 403, {'error':'访问未授权'}
            except FileNotFoundError:
                status, value = 404, {'error':'页面不存在'}
            raw = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', mime+'; charset=utf-8' if mime.startswith('text/') else mime)
            self.send_header('Content-Length', str(len(raw)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self' ws://127.0.0.1:"+str(config['ws_port'])+" ws://localhost:"+str(config['ws_port'])+"; object-src 'none'; frame-ancestors 'self'")
            self.end_headers()
            try:
                self.wfile.write(raw)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

    anchor.start()
    hub.start()
    try:
        ThreadingHTTPServer((config['bind'], config['http_port']), Handler).serve_forever()
    finally:
        network_stop.set()
        hub.stop()
        anchor.stop()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--static', type=Path, required=True)
    args = parser.parse_args()
    standalone(json.loads(args.config.read_text(encoding='utf-8')), args.static)
