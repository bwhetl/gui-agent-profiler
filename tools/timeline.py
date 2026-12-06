"""本机只读会话时间线，独立于虚拟机和 GA 工作台。"""

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import time
from urllib.parse import parse_qs, urlsplit
from urllib.request import ProxyHandler, build_opener
import webbrowser

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from workbench.timeline_data import catalog, frame_file, timeline

sys.path.insert(0, str(ROOT / "runtime/app"))
from background_runtime import facts

PORT = 18786
URL = f"http://127.0.0.1:{PORT}"
PAGE = ROOT / "workbench/static/timeline"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def send(self, status, mime, data):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; object-src 'none'",
        )
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.headers.get("Host") not in (f"127.0.0.1:{PORT}", f"localhost:{PORT}"):
            return self.send_error(403)
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        if url.path != "/" and self.headers.get("Sec-Fetch-Site") == "cross-site":
            return self.send_error(403)
        try:
            if url.path == "/api/health":
                value = {"kind": "ga-timeline", "root": str(ROOT), **facts()}
            elif url.path == "/api/catalog":
                value = catalog(
                    query.get("kind", ["codex"])[0], query.get("q", [""])[0], query.get("include_other", ["0"])[0] == "1"
                )
            elif url.path == "/api/timeline":
                value = timeline(query["key"][0])
            elif url.path.startswith("/frames/"):
                parts = url.path.split("/")[2:]
                if len(parts) == 4 and parts[-1] == "historical":
                    return self.send(200, "image/png", frame_file(*parts[:3], asset="historical_pixels.png").read_bytes())
                if len(parts) != 3:
                    raise ValueError("帧路径无效")
                return self.send(200, "image/png", frame_file(*parts).read_bytes())
            elif url.path in ("/", "/style.css", "/app.js"):
                filename, mime = {
                    "/": ("index.html", "text/html; charset=utf-8"),
                    "/style.css": ("style.css", "text/css; charset=utf-8"),
                    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
                }[url.path]
                return self.send(200, mime, (PAGE / filename).read_bytes())
            else:
                return self.send_error(404)
            self.send(
                200,
                "application/json; charset=utf-8",
                json.dumps(value, ensure_ascii=False).encode(),
            )
        except (ConnectionResetError, BrokenPipeError):
            return
        except (OSError, ValueError, KeyError, sqlite3.Error):
            self.send(
                404,
                "application/json; charset=utf-8",
                json.dumps(
                    {"error": "记录不可用或标识无效"}, ensure_ascii=False
                ).encode(),
            )


class LocalServer(ThreadingHTTPServer):
    def server_bind(self):
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    allow_reuse_address = False


def health():
    try:
        opener = build_opener(ProxyHandler({}))
        with opener.open(URL + "/api/health", timeout=0.8) as response:
            info = json.load(response)
    except OSError:
        return None
    if (
        info.get("kind") != "ga-timeline"
        or Path(info.get("root", "")).resolve() != ROOT
    ):
        raise RuntimeError("端口正在被其他服务使用")
    return info


def stop():
    """只关闭同时满足监听端口、工作目录与完整入口参数的本项目时间线进程。"""
    import psutil

    value = health()
    if not value:
        return
    process = psutil.Process(value["pid"])
    matches = any(
        c.status == psutil.CONN_LISTEN
        and c.laddr.ip == "127.0.0.1"
        and c.laddr.port == PORT
        for c in process.net_connections(kind="tcp")
    )
    args = process.cmdline()
    if (
        not matches
        or Path(process.cwd()).resolve() != ROOT
        or process.name().lower() != "pythonw.exe"
        or len(args) < 3
        or args[-1] != "serve"
        or Path(args[-2]).resolve() != Path(__file__).resolve()
    ):
        raise RuntimeError("时间线服务身份不符，未停止")
    process.terminate()
    process.wait(5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", nargs="?", choices=["open", "start", "serve", "stop"], default="open"
    )
    action = parser.parse_args().action
    if action == "stop":
        stop()
        return
    if action == "serve":
        with LocalServer(("127.0.0.1", PORT), Handler) as server:
            server.serve_forever()
        return
    if not health():
        logs = ROOT / "data/timeline"
        logs.mkdir(parents=True, exist_ok=True)
        with (logs / "service.log").open("ab") as out:
            process = subprocess.Popen(
                [
                    str(ROOT / ".venv/Scripts/pythonw.exe"),
                    "-B",
                    "-X",
                    "utf8",
                    __file__,
                    "serve",
                ],
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=out,
                cwd=ROOT,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        for _ in range(45):
            if health():
                break
            if process.poll() is not None:
                raise RuntimeError("服务启动失败，请检查 data/timeline/service.log")
            time.sleep(0.12)
        else:
            raise RuntimeError("等待时间线服务超时")
    if action == "open":
        webbrowser.open(URL)
    print(URL)


if __name__ == "__main__":
    main()
