"""每道核查题对应一次 /verify 请求，包括分行、模型预算与故障范围。"""

import pytest
import yaml

from agent import verify
from eval.verify_run import EVAL_ROOT, judge_case, main, render, run_suite
from service import api, model


ALIAS = "600519 2023 年的毛利率是多少？"
UNKNOWN = "600519 2023 年的毛利水平是多少？"


def _suite(root, *texts):
    cases = root / "cases"
    cases.mkdir()
    for i, text in enumerate(texts):
        case = {
            "id": str(i), "category": "V1", "conclusion": text,
            "expected": {"read_as": "QUESTION", "claims": []},
        }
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


def test_answer_suite_rejected_without_scoring_or_writing(tmp_path, capsys):
    code = main(["--suite", "testdata/sample-suite", "--report", str(tmp_path)])
    output = capsys.readouterr()
    assert code != 0 and "核查题" in output.err and "S-C2-001.yaml" in output.err
    assert not output.out and not list(tmp_path.iterdir())


@pytest.mark.parametrize("invalid", [
    {"id": "0"},
    {"category": "C2"},
    {"conclusion": None},
    {"conclusion": "   "},
    {"conclusion": "数" * (api.MAX_VERIFY_BYTES // 3 + 1)},
    {"expected": {"read_as": "OTHER"}},
    {"expected": {"read_as": "STATEMENT", "claims": ["无效判据"]}},
    {"expected": {"read_as": "QUESTION", "claims": [], "answer": ["无效判据"]}},
])
def test_bad_last_case_rejected_before_first_model_call(tmp_path, invalid):
    suite = _suite(tmp_path, UNKNOWN, ALIAS)
    last = suite / "cases" / "1.yaml"
    case = yaml.safe_load(last.read_text(encoding="utf-8"))
    last.write_text(yaml.safe_dump(case | invalid), encoding="utf-8")
    # 首题需要归一。若读一题跑一题，_offline 会先报意外调用模型。
    with pytest.raises(ValueError, match="1.yaml"):
        run_suite(suite)


@pytest.mark.parametrize("case_id", ["V-015", "V-027"])
def test_question_requires_an_answer_even_for_a_refusal(case_id):
    path = EVAL_ROOT / "frozen-04" / "cases" / f"{case_id}.yaml"
    case = yaml.safe_load(path.read_text(encoding="utf-8"))
    empty = verify.VerifyReport(text=case["conclusion"], read_as=verify.ReadAs.QUESTION)
    result = judge_case(case, empty)
    assert not result["passed"] and any("答案" in p for p in result["problems"])


def test_timeout_before_first_attempt_does_not_count_as_call(monkeypatch, tmp_path):
    monkeypatch.setattr(model, "TIMEOUT_S", 0)
    report = run_suite(_suite(tmp_path, UNKNOWN))
    result, = report["results"]
    assert not result["model_consulted"] and "超时" in result["model_note"]
    assert not report["model_wired"]
    assert "未调用" in report["model_note"] and "超时" in report["model_note"]


@pytest.mark.parametrize("bad", [
    {"refused": "false"},
    {"refused": 0},
    {"inherited": True},
    {"inherited": "/"},
    {"inherited": "600/20"},
    {"not_inherited": [None]},
])
def test_no_coercion_of_refusal_or_context_expectations(tmp_path, bad):
    suite = _suite(tmp_path, UNKNOWN, ALIAS)
    last = suite / "cases" / "1.yaml"
    case = yaml.safe_load(last.read_text(encoding="utf-8"))
    if "refused" in bad:
        case["expected"].update(bad)
    else:
        case["conclusion"] = "毛利率 91%"
        case["expected"] = {"read_as": "STATEMENT", "claims": [
            {"text": case["conclusion"], "verdict": "NOT_COVERED", **bad}
        ]}
    last.write_text(yaml.safe_dump(case), encoding="utf-8")
    with pytest.raises(ValueError, match="1.yaml"):
        run_suite(suite)


def test_splitter_regression_is_scored_as_failure_not_rejected(tmp_path, monkeypatch):
    text = "600519 2023 年毛利率 91.96%。归母净利率 50.6%"
    suite = _suite(tmp_path, text)
    path = suite / "cases" / "0.yaml"
    case = yaml.safe_load(path.read_text(encoding="utf-8"))
    case["expected"] = {"read_as": "STATEMENT", "claims": [
        {"text": s, "verdict": "CONSISTENT"} for s in text.split("。")
    ]}
    path.write_text(yaml.safe_dump(case), encoding="utf-8")
    monkeypatch.setattr(verify, "split_segments", lambda value: [value])
    result, = run_suite(suite)["results"]
    assert not result["passed"] and any("切分" in issue for issue in result["problems"])


@pytest.mark.parametrize("code, value", [("UNAVAILABLE", "465"), ("JUNK", None)])
def test_broken_refusal_is_not_a_valid_answer(code, value):
    from agent.answer import Answer

    case = {"expected": {"read_as": "QUESTION", "refused": True, "claims": []}}
    report = verify.VerifyReport("问题", verify.ReadAs.QUESTION,
                                 answer=Answer("问题", "", value=value, refusal={"code": code}))
    assert not judge_case(case, report)["passed"]
