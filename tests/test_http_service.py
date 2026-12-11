"""部署入口的原始 HTTP 契约。通过内存连接运行真实 Handler，禁止端口和模型调用。"""

import http.server
import io
import json
from http.client import HTTPResponse
from types import SimpleNamespace

import pytest

from service import api


class Wire:
    def __init__(self, request):
        self.source = io.BytesIO(request)
        self.sent = bytearray()

    def makefile(self, *args):
        return self.source

    def settimeout(self, value):
        pass

    def sendall(self, data):
        self.sent.extend(data)


@pytest.fixture
def request_http(monkeypatch):
    monkeypatch.delenv(api.TOKEN_ENV, raising=False)
    monkeypatch.setattr(api, "_provider", lambda: None)

    def request(method, path, *, body=b"", headers=None, token="", timeout=False):
        lines = [f"{method} {path} HTTP/1.1", "Host: 127.0.0.1:8100", "Content-Type: application/json"]
        lines += headers if headers is not None else [f"Content-Length: {len(body)}"]
        wire = Wire(("\r\n".join(lines) + "\r\n\r\n").encode() + body)
        reads = []

        def read(size=-1):
            reads.append(size)
            if timeout:
                raise TimeoutError
            return io.BytesIO.read(wire.source, size)

        wire.source.read = read

        def server(address, handler):
            return SimpleNamespace(serve_forever=lambda: handler(wire, ("127.0.0.1", 1), None))

        monkeypatch.setattr(http.server, "HTTPServer", server)
        monkeypatch.setenv(api.TOKEN_ENV, token)
        if path == "/verify/stream":
            from service.__main__ import Demo

            Demo(wire, ("127.0.0.1", 1), SimpleNamespace(server_port=8100))
        else:
            api.serve(host="127.0.0.1", port=8100)
        response = HTTPResponse(Wire(bytes(wire.sent)))
        response.begin()
        data = response.read()
        assert response.headers.get_content_type() == "application/json"
        assert int(response.headers["Content-Length"]) == len(data)
        payload = json.loads(data.decode("utf-8"))
        return response.status, payload, reads, response.headers

    return request


@pytest.mark.parametrize("prefix", ["", "/audit"])
@pytest.mark.parametrize("suffix", ["", "/"])
@pytest.mark.parametrize("name", ["answer", "verify", "coverage"])
def test_known_routes_use_the_correct_endpoint(request_http, monkeypatch, prefix, suffix, name):
    for route in ("answer", "verify", "coverage"):
        monkeypatch.setattr(api, route + "_endpoint", lambda *args, kind=route: (200, {"kind": kind}))
    method = "GET" if name == "coverage" else "POST"
    status, result, _, headers = request_http(method, f"{prefix}/{name}{suffix}", body=b"{}")
    assert status == 200 and result == {"kind": name}
    assert headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize(("method", "path"), [
    ("POST", "/"), ("POST", "/typo"), ("POST", "/other/answer"),
    ("POST", "/audit/verify/wrong"), ("POST", "/typo/verify"),
    ("POST", "/coverage"), ("GET", "/verify"), ("GET", "/other/coverage"),
])
def test_unknown_routes_stop_before_body_or_model(request_http, monkeypatch, method, path):
    monkeypatch.setattr(api, "_provider", lambda: pytest.fail("未知路由不应调用业务入口"))
    status, data, reads, headers = request_http(method, path, body=b'{"question":"x","text":"x"}')
    assert status == 404 and data["detail"]
    assert not reads and headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("path", ["/verify", "/verify/stream"])
@pytest.mark.parametrize(("headers", "expected"), [
    ([], 411),
    (["Transfer-Encoding: chunked"], 400),
    (["Transfer-Encoding: chunked", "Content-Length: 2"], 400),
    (["Content-Length: 2", "Content-Length: 2"], 400),
    (["Content-Length: -1"], 400),
    (["Content-Length: +2"], 400),
    (["Content-Length: 2_0"], 400),
    (["Content-Length: abc"], 400),
    (["Content-Length: 0"], 400),
    (["Content-Length: 999999"], 413),
    (["Content-Length: " + "9" * 5000], 413),
])
def test_bad_body_size_is_rejected_before_read(request_http, path, headers, expected):
    status, data, reads, out = request_http("POST", path, body=b"{}", headers=headers)
    assert status == expected and data["detail"]
    assert not reads and out["Cache-Control"] == "no-store"


@pytest.mark.parametrize("path", ["/answer", "/verify/stream"])
@pytest.mark.parametrize(("body", "extra", "timeout", "expected"), [
    (b'{"question":"valid prefix"}', 1, False, 400),
    (b'{"question":"text"}', 0, True, 408),
    (b'{"question":"\xff"}', 0, False, 400),
    (b'{"question":"text","bad":NaN}', 0, False, 400),
    (b'{"question":"first","question":"second"}', 0, False, 400),
    (b'{"question":', 0, False, 400),
])
def test_bad_body_not_dispatched(request_http, monkeypatch, path, body, extra, timeout, expected):
    monkeypatch.setattr(api, "answer_endpoint", lambda *_: pytest.fail("非法请求不应进入问答"))
    monkeypatch.setattr(api, "_verify", lambda *_: pytest.fail("非法请求不应开始核查"))
    if path == "/verify/stream":
        body = body.replace(b'"question"', b'"text"')
    length = len(body) + extra
    status, data, reads, _ = request_http(
        "POST", path, body=body, headers=[f"Content-Length: {length}"], timeout=timeout,
    )
    assert status == expected and data["detail"]
    assert reads == [length]


def test_auth_still_precedes_route_and_body(request_http):
    status, _, reads, out = request_http(
        "POST", "/unknown", body=b"{}", headers=["Content-Length: -1"], token="test-token",
    )
    assert status == 401 and not reads and out["Cache-Control"] == "no-store"
    for header in ["X-Finaudit-Token: test-token", "Authorization: Bearer test-token"]:
        assert request_http("GET", "/coverage", headers=[header], token="test-token")[0] == 200


def test_valid_unicode_escapes_near_limit_and_surrogate_echo(request_http):
    # 允许转义膨胀，实际文本长度仍由原有服务函数决定。
    question = "a" * api.MAX_QUESTION_BYTES
    body = ('{"question":"' + r'\u0061' * len(question) + '"}').encode()
    status, data, _, _ = request_http("POST", "/answer", body=body)
    assert status == 200 and data["answer"]["question"] == question

    question = "题面" + chr(0xD800)
    status, data, _, _ = request_http(
        "POST", "/audit/answer/", body=json.dumps({"question": question}).encode(),
    )
    assert status == 200 and data["answer"]["question"] == question


def test_early_browser_navigation_does_not_raise_on_response_write(monkeypatch):
    class Gone(Wire):
        def sendall(self, data):
            raise BrokenPipeError

    monkeypatch.delenv(api.TOKEN_ENV, raising=False)
    wire = Gone(b"GET /coverage HTTP/1.1\r\nHost: localhost\r\n\r\n")
    def server(address, handler):
        return SimpleNamespace(serve_forever=lambda: handler(wire, ("127.0.0.1", 1), None))
    monkeypatch.setattr(http.server, "HTTPServer", server)
    api.serve(host="127.0.0.1", port=8100)
    assert not wire.sent
