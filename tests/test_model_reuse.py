"""同一份核查报告只归一一次相同的问题。模型在发送前替换为离线模拟。"""

from itertools import cycle
from unittest.mock import Mock

from service import api, model


PROVIDER = model.Provider("https://example.invalid", "fake", "test-only-secret")


def test_verify_reuses_alias_and_none_but_only_within_one_report(monkeypatch):
    monkeypatch.setattr(api.cov, "SOURCE_DIRS", (("real", api.REPO_ROOT / "data" / "extracted"),))
    monkeypatch.setattr(api, "_provider", lambda: PROVIDER)
    post = Mock(side_effect=cycle(["毛利率", "NONE"]))
    monkeypatch.setattr(model, "_post", post)
    payload = {"text": "600519 2023 年毛利水平为 92%。" * 2}

    for expected_calls, refused in [(1, False), (2, True)]:
        status, body = api.verify_endpoint(payload)
        assert status == 200 and "model_note" not in body
        first, second = body["report"]["claims"]
        assert first["verdict"] == second["verdict"]
        for claim in (first, second):
            answer = claim["answer"]
            assert answer["refused"] is refused
            if refused:
                assert answer["refusal"]["code"] == "METRIC_NOT_DEFINED"
            else:
                assert answer["evidence"]["metric_resolved_by"] == "model"
        assert post.call_count == expected_calls


def test_only_exact_repeats_survive_a_later_failure(monkeypatch):
    post = Mock(side_effect=["毛利率", model.ModelUnavailable("HTTP 503")])
    monkeypatch.setattr(model, "_post", post)
    asker = model.Asker(PROVIDER, ["毛利率"])
    assert asker("毛利 水平") == "毛利率"
    assert asker("毛利水平") == ""
    assert asker("毛利 水平") == "毛利率"
    assert asker("另一个指标") == ""
    assert asker.consulted and asker.error == "HTTP 503"
    assert post.call_count == 2


def test_unregistered_guess_reaches_parser_once_without_retaining_user_text(monkeypatch):
    question = "请核查这段模拟题面"
    echo = "上游回显" + question
    post = Mock(return_value=echo)
    monkeypatch.setattr(model, "_post", post)
    asker = model.Asker(PROVIDER, ["毛利率"])
    assert asker(question) == echo  # 第一次照旧交给 parse_intent 裁决。
    assert asker(question) == ""
    assert asker.error is None and post.call_count == 1
    assert question not in repr(vars(asker))


def test_reuse_does_not_reset_deadline_or_admit_a_late_reply(monkeypatch):
    now = 0.0
    monkeypatch.setattr(model, "monotonic", lambda: now)

    def slow_post(provider, system, user):
        nonlocal now
        now += model.TIMEOUT_S * 0.6
        return "毛利率"

    monkeypatch.setattr(model, "_post", slow_post)
    asker = model.Asker(PROVIDER, ["毛利率"])
    assert asker("已及时收到") == "毛利率"
    assert asker("已及时收到") == "毛利率"
    assert asker("未及时收到") == "" and asker.error
    assert asker("未及时收到") == ""
    assert asker("已及时收到") == "毛利率"
