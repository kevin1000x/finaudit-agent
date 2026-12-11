"""服务可选模型的传输边界。使用内存响应，不与真实上游建立连接。"""

import io
import json
import socket
import urllib.request

import pytest

from service import api, model


PROVIDER = model.Provider("https://example.invalid/v1", "fake", "test-only-private")
QUESTION = "600519 2023 年的毛利水平是多少"


def _reply(*choices):
    return io.BytesIO(json.dumps({"choices": choices}, ensure_ascii=False).encode())


def _choice(text="毛利率", **extra):
    return {"message": {"content": text}, **extra}


@pytest.fixture(autouse=True)
def local_only(monkeypatch):
    monkeypatch.setattr(api, "_provider", lambda: PROVIDER)
    monkeypatch.setattr(socket, "create_connection", lambda *_a, **_k: pytest.fail("意外访问网络"))


@pytest.mark.parametrize("choices", [
    [_choice(finish_reason="length")],
    [_choice(finish_reason=None)],
    [_choice(), _choice("净利率")],
    [{"message": {"role": "user", "content": "毛利率"}}],
    [{"message": {"refusal": "ignored", "content": "毛利率"}}],
    [{"message": {"tool_calls": [{}], "content": "毛利率"}}],
    [{"message": {"function_call": {"name": "ignored"}, "content": "毛利率"}}],
    [_choice("current\nratio")],
    [_choice(["毛利率"])],
    [_choice(None)],
    [_choice("   ")],
])
def test_incomplete_or_malformed_choice_cannot_select_an_alias(monkeypatch, choices):
    monkeypatch.setattr(model, "_open", lambda *_a, **_k: _reply(*choices))
    status, body = api.answer_endpoint({"question": QUESTION})
    assert status == 200 and body["answer"]["refused"]
    assert body["answer"]["refusal"]["code"] == "METRIC_NOT_DEFINED"
    assert body.get("model_note") and "ignored" not in body["model_note"]


@pytest.mark.parametrize("extra", [{}, {"finish_reason": "stop"}])
def test_valid_choice_with_optional_finish_reason(monkeypatch, extra):
    monkeypatch.setattr(model, "_open", lambda *_a, **_k: _reply(_choice(**extra)))
    status, body = api.answer_endpoint({"question": QUESTION})
    assert status == 200 and not body["answer"]["refused"]
    assert body["answer"]["evidence"]["metric_resolved_by"] == "model"
    assert "model_note" not in body


def test_broken_unicode_and_malformed_url_are_contained(monkeypatch):
    for provider, question in [
        (PROVIDER, QUESTION + chr(0xD800)),
        (model.Provider("bad-endpoint", "fake", "test-only-private"), QUESTION),
    ]:
        monkeypatch.setattr(api, "_provider", lambda: provider)
        status, body = api.answer_endpoint({"question": question})
        assert status == 200 and body["answer"]["refused"]
        assert body.get("model_note") and provider.base_url not in body["model_note"]
        assert provider.api_key not in body["model_note"]


def test_provider_secret_not_in_repr_or_redirect(monkeypatch):
    requests = []

    def fake_open(req, timeout):
        requests.append(req)
        return _reply(_choice("NONE"))

    monkeypatch.setattr(model, "_open", fake_open)
    asker = model.Asker(PROVIDER, ["毛利率"])
    assert asker(QUESTION) == "" and not asker.error
    req, = requests
    assert req.get_header("Authorization") == "Bearer " + PROVIDER.api_key
    redirected = urllib.request.HTTPRedirectHandler().redirect_request(
        req, None, 302, "", {}, "https://other.invalid/")
    assert not redirected.has_header("Authorization")
    assert PROVIDER.api_key not in repr(PROVIDER)


def test_redirected_response_not_accepted(monkeypatch):
    response = _reply(_choice())
    response.url = "https://other.invalid/"
    monkeypatch.setattr(model, "_open", lambda *_a, **_k: response)
    asker = model.Asker(PROVIDER, ["毛利率"])
    assert asker(QUESTION) == ""
    assert asker.error and response.url not in asker.error


def test_size_bound_applies_before_json_parsing(monkeypatch):
    response = io.BytesIO(_reply(_choice()).getvalue() + b" " * (2 * 1024 * 1024))
    monkeypatch.setattr(model, "_open", lambda *_a, **_k: response)
    asker = model.Asker(PROVIDER, ["毛利率"])
    assert asker(QUESTION) == "" and asker.error
    assert response.closed


