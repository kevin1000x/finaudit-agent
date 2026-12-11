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
        host = f"127.0.0.1:{self.server.server_port}"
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
                self._json(*api.coverage_endpoint())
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
            emit({"page": body["page"], "model_note": body.get("model_note", "")})
        except ConnectionError:
            return  # 浏览器关闭了页面


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8100"))
    with HTTPServer(("127.0.0.1", port), Demo) as server:
        print(f"http://127.0.0.1:{server.server_port}/", flush=True)
        server.serve_forever()
