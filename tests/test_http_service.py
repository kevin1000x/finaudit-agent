"""部署入口的原始 HTTP 契约。通过内存连接运行真实 Handler，禁止端口和模型调用。"""

import hashlib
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


def serve_wire(wire, monkeypatch):
    def server(address, handler):
        return SimpleNamespace(serve_forever=lambda: handler(wire, ("127.0.0.1", 1), None))

    monkeypatch.setattr(http.server, "HTTPServer", server)
    api.serve(host="127.0.0.1", port=8100)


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

        monkeypatch.setenv(api.TOKEN_ENV, token)
        if path == "/verify/stream":
            from service.__main__ import Demo

            Demo(wire, ("127.0.0.1", 1), SimpleNamespace(server_port=8100))
        else:
            serve_wire(wire, monkeypatch)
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
    serve_wire(wire, monkeypatch)
    assert not wire.sent


def stream_request(path, payload):
    body = json.dumps(payload).encode()
    return (
        f"POST {path} HTTP/1.1\r\nHost: 127.0.0.1:8100\r\n"
        "Content-Type: application/json\r\nAccept: application/x-ndjson\r\n"
        f"X-Finaudit-Token: test-token\r\nContent-Length: {len(body)}\r\n\r\n"
    ).encode() + body


@pytest.mark.parametrize(("path", "text"), [
    ("/verify", "贵州茅台 2023 年毛利率是多少？"),
    ("/audit/verify/", "贵州茅台 2023 年净利率 50.6%。\n不含数字的说明。"),
    ("/audit/verify", "000651 2023 年毛利率是多少？"),
])
def test_progress_precedes_each_stage_of_a_single_verification(monkeypatch, path, text, capsys):
    monkeypatch.setenv(api.TOKEN_ENV, "test-token")
    monkeypatch.setattr(api, "_provider", lambda: None)
    payload = {"text": text}
    expected = api.verify_endpoint(payload)[1]
    wire = Wire(stream_request(path, payload))
    read_input, render_report = api.read_input, api.render_report
    stages = []

    def observe(work):
        def checked(*args, **kwargs):
            sent = bytes(wire.sent).partition(b"\r\n\r\n")[2]
            stages.append((work.__name__, sent))
            return work(*args, **kwargs)
        return checked

    monkeypatch.setattr(api, "read_input", observe(read_input))
    monkeypatch.setattr(api, "render_report", observe(render_report))
    serve_wire(wire, monkeypatch)
    response = HTTPResponse(Wire(bytes(wire.sent)))
    response.begin()
    assert response.status == 200 and response.headers.get_content_type() == "application/x-ndjson"
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Vary"] == "Accept"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert "Content-Length" not in response.headers
    first, second, final = response.read().splitlines(keepends=True)
    assert all(line.endswith(b"\n") for line in (first, second, final))
    assert stages == [("read_input", first), ("render_report", first + second)]
    for event in map(json.loads, (first, second)):
        assert set(event) == {"progress"} and isinstance(event["progress"], str) and event["progress"]
    assert json.loads(final) == expected
    assert capsys.readouterr() == ("", "")


def test_ndjson_uses_the_same_utf8_and_surrogate_escapes_as_json(monkeypatch, request_http):
    payload = {"text": "贵州茅台 2023 年毛利率是多少？" + chr(0xD800)}
    status, result, _, headers = request_http("POST", "/verify", body=json.dumps(payload).encode())
    assert status == 200
    wire = Wire(stream_request("/verify", payload))
    serve_wire(wire, monkeypatch)
    first, second, final = bytes(wire.sent).partition(b"\r\n\r\n")[2].splitlines()
    assert not first.isascii() and not second.isascii()
    assert "贵州茅台".encode() in final and b"\\ud800" in final
    assert json.loads(final.decode("utf-8")) == result
    assert headers["Vary"] == "Accept"