def test_provider_failure_short_circuits_remaining_claims(monkeypatch):
    calls = []

    def fail(req, timeout):
        calls.append(req)
        raise TimeoutError(PROVIDER.api_key)

    monkeypatch.setattr(model, "_open", fail)
    asker = model.Asker(PROVIDER, ["毛利率"])
    assert asker(QUESTION) == ""
    assert asker("另一个问题") == ""
    assert asker.error and PROVIDER.api_key not in asker.error
    assert len(calls) == 1


def test_request_budget_is_shared_and_late_results_are_discarded(monkeypatch):
    now = [100.0]
    calls = []

    def late(req, timeout):
        calls.append(timeout)
        now[0] += model.TIMEOUT_S * 0.6
        return _reply(_choice())

    monkeypatch.setattr(model, "monotonic", lambda: now[0], raising=False)
    monkeypatch.setattr(model, "_open", late)
    asker = model.Asker(PROVIDER, ["毛利率"])
    assert asker(QUESTION) == "毛利率"
    assert asker("另一条") == "" and asker.error
    assert asker("第三条") == ""
    assert len(calls) == 2 and 0 < calls[1] < calls[0]


@pytest.mark.parametrize("raw", [
    b'{"choices":[{"message":{"content":"current ratio","content":"quick ratio"}}]}',
    b'{"choices":[{"message":{"content":"quick ratio"}}],"ignored":"\xff"}',
    b'{"choices":[{"message":{"content":"quick ratio"}}],"error":{"message":"private"}}',
])
def test_reject_ambiguous_or_corrupt_envelope(monkeypatch, raw):
    monkeypatch.setattr(model, "_open", lambda *_a, **_k: io.BytesIO(raw))
    asker = model.Asker(PROVIDER, ["current ratio", "quick ratio"])
    assert asker(QUESTION) == ""
    assert asker.error and "private" not in asker.error


@pytest.mark.parametrize(("status", "unread"), [(206, 0), (200, 10)])
def test_partial_http_body_cannot_answer_even_with_valid_json_prefix(monkeypatch, status, unread):
    response = _reply(_choice())
    response.status = status
    # HTTPResponse.read1 在提前 EOF 时保留未读的 Content-Length。
    response.length = unread
    monkeypatch.setattr(model, "_open", lambda *_a, **_k: response)
    asker = model.Asker(PROVIDER, ["毛利率"])
    assert asker(QUESTION) == "" and asker.error


def test_normalization_budget_resets_between_requests(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(model, "monotonic", lambda: now[0])
    expired = model.Asker(PROVIDER, ["毛利率"])
    now[0] += model.TIMEOUT_S
    assert expired(QUESTION) == "" and expired.error
    assert not expired.consulted
    monkeypatch.setattr(model, "_open", lambda *_a, **_k: _reply(_choice()))
    assert model.Asker(PROVIDER, ["毛利率"])(QUESTION) == "毛利率"


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("same_url", [True, False])
def test_redirect_closed_before_reading_or_resending(monkeypatch, code, same_url):
    """通过 urllib 的真实处理链，只在 HTTPS 发送层替换成内存响应。"""
    endpoint = PROVIDER.base_url + "/chat/completions"
    target = endpoint if same_url else "https://other.invalid/secret"
    methods = []
    reads = []

    class Redirect(io.BytesIO):
        msg = "private response"

        def info(self):
            return {"location": target}

        def read(self, *args):
            reads.append("read")
            return super().read(*args)

        def read1(self, *args):
            reads.append("read1")
            return super().read1(*args)

    redirect = Redirect(b"private response")
    redirect.code = code

    def send(self, req):
        methods.append(req.get_method())
        if len(methods) == 1:
            return redirect
        # 若自动跟随，即使第二次 GET 给出了有效别名，也不可采纳。
        reply = _reply(_choice())
        reply.code = 200
        reply.msg = "OK"
        reply.url = target
        reply.info = lambda: {}
        return reply

    monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", send)
    asker = model.Asker(PROVIDER, ["毛利率"])
    result = asker(QUESTION)
    assert methods == ["POST"]
    assert redirect.closed and reads == []
    assert result == "" and asker.error
    for secret in [PROVIDER.api_key, target, endpoint, QUESTION, "private response"]:
        assert secret not in asker.error
