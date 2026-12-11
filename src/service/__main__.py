"""本地复核页。仅绑定 127.0.0.1，部署入口仍为 python -m service.api。"""

import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from . import api


class Demo(BaseHTTPRequestHandler):
    timeout = 10

    def log_message(self, *args):
        pass

    def _headers(self, status, mime, size=None):
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        )
        if size is not None:
            self.send_header("Content-Length", str(size))
        self.end_headers()

    def _json(self, status, body):
        raw = json.dumps(body).encode("ascii")
        self._headers(status, "application/json", len(raw))
        self.wfile.write(raw)

    def _local(self):
        port = self.server.server_port
        host = "127.0.0.1" if port == 80 else f"127.0.0.1:{port}"
        origin = self.headers.get("Origin")
        if self.headers.get("Host") != host or origin not in (None, "http://" + host):
            self._json(403, {"detail": "请使用终端显示的本机地址。"})
            return False
        return True

    def _authorized(self):
        if api.authorized(api.presented_token(self.headers.get), os.environ.get(api.TOKEN_ENV)):
            return True
        self._json(401, {"detail": "请输入正确的本机服务令牌。"})
        return False

    def do_GET(self):
        if not self._local():
            return
        if self.path == "/coverage":
            if self._authorized():
                status, coverage = api.coverage_endpoint()
                self._json(status, dict(coverage, max_bytes=api.MAX_VERIFY_BYTES))
            return
        if self.path == "/metrics":
            if self._authorized():
                # 仅公开注册表中的名称与版本。能否计算仍由用户提交后的取数闸门决定。
                self._json(200, [
                    {"id": key, "name": metric.display_name, "version": metric.version,
                     "aliases": list(metric.aliases)}
                    for key, metric in sorted(api._registry().definitions.items())
                ])
            return
        asset = {
            "/": ("demo.html", "text/html"),
            "/demo.css": ("demo.css", "text/css"),
            "/demo.js": ("demo.js", "text/javascript"),
        }.get(self.path)
        if asset is None:
            return self._json(404, {"detail": "没有这个页面。"})
        name, mime = asset
        raw = Path(__file__).with_name(name).read_bytes()
        self._headers(200, mime, len(raw))
        self.wfile.write(raw)

    def do_POST(self):
        if not self._local() or not self._authorized():
            return
        if self.path != "/verify/stream":
            return self._json(404, {"detail": "没有这个端点。"})
        if self.headers.get_content_type() != "application/json":
            return self._json(415, {"detail": "只接收 JSON。"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            # JSON 的 Unicode 转义会放大请求，解码后的上限仍由核查入口执行。
            if not 0 < length <= api.MAX_VERIFY_BYTES * 6 + 128:
                return self._json(413, {"detail": "请求体为空或过长。"})
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, RecursionError):
            return self._json(400, {"detail": "请求体不是合法 JSON。"})

        def emit(event):
            self.wfile.write((json.dumps(event) + "\n").encode("ascii"))
            self.wfile.flush()

        def progress(message):
            # 通过真实入口的校验后再开流，仍能把非法输入作为 HTTP 400 返回。
            if not self._streaming:
                self._headers(200, "application/x-ndjson")
                self._streaming = True
            emit({"progress": message})

        self._streaming = False
        try:
            status, body = api._verify(payload, progress)
            if status != 200:
                return self._json(status, body)
            emit(body)
        except ConnectionError:
            return  # 浏览器关闭了页面


def check_browser_token() -> None:
    """浏览器请求头无法原样传输非 ASCII 令牌，启动时指出配置问题。"""
    token = os.environ.get(api.TOKEN_ENV, "")
    if not token.isascii() or not token.isprintable() or token != token.strip():
        raise SystemExit(f"本机复核页的 {api.TOKEN_ENV} 须使用可打印 ASCII 字符，首尾不能有空格。")


if __name__ == "__main__":
    check_browser_token()
    port = int(os.environ.get("PORT", "8100"))
    with HTTPServer(("127.0.0.1", port), Demo) as server:
        print(f"http://127.0.0.1:{server.server_port}/", flush=True)
        server.serve_forever()