@pytest.mark.parametrize("error", [BrokenPipeError, TimeoutError])
def test_disconnect_during_first_progress_stops_before_model(monkeypatch, error):
    class Gone(Wire):
        def sendall(self, data):
            if b"\r\n\r\n" in self.sent:
                raise error
            super().sendall(data)

    monkeypatch.setenv(api.TOKEN_ENV, "test-token")
    monkeypatch.setattr(api, "_provider", lambda: pytest.fail("首帧断开后不应继续核查或重试"))
    wire = Gone(stream_request("/verify", {"text": "贵州茅台 2023 年毛利率是多少？"}))
    serve_wire(wire, monkeypatch)
    assert b"application/x-ndjson" in wire.sent


@pytest.mark.parametrize(("path", "accept"), [
    ("/verify", ["*/*"]), ("/verify", ["application/json"]),
    ("/verify", ["application/x-ndjson;q=0"]),
    ("/verify", ["application/json, application/x-ndjson"]),
    ("/verify", ["application/x-ndjson", "application/json"]),
    ("/answer", ["application/x-ndjson"]),
])
def test_only_explicit_stream_requests_on_verify_change_the_wire_format(request_http, path, accept):
    body = b'{"text":"x","question":"x"}'
    headers = [f"Content-Length: {len(body)}"] + [f"Accept: {value}" for value in accept]
    status, result, _, _ = request_http("POST", path, body=body, headers=headers)
    assert status == 200 and "page" in result


@pytest.mark.parametrize(("body", "token", "expected"), [
    (b"{}", "required", 401), (b"{", "", 400), (b'{"text":" "}', "", 400),
    (json.dumps({"text": "a" * 8001}).encode(), "", 400),
    (b'{"text":"x"}', "", 503),
])
def test_stream_rejections_keep_json_status_and_never_run_model(request_http, monkeypatch, body, token, expected):
    monkeypatch.setattr(api, "_available_registry", lambda: None)
    monkeypatch.setattr(api, "_provider", lambda: pytest.fail("拒绝请求不应调用模型"))
    headers = ["Accept: application/x-ndjson", f"Content-Length: {len(body)}"]
    status, data, reads, _ = request_http("POST", "/verify", body=body, headers=headers, token=token)
    assert status == expected and data["detail"]
    assert reads == ([] if expected == 401 else [len(body)])


def test_standalone_catalog_definitions_are_the_registered_cli_pages(request_http, monkeypatch):
    from semantic_layer.explain import render_explanation

    def unexpected(*args):
        pytest.fail("只看定义不能请求模型或查询财务指标")

    monkeypatch.setattr(api, "_pick_source", unexpected)
    monkeypatch.setattr(api, "_provider", unexpected)
    status, catalog, _, _ = request_http("GET", "/coverage")
    assert status == 200 and catalog["metric_details"] is True
    registry = api._registry()
    assert len(catalog["metrics"]) == len(registry.definitions) == 20
    for row in catalog["metrics"]:
        assert "page" not in row
        path = "/audit/coverage?metric=" + row["id"]
        status, body, reads, headers = request_http("GET", path)
        assert status == 200 and not reads and headers["Cache-Control"] == "no-store"
        expected = render_explanation(registry.definitions[row["id"]], api._flags(registry))
        assert body == dict(row, page=expected, page_sha256=hashlib.sha256(expected.encode()).hexdigest())


@pytest.mark.parametrize(("query", "expected"), [
    ("metric=not_registered", 404),
    ("metric=", 400),
    ("metric=gross_profit_margin&metric=unknown", 400),
    ("metric=gross_profit_margin&text=x", 400),
    ("metric=..%2FREADME.md", 400),
    ("metric=123", 400),
])
def test_metric_parameter_names_a_single_registered_identifier(request_http, query, expected):
    status, error, _, _ = request_http("GET", "/coverage?" + query)
    assert status == expected and set(error) == {"detail"}


def test_catalog_detail_auth_and_unavailable_registry(request_http, monkeypatch):
    path = "/coverage?metric=gross_profit_margin"
    monkeypatch.setattr(api, "_available_registry", lambda: None)
    assert request_http("GET", path, token="required")[0] == 401
    assert request_http("GET", path)[0] == 503
    status, catalog, _, _ = request_http("GET", "/coverage")
    assert status == 200 and not catalog.get("metric_details")
