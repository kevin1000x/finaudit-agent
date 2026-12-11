"""每道核查题对应一次 /verify 请求，包括分行、模型预算与故障范围。"""

import pytest
import yaml

from agent import verify
from eval.verify_run import render, run_suite
from service import api, model


ALIAS = "600519 2023 年的毛利率是多少？"
UNKNOWN = "600519 2023 年的毛利水平是多少？"


def _suite(root, *texts):
    cases = root / "cases"
    cases.mkdir()
    for i, text in enumerate(texts):
        case = {"id": str(i), "conclusion": text, "expected": {"read_as": "QUESTION"}}
        (cases / f"{i}.yaml").write_text(yaml.safe_dump(case), encoding="utf-8")
    return root


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    monkeypatch.setattr(api, "_provider", lambda: model.Provider("https://example.invalid", "x", "y"))
    monkeypatch.setattr(model, "ask", lambda *a, **kw: pytest.fail("意外调用模型"))


def test_case_preserves_line_boundaries_for_read_input(monkeypatch, tmp_path):
    text = "600519  2023 年毛利率 91.96%\r\n归母净利率 50.6%\n"
    seen = []
    read = verify.read_input

    def record(raw, *args, **kwargs):
        seen.append(raw)
        return read(raw, *args, **kwargs)

    monkeypatch.setattr(verify, "read_input", record)
    result, = run_suite(_suite(tmp_path, text))["results"]
    assert seen == [text]
    _, body = api.verify_endpoint({"text": text})
    assert result["segmentation"] == [c["text"] for c in body["report"]["claims"]]


def test_first_case_failure_cannot_poison_next_or_be_hidden_by_success(monkeypatch, tmp_path):
    replies = iter([None, "毛利率"])

    def ask(*args, **kwargs):
        if (reply := next(replies)) is None:
            raise model.ModelUnavailable("HTTP 503")
        return reply

    monkeypatch.setattr(model, "ask", ask)
    report = run_suite(_suite(tmp_path, UNKNOWN, UNKNOWN, ALIAS))
    failed, recovered, local = report["results"]
    assert failed["model_consulted"] and failed["model_note"] == "HTTP 503"
    assert recovered["model_consulted"] and recovered["model_note"] is None
    assert not local["model_consulted"] and local["model_note"] is None
    assert not report["model_wired"]
    assert "HTTP 503" in report["model_note"]
    assert "关掉说法归一" not in render(report)


def test_configured_but_not_consulted_cannot_establish_connectivity(tmp_path):
    report = run_suite(_suite(tmp_path, ALIAS))
    assert not report["model_wired"]
    assert "未调用" in report["model_note"]


def test_successful_call_and_alias_hit(monkeypatch, tmp_path):
    monkeypatch.setattr(model, "ask", lambda *a, **kw: "毛利率")
    report = run_suite(_suite(tmp_path, UNKNOWN, ALIAS))
    assert report["model_wired"] and report["model_note"] is None
    assert [r["model_consulted"] for r in report["results"]] == [True, False]


def test_unconfigured_model_stays_offline(monkeypatch, tmp_path):
    monkeypatch.setattr(api, "_provider", lambda: None)
    report = run_suite(_suite(tmp_path, UNKNOWN))
    assert not report["model_wired"] and report["model_note"] is None
    assert not report["results"][0]["model_consulted"]
