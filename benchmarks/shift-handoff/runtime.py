"""只读复用已校验的 SVG-Edit 离线发行物；独立临时资料、仅本地服务。"""
from contextlib import contextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
import tempfile,threading
from playwright.sync_api import sync_playwright
SITE=Path((Path(__file__).parent/'editor_release.txt').read_text('utf8').strip())/'vendor/package/dist/editor'
class StaticHandler(SimpleHTTPRequestHandler):
    extensions_map={**SimpleHTTPRequestHandler.extensions_map,'.js':'text/javascript','.mjs':'text/javascript','.svg':'image/svg+xml'}
    def log_message(self,*args):pass
@contextmanager
def editor(*,viewport,browser_args):
    with ThreadingHTTPServer(('127.0.0.1',0),partial(StaticHandler,directory=str(SITE))) as server:
        t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
        try:
            with sync_playwright() as pw,tempfile.TemporaryDirectory(prefix='harbor-svg-') as profile:
                with pw.chromium.launch_persistent_context(profile,headless=True,args=browser_args,viewport=dict(width=viewport[0],height=viewport[1]),locale='en-US',service_workers='block',accept_downloads=True) as ctx:
                    port=server.server_port;external=[]
                    def restrict(route):
                        u=urlsplit(route.request.url)
                        if u.scheme in ('about','blob','data') or (u.hostname=='127.0.0.1' and u.port==port):route.continue_()
                        else:external.append([route.request.method,u.hostname]);route.abort()
                    ctx.route('**/*',restrict)
                    page=ctx.pages[0];page.set_default_timeout(15000)
                    page.goto(f'http://127.0.0.1:{port}/index.html',timeout=45000)
                    page.locator('#storage_ok').click(timeout=35000)
                    page.wait_for_timeout(350)
                    yield ctx,page,external
        finally:server.shutdown();t.join()

