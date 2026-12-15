"""从原始 HTTP 请求走本地演示页的鉴权、流式传输与证据渲染。"""

import io
import json
from hashlib import sha256
from html.parser import HTMLParser
from http.client import HTTPResponse
from importlib.util import find_spec
from types import SimpleNamespace

import pytest

from service import api


HOST = "127.0.0.1:8100"
QUESTION = "贵州茅台 2023 年毛利率是多少？"


class Wire:
    """不占端口的连接。写响应时保留每一次 sendall，验证计算前就有进度。"""

    def __init__(self, raw):
        self.raw = raw
        self.sent = bytearray()

    def settimeout(self, seconds):
        pass

    def makefile(self, *args):
        return io.BytesIO(self.raw)

    def sendall(self, raw):
        self.sent.extend(raw)


def request(path, payload=None, *, key="", host=HOST, origin="http://" + HOST,
            content_type="application/json", wire=None, port=8100):
    from service.__main__ import Demo

    method = "GET" if payload is None else "POST"
    raw = json.dumps(payload).encode() if payload is not None else b""
    head = (
        f"{method} {path} HTTP/1.1\r\nHost: {host}\r\nOrigin: {origin}\r\n"
        f"Content-Length: {len(raw)}\r\nContent-Type: {content_type}\r\n"
        f"{api.TOKEN_HEADER}: {key}\r\n\r\n"
    )
    wire = wire or Wire(b"")
    wire.raw = head.encode() + raw
    Demo(wire, ("127.0.0.1", 1234), SimpleNamespace(server_port=port))
    response = HTTPResponse(Wire(bytes(wire.sent)))
    response.begin()
    return response.status, response.headers, response.read()


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.delenv(api.TOKEN_ENV, raising=False)
    monkeypatch.setattr(api, "_provider", lambda: None)


def test_local_entry_point():
    assert find_spec("service.__main__") is not None, "需可直接执行 python -m service"


@pytest.mark.parametrize("text", [QUESTION, "贵州茅台 2023 年净利率 50.6%。", "000651 2023 年毛利率是多少？"])
def test_stream_uses_the_original_page_and_sends_progress_before_work(text, monkeypatch):
    original = api.read_input
    payload = {"text": text}
    expected = api.verify_endpoint(payload)[1]
    wire = Wire(b"")

    def checked(*args, **kwargs):
        assert b'"progress"' in wire.sent
        return original(*args, **kwargs)

    monkeypatch.setattr(api, "read_input", checked)
    status, headers, raw = request("/verify/stream", payload, wire=wire)
    assert status == 200 and headers.get_content_type() == "application/x-ndjson"
    assert headers["Cache-Control"] == "no-store"
    first, second, result = map(json.loads, raw.splitlines())
    assert first["progress"] and second["progress"] != first["progress"]
    assert result["page"] == expected["page"]


def test_assets_do_not_contain_credentials_and_data_requires_token(monkeypatch):
    key = "only-in-the-header"
    monkeypatch.setenv(api.TOKEN_ENV, key)
    for path, mime in (("/", "text/html"), ("/demo.js", "text/javascript"), ("/demo.css", "text/css")):
        status, headers, raw = request(path)
        assert status == 200 and headers.get_content_type() == mime
        assert key.encode() not in raw
        assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
        assert headers["Referrer-Policy"] == "no-referrer"
    assert request("/coverage")[0] == 401
    assert json.loads(request("/coverage", key=key)[2]) == dict(
        api.coverage_endpoint()[1], max_bytes=api.MAX_VERIFY_BYTES, metric_details=True,
    )
    payload = {"text": QUESTION}
    assert request("/verify/stream", payload, key="wrong")[0] == 401
    assert request("/verify/stream", payload, key=key)[0] == 200


def test_claim_search_is_a_local_control_separate_from_query_submission():
    class Fields(HTMLParser):
        in_form = False
        local = False

        def handle_starttag(self, tag, attrs):
            attr = dict(attrs)
            if tag == "form":
                self.in_form = True
            if tag == "input" and attr.get("id") == "claimSearch":
                assert not self.in_form and "name" not in attr and "form" not in attr
                assert attr.get("autocomplete") == "off" and attr.get("spellcheck") == "false"
                assert attr.get("aria-controls") == "claims"
                self.local = True

        def handle_endtag(self, tag):
            if tag == "form":
                self.in_form = False

    fields = Fields()
    fields.feed(request("/")[2].decode("utf-8"))
    assert fields.local


def test_report_download_is_an_explicit_local_action_hidden_before_verification():
    class Actions(HTMLParser):
        def __init__(self):
            super().__init__()
            self.hidden_report = False
            self.can_download = False

        def handle_starttag(self, tag, attrs):
            attr = dict(attrs)
            if tag == "article":
                self.hidden_report = "hidden" in attr
            if tag == "button" and attr.get("id") == "download":
                self.can_download = self.hidden_report and attr.get("type") == "button"
                assert "formaction" not in attr
            if self.hidden_report:
                assert "download" not in attr

        def handle_endtag(self, tag):
            if tag == "article":
                self.hidden_report = False

    actions = Actions()
    actions.feed(request("/")[2].decode("utf-8"))
    assert actions.can_download


