"""只读观察 GA 记录，保存界面反馈。无 VM 输入接口。"""
import argparse
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import sys
from urllib.parse import urlsplit, unquote, parse_qs
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'runtime/app'))
from workbench.store import Store, read_json, identifier
from workbench.documents import material_zip
from workbench.share import export_html
from background_runtime import facts
from workbench.live import LiveHub, static_asset
from workbench.display import DisplayClient
from workbench.vm_connection import VmConnector


def build_id():
    digest = hashlib.sha256()
    for path in sorted((ROOT / 'workbench/static').rglob('*')):
        if path.is_file():
            digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


def make_handler(config, store, live=None, display=None, vm=None, routing=None):
    allowed = set(config.get('allowed_clients', ['127.0.0.1', '::1']))
    hosts = set(config.get('allowed_hosts', ['127.0.0.1', 'localhost']))

    class Handler(BaseHTTPRequestHandler):
        server_version = 'GAWorkbench'

        def log_message(self, *_):
            pass  # 认证参数、用户输入和原始记录不进入访问日志。

        def send(self, code, value, mime='application/json; charset=utf-8'):
            data = json.dumps(value, ensure_ascii=False).encode('utf-8') if not isinstance(value, bytes) else value
            self.send_response(code)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'no-referrer')
            ws = (' ws://127.0.0.1:'+str(live.config['ws_port'])+' ws://localhost:'+str(live.config['ws_port'])) if live else ''
            self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' blob: data:; connect-src 'self'"+ws+"; object-src 'none'; base-uri 'none'; frame-ancestors 'self'")
            self.end_headers()
            self.wfile.write(data)

        def route(self):
            host = self.headers.get('Host', '').split(':')[0]
            if self.client_address[0] not in allowed or host not in hosts:
                self.send(403, {'error': '仅允许本机与配置的测试虚拟机访问'})
                return
            path = unquote(urlsplit(self.path).path)
            parts = path.strip('/').split('/')
            if path == '/api/health':
                return self.send(200, {'kind': 'ga-workbench', 'build': build_id(),
                                      'pid': __import__('os').getpid(), 'root': str(ROOT),
                                      'process': facts(), 'live_configured':live is not None})
            if path in ('/timing', '/timing/', '/timing/style.css', '/timing/app.js'):
                name = 'index.html' if path in ('/timing', '/timing/') else path.rsplit('/', 1)[1]
                mime = {'index.html':'text/html; charset=utf-8', 'style.css':'text/css; charset=utf-8', 'app.js':'text/javascript; charset=utf-8'}[name]
                raw = (ROOT/'workbench/static/timeline'/name).read_text(encoding='utf8')
                if name == 'index.html':
                    raw = raw.replace('href="/style.css"', 'href="/timing/style.css"').replace('src="/app.js"', 'src="/timing/app.js"')
                return self.send(200, raw.encode('utf8'), mime)
            if path.startswith('/api/'):
                token = self.headers.get('X-GA-Token', '')
                if not token or not secrets.compare_digest(token, config['token']):
                    return self.send(401, {'error': '请从“打开GA工作台.cmd”进入'})
                if path.startswith('/api/live/') and self.client_address[0] not in ('127.0.0.1', '::1'):
                    return self.send(403, {'error': '请在宿主机的 GA 工作台打开虚拟机直播'})
                if self.command != 'GET':
                    origin = self.headers.get('Origin')
                    if origin and origin != 'http://' + self.headers.get('Host', ''):
                        return self.send(403, {'error': '请求来源不符'})
                body = None
                if self.command in ('POST', 'PATCH'):
                    length = int(self.headers.get('Content-Length', '0'))
                    if not 0 < length <= 36 * 1024 * 1024:
                        raise ValueError('请求过大或为空')
                    if self.headers.get('Content-Type', '').split(';')[0] != 'application/json':
                        raise ValueError('仅接受 JSON')
                    body = json.loads(self.rfile.read(length).decode('utf-8'))
                    if not isinstance(body, dict):
                        raise ValueError('请求必须是对象')
                if path.startswith('/api/selfhosted/'):
                    if self.client_address[0] not in ('127.0.0.1', '::1'):
                        return self.send(403, {'error':'请从宿主机打开自部署推理分析'})
                    from workbench import selfhosted
                    if path == '/api/selfhosted/settings' and self.command == 'POST':
                        return self.send(200, selfhosted.configure(body.get('level')))
                    if self.command == 'GET':
                        if path == '/api/selfhosted/settings':
                            return self.send(200, selfhosted.settings())
                        if path == '/api/selfhosted/runs':
                            return self.send(200, selfhosted.catalog())
                        if len(parts) == 5 and parts[2] == 'runs' and parts[4] in ('tables','xlsx'):
                            from workbench.infra_tables import run_tables
                            sheets = run_tables(selfhosted.detail(parts[3]))
                            if parts[4] == 'xlsx':
                                from workbench.timing_export import export_tables
                                return self.send(200, export_tables(sheets), 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
                            return self.send(200, sheets)
                        if len(parts) == 4 and parts[2] == 'runs':
                            return self.send(200, selfhosted.detail(parts[3]))
                    raise FileNotFoundError()
                if path.startswith('/api/timing/frames/') and self.command == 'GET':
                    from workbench.timeline_data import frame_file
                    frame_parts = path[len('/api/timing/frames/'):].split('/')
                    if len(frame_parts) == 4 and frame_parts[-1] == 'historical':
                        image_path = frame_file(*frame_parts[:3], asset='historical_pixels.png')
                    elif len(frame_parts) == 3:
                        image_path = frame_file(*frame_parts)
                    else:
                        raise ValueError('帧路径无效')
                    return self.send(200, image_path.read_bytes(), 'image/png')
                if path.startswith('/api/routing'):
                    if self.client_address[0] not in ('127.0.0.1','::1'):
                        return self.send(403, {'error':'请在本机工作台查看会话队列'})
                    from routing.store import RoutingStore
                    router = routing or RoutingStore()
                    if path == '/api/routing' and self.command == 'GET':
                        return self.send(200, router.snapshot())
                    if path == '/api/routing/cancel' and self.command == 'POST':
                        router.cancel(body['session'])
                        return self.send(200, {'ok':True})
                    return self.send(404, {'error':'未知会话路由操作'})
                if path == '/api/timing/spreadsheet' and self.command == 'GET':
                    from workbench.timeline_data import timeline
                    from workbench.timing_export import export
                    query = parse_qs(urlsplit(self.path).query)
                    return self.send(200, export(timeline(query['key'][0])), 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
                if path in ('/api/timing/catalog', '/api/timing/timeline') and self.command == 'GET':
                    from workbench import timeline_data
                    query = parse_qs(urlsplit(self.path).query)
                    if path.endswith('/catalog'):
                        return self.send(200, timeline_data.catalog(query.get('kind', ['codex'])[0], query.get('q', [''])[0], query.get('include_other', ['0'])[0]=='1'))
                    return self.send(200, timeline_data.timeline(query['key'][0]))
                if path == '/api/meta' and self.command == 'GET':
                    return self.send(200, {'build': build_id(), 'states': ['待处理', '处理中', '待验收', '已完成']})
                if path == '/api/live/info' and self.command == 'GET':
                    if not live:
                        return self.send(409, {'error':'尚未配置虚拟机直播'})
                    return self.send(200, {**live.info(),'display_configurable':display is not None,'vm_configurable':vm is not None})
                if path=='/api/live/vm' and self.command in ('GET','POST'):
                    if vm is None:return self.send(409,{'error':'尚未配置虚拟机直播'})
                    return self.send(200,vm.start() if self.command=='POST' else vm.status())
                if path == '/api/live/ticket' and self.command == 'POST':
                    if not live:
                        return self.send(409, {'error':'尚未配置虚拟机直播'})
                    return self.send(200, {'ticket':live.ticket(self.client_address[0])})
                if path=='/api/live/display' and self.command in ('GET','POST'):
                    if display is None:
                        return self.send(409,{'error':'显示配置尚未连接独立执行器'})
                    if self.command=='GET':
                        return self.send(200,display.request('list'))
                    if set(body)!={'width','height'}:
                        raise ValueError('只接受宽度和高度')
                    return self.send(200,display.request('set',body))
                if path == '/api/sessions' and self.command == 'GET':
                    return self.send(200, store.sessions())
                if path == '/api/dsh-update' and self.command == 'GET':
                    status_path=ROOT/'state/dsh-update-status.json'
                    return self.send(200, read_json(status_path) if status_path.exists() else {'message':'请运行检查DSH更新.cmd'})
                if len(parts) == 3 and parts[:2] == ['api', 'sessions'] and self.command == 'GET':
                    return self.send(200, store.session(parts[2]))
                if len(parts) == 4 and parts[:2] == ['api', 'sessions'] and parts[3] == 'share' and self.command == 'POST':
                    return self.send(200, export_html(store, parts[2], body), 'text/html; charset=utf-8')
                if len(parts) == 4 and parts[:2] == ['api', 'sessions'] and parts[3] == 'meta' and self.command == 'PATCH':
                    return self.send(200, store.set_label(parts[2], body))
                if len(parts) == 4 and parts[:2] == ['api', 'image'] and self.command == 'GET':
                    return self.send(200, store.image_path(parts[2], parts[3]).read_bytes(), 'image/png')
                if path == '/api/feedback':
                    if self.command == 'GET':
                        return self.send(200, store.feedback_list())
                    if self.command == 'POST':
                        return self.send(201, store.create_feedback(body, build_id()))
                if len(parts) == 3 and parts[:2] == ['api', 'feedback']:
                    if self.command == 'GET':
                        value = store.feedback(parts[2])
                        value['document_path'] = str(store.feedback_path(parts[2]).parent / 'feedback.md')
                        return self.send(200, value)
                    if self.command == 'PATCH':
                        return self.send(200, store.update_feedback(parts[2], {**body, 'build': build_id()}))
                if len(parts) == 4 and parts[:2] == ['api', 'feedback'] and self.command == 'GET':
                    if parts[3] == 'materials.zip':
                        return self.send(200, material_zip(store.feedback_path(parts[2]).parent), 'application/zip')
                    if parts[3] == 'feedback.md':
                        return self.send(200, (store.feedback_path(parts[2]).parent / 'feedback.md').read_bytes(),
                                         'text/markdown; charset=utf-8')
                    import re
                    if not re.fullmatch(r'(capture|annotated|region-\d{1,3}|sketch-\d{1,3})\.png', parts[3]):
                        raise FileNotFoundError()
                    folder = store.feedback_path(parts[2]).parent
                    return self.send(200, (folder / parts[3]).read_bytes(), 'image/png')
                raise FileNotFoundError()
            if self.command != 'GET':
                raise FileNotFoundError()
            if path in ('/live.html','/live.js','/live.css','/live-recorder.js') or path.startswith('/vendor/novnc/'):
                raw, mime = static_asset(ROOT/'workbench/static', path)
                return self.send(200,raw,mime+('; charset=utf-8' if mime.startswith('text/') else ''))
            assets = {'/routing.html':'routing.html','/routing.js':'routing.js','/routing.css':'routing.css',
                      '/': 'index.html', '/app.js': 'app.js', '/style.css': 'style.css', '/feedback.css': 'feedback.css',
                      '/html2canvas.min.js': 'html2canvas.min.js', '/viewport.js': 'viewport.js', '/viewport.css': 'viewport.css'}
            assets.update({'/selfhosted/grid.js':'selfhosted/grid.js','/selfhosted/':'selfhosted/index.html', '/selfhosted/app.js':'selfhosted/app.js',
                           '/selfhosted/style.css':'selfhosted/style.css'})
            if path not in assets:
                raise FileNotFoundError()
            asset = ROOT / 'workbench/static' / assets[path]
            mime = {'.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8',
                    '.css': 'text/css; charset=utf-8'}[asset.suffix]
            self.send(200, asset.read_bytes(), mime)

        def handle_request(self):
            try:
                self.route()
            except FileNotFoundError:
                self.send(404, {'error': '记录或图片不存在'})
            except (ValueError, KeyError, TypeError) as error:
                self.send(400, {'error': str(error)})
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
            except Exception:
                import traceback
                traceback.print_exc()
                self.send(500, {'error': '读取失败，请查看工作台服务日志'})

        do_GET = handle_request
        do_POST = handle_request
        do_PATCH = handle_request
    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    args = parser.parse_args()
    config = read_json(args.config)
    connection_path = ROOT/'config/connection.json'
    connection = read_json(connection_path) if connection_path.is_file() else None
    vm_leases = {}
    if connection:
        vm_id = UUID(connection['vm_id'])
        vm_leases[str(vm_id)] = Path(connection['lease_root']) / (vm_id.hex + '.owner.json')
    store = Store(config['records_root'], config['data_root'], vm_leases)
    live_path = ROOT/'state/live.json'
    live = LiveHub(read_json(live_path)) if live_path.is_file() else None
    if live:
        if not connection or live.config['vm_id'] != connection['vm_id'] or live.config['bind'] != '127.0.0.1':
            raise ValueError('直播目标与配置 VM 不符，或监听地址不是本机')
        live.start()
    vm=VmConnector(ROOT,live) if live else None
    server = ThreadingHTTPServer((config['bind'], config['port']), make_handler(config, store, live, DisplayClient(ROOT),vm))
    server.daemon_threads = True
    try:
        server.serve_forever(poll_interval=.3)
    finally:
        if live:
            live.stop()


if __name__ == '__main__':
    main()