def test_bad_input_never_starts_a_stream():
    for payload in ({}, {"text": " "}, {"text": "年" * 3000}, {"text": "a" * 60000}):
        status, headers, raw = request("/verify/stream", payload)
        assert status in (400, 413)
        assert headers.get_content_type() == "application/json"
        assert json.loads(raw)["detail"]


def test_local_catalog_shares_definition_auth_and_exact_output(monkeypatch):
    monkeypatch.setenv(api.TOKEN_ENV, "local")
    path = "/coverage?metric=gross_profit_margin"
    assert request(path)[0] == 401
    assert request(path, key="local", host="other.example")[0] == 403
    status, _, raw = request(path, key="local")
    assert status == 200 and json.loads(raw) == api._coverage_http(path)[1]
    assert request("/coverage?metric=unknown", key="local")[0] == 404


def test_local_only_known_paths_and_same_origin():
    assert request("/", host="other.example")[0] == 403
    assert request("/../api.py")[0] == 404
    assert request("/verify/stream", {"text": QUESTION}, origin="https://other.example")[0] == 403
    assert request("/verify/stream", {"text": QUESTION}, content_type="text/plain")[0] == 415


def test_pasted_text_is_not_truncated_before_server_validation():
    html = request("/")[2]
    assert b"maxlength" not in html.lower()
    assert request("/verify/stream", {"text": "x" * 8000 + "第二条声明"})[0] == 400


def test_default_http_port_accepts_browser_canonical_authority():
    assert request("/", host="127.0.0.1", origin="http://127.0.0.1", port=80)[0] == 200
    assert request("/", host="127.0.0.1", origin="http://127.0.0.1")[0] == 403


def test_demo_refuses_unusable_header_tokens(monkeypatch):
    import service.__main__ as demo

    for value in ("中文", " key", "line\nbreak", "\t"):
        monkeypatch.setenv(api.TOKEN_ENV, value)
        with pytest.raises(SystemExit, match="ASCII"):
            demo.check_browser_token()
    monkeypatch.setenv(api.TOKEN_ENV, "valid-key")
    assert demo.check_browser_token() is None


def test_stream_matches_claims_to_exact_evidence_including_missing_entries():
    payload = {"text": "贵州茅台 2023 年毛利率 91.96%，表现出色，流动比率 4.62"}
    final = json.loads(request("/verify/stream", payload)[2].splitlines()[-1])
    expected = api.verify_endpoint(payload)[1]
    assert final["report"] == expected["report"]
    assert final["evidence"] == expected["evidence"]
    assert len(final["evidence"]) == 3
    assert final["evidence"][1] is None
    for n in (0, 2):
        snippet = final["evidence"][n]
        assert snippet and snippet in expected["page"]
        assert final["report"]["claims"][n]["answer"]["evidence"]["execution_hash"] in snippet


@pytest.mark.parametrize(("text", "canonical"), [
    ("\ufeff600519\t2023 年\u0085毛利率是多少？", "600519 2023 年 毛利率是多少？"),
    ("不存在\u001f的公司\u001c2023 年\n毛利率是多少？", "不存在 的公司 2023 年 毛利率是多少？"),
])
def test_question_digest_in_the_appendix_covers_the_normalized_question_even_on_refusal(text, canonical):
    result = json.loads(request("/verify/stream", {"text": text})[2].splitlines()[-1])
    answer = result["report"]["answer"]
    expected = sha256(canonical.encode("utf-8")).hexdigest()
    assert " ".join(answer["question"].split()) == canonical
    assert answer["question_sha256"] == expected
    assert "\n      这次提问的指纹\n      ↳ " + expected + "\n" in result["page"]


def test_claim_digest_covers_the_inherited_subject_and_period_not_just_the_pasted_value():
    payload = {"text": "600519 2023年毛利率91.96%，归母净利率50.6%，宁德时代毛利率22.9%"}
    result = json.loads(request("/verify/stream", payload)[2].splitlines()[-1])
    _, inherited, refused = result["report"]["claims"]
    assert inherited["inherited"] and refused["answer"]["refused"]
    for pos, (claim, question) in enumerate([
        (inherited, "600519 2023年 归母净利率50.6%"), (refused, "2023年 宁德时代毛利率22.9%"),
    ], 1):
        expected = sha256(question.encode("utf-8")).hexdigest()
        assert claim["answer"]["question_sha256"] == expected
        assert expected in result["evidence"][pos] and expected in result["page"]


def test_stream_question_and_coverage_limit():
    coverage = json.loads(request("/coverage")[2])
    assert coverage["max_bytes"] == api.MAX_VERIFY_BYTES
    assert "max_bytes" not in api.coverage_endpoint()[1]
    payload = {"text": QUESTION}
    final = json.loads(request("/verify/stream", payload)[2].splitlines()[-1])
    assert final["report"]["answer"]["metric_id"] == "gross_profit_margin"
    assert final["evidence"] == []


def test_wrapped_units_and_independent_lines_are_kept_in_sync():
    payload = {"text": "600519 2023 年流动比率4.62\n%\n毛利率91.96%"}
    expected = api.verify_endpoint(payload)[1]
    status, _, raw = request("/verify/stream", payload)
    assert status == 200
    result = json.loads(raw.splitlines()[-1])
    assert result["report"] == expected["report"]
    first, second = result["report"]["claims"]
    assert (first["verdict"], second["verdict"]) == ("INCONSISTENT", "CONSISTENT")
    assert len(result["evidence"]) == 2


def test_local_catalog_lists_registry_names_without_contacting_models(monkeypatch):
    monkeypatch.setattr(api, "_provider", lambda: pytest.fail("只读指标目录不调用模型"))
    monkeypatch.setenv(api.TOKEN_ENV, "local")
    assert request("/metrics")[0] == 401
    assert request("/metrics", key="local", host="other.example")[0] == 403
    code, _, raw = request("/metrics", key="local")
    assert code == 200
    catalog = json.loads(raw)
    definitions = api._registry().definitions
    assert len(catalog) == len(definitions) > 0
    for entry in catalog:
        metric = definitions[entry["id"]]
        assert entry["name"] == metric.display_name
        assert entry["version"] == metric.version
        assert entry["aliases"] == list(metric.aliases)


def test_non_streaming_verify_has_the_same_indexed_evidence_as_the_workbench():
    payload = {"text": "600519 2023年毛利率91.96%，表现良好，净利率50.6%"}
    expected = api.verify_endpoint(payload)[1]
    streamed = json.loads(request("/verify/stream", payload)[2].splitlines()[-1])
    assert expected == streamed
    first, gap, last = expected["evidence"]
    assert gap is None
    assert first in expected["page"] and last in expected["page"]


def test_formal_coverage_offers_the_same_optional_definitions_without_running_queries(monkeypatch):
    monkeypatch.setattr(api, "_provider", lambda: pytest.fail("目录不调用模型"))
    monkeypatch.setattr(api, "_pick_source", lambda: pytest.fail("目录不查询具体指标"))
    original = api.cov.summary()
    status, body = api.coverage_endpoint()
    assert status == 200 and {k: body[k] for k in original} == original
    entries = body["metrics"]
    assert entries and entries == json.loads(request("/metrics")[2])
    registry = api._registry()
    assert {entry["id"] for entry in entries} == set(registry.definitions)
    for entry in entries:
        assert set(entry) == {"id", "name", "version", "aliases"}
        for name in (entry["name"], *entry["aliases"]):
            assert registry.by_alias[name] == entry["id"]


def test_catalog_does_not_expose_mutable_registry_state():
    first = api.coverage_endpoint()[1]["metrics"]
    first[0]["aliases"].append("fake-alias")
    first[0]["name"] = "fake-name"
    second = api.coverage_endpoint()[1]["metrics"]
    assert "fake-alias" not in second[0]["aliases"]
    assert second[0]["name"] != "fake-name"


@pytest.mark.parametrize("error", [ValueError("别名冲突"), OSError("读取错误")])
def test_unavailable_optional_catalog_preserves_the_coverage_boundary(monkeypatch, error):
    def broken():
        raise error

    monkeypatch.setattr(api, "_registry", broken)
    original = api.cov.summary()
    status, data = api.coverage_endpoint()
    assert status == 200 and data["rows"] == original["rows"] and data["counts"] == original["counts"]
    assert original["notice"] in data["notice"] and "暂不可用" in data["notice"]
    assert data["metrics"] == []
    assert json.loads(request("/metrics")[2]) == []
    assert str(error) not in data["notice"]


def test_unavailable_registry_does_not_start_a_model_or_partial_stream(monkeypatch):
    def broken():
        raise ValueError("内部文件路径")

    monkeypatch.setattr(api, "_registry", broken)
    monkeypatch.setattr(api, "_provider", lambda: pytest.fail("服务不可用时不调用模型"))
    assert api.answer_endpoint({})[0] == api.verify_endpoint({})[0] == 400
    status, headers, raw = request("/verify/stream", {"text": QUESTION})
    assert headers.get_content_type() == "application/json"
    for code, result in (
        (status, json.loads(raw)), api.answer_endpoint({"question": QUESTION}),
        api.verify_endpoint({"text": QUESTION}),
    ):
        assert code == 503 and "暂不可用" in result["detail"]
        assert "内部文件路径" not in result["detail"] and "page" not in result
