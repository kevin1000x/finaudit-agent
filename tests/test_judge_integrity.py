"""只动合成题和临时目录，核对判分需要的机读字段与冻结清单。"""

import hashlib
import shutil
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from agent.answer import Answer
from eval import run
from eval.attribution import Attribution, LAYER_COMPUTATION, LAYER_DEFINITION, LAYER_INTENT
from semantic_layer.resolve import Refusal, RefusalCode


SAMPLE = Path(__file__).resolve().parents[1] / "eval" / "testdata" / "sample-suite"


@pytest.fixture
def case():
    return {
        "id": "sample", "category": "C3",
        "expected": {"metric_id": "m", "metric_version": 2, "entity": "900001",
                     "period": 2023, "value": 0.25, "required_flag": "restated"},
        "judging": {"refusal_expected": False},
    }


@pytest.fixture
def answer():
    return Answer(
        "合成题", "hash", metric_id="m", metric_version=2,
        entity="900001", period=2023, flags=["restated"], value=Decimal("0.25"),
    )


@pytest.mark.parametrize("field,wrong", [
    ("entity", "900002"), ("entity", None), ("period", 2022), ("period", None),
])
def test_right_number_for_wrong_subject_or_period_fails(case, answer, field, wrong):
    assert run.judge_answer_case(case, answer).status == run.PASS
    result = run.judge_answer_case(case, replace(answer, **{field: wrong}))
    assert result.status == run.FAIL
    assert result.layers == [LAYER_INTENT] and field in result.attribution_basis


def test_only_activated_flags_fulfill_required_flag(case, answer):
    answer = replace(answer, deferred_flags=["restated"], flags=["other"])
    result = run.judge_answer_case(case, answer)
    assert result.status == run.FAIL
    assert result.layers == [LAYER_DEFINITION] and "required_flag" in result.attribution_basis
    assert "restated" in result.detail
    del case["expected"]["required_flag"]
    assert run.judge_answer_case(case, answer).status == run.PASS


@pytest.mark.parametrize("changes,kind", [
    ({"entity": "900002"}, "WRONG_ENTITY"),
    ({"period": 2022}, "WRONG_PERIOD"),
    ({"flags": []}, "MISSING_FLAG"),
])
def test_field_failures_use_shared_attribution(case, answer, changes, kind, monkeypatch):
    def replacement(failure, answer=None):
        return Attribution(("代替层",), failure.name)

    monkeypatch.setattr(run, "attribute", replacement)
    result = run.judge_answer_case(case, replace(answer, **changes))
    assert result.status == run.FAIL
    assert result.layers == ["代替层"]
    assert result.attribution_basis == kind


@pytest.mark.parametrize("value", [
    Decimal("NaN"), float("inf"), "-Infinity", "未知", "1e9999999", True,
])
def test_invalid_numbers_fail_without_aborting_evaluation(case, answer, value):
    result = run.judge_answer_case(case, replace(answer, value=value))
    assert result.status == run.FAIL
    assert result.layers == [LAYER_COMPUTATION]
    assert "数值校验" in result.detail


@pytest.mark.parametrize("tolerance", [
    {"abs": "Infinity"}, {"rel": "NaN"}, {"abs": -1}, {"abs": "未知"},
])
def test_invalid_tolerance_cannot_admit_number(case, answer, tolerance):
    case["expected"]["tolerance"] = tolerance
    assert run.judge_answer_case(case, answer).status == run.FAIL


@pytest.mark.parametrize("target,tolerance,boundary", [
    ("0", {"abs": "1"}, "1"),
    ("5", {"rel": "0.2"}, "6"),
    ("-5", {"rel": "0.2"}, "-6"),
])
def test_never_round_an_out_of_bounds_answer_onto_the_boundary(
    case, answer, target, tolerance, boundary,
):
    case["expected"].update(value=target, tolerance=tolerance)
    at_limit = replace(answer, value=Decimal(boundary))
    outside = replace(answer, value=Decimal(boundary + ".00000000000000000000000000001"))
    assert run.judge_answer_case(case, at_limit).status == run.PASS
    assert run.judge_answer_case(case, outside).status == run.FAIL


@pytest.mark.parametrize("extreme", ["1e99999999999", "1e-99999999999"])
def test_extreme_exponents_rejected_before_scaling(case, answer, extreme):
    case["expected"]["tolerance"] = {"abs": extreme}
    result = run.judge_answer_case(case, answer)
    assert result.status == run.FAIL
    assert "数值校验" in result.detail


def test_c2_requires_expected_refusal_code():
    case = {"id": "sample", "category": "C2", "judging": {"refusal_expected": True}}
    outcome = Refusal(RefusalCode.METRIC_NOT_DEFINED, "未登记")
    result = run.judge_refusal_case(case, outcome, Refusal)
    assert result.status == run.FAIL
    assert "拒答码" in result.detail
    case["expected"] = {"refusal_code": "METRIC_NOT_DEFINED"}
    assert run.judge_refusal_case(case, outcome, Refusal).status == run.PASS


@pytest.mark.parametrize("mixed", [False, True])
def test_verify_cases_rejected_before_any_scoring(tmp_path, monkeypatch, capsys, mixed):
    suite = tmp_path / "sample"
    if mixed:
        shutil.copytree(SAMPLE, suite)
    else:
        (suite / "cases").mkdir(parents=True)
    case = suite / "cases" / "V.yaml"
    case.write_bytes(b"id: V\ncategory: V1\nconclusion: x\n")
    digest = hashlib.sha256(case.read_bytes()).hexdigest()
    with (suite / "SHA256SUMS").open("a", encoding="utf-8") as f:
        f.write(f"{digest} *cases/V.yaml\n")
    assert run.verify_freeze(suite) == (True, [])

    monkeypatch.setattr(run, "EVAL_ROOT", tmp_path)
    out = tmp_path / "results"
    assert run.main(["--suite", suite.name, "--report", str(out)]) != 0
    assert "eval.verify_run" in capsys.readouterr().err
    assert not out.exists()
    with pytest.raises(ValueError, match="eval.verify_run"):
        run.run_suite(suite, "C2")


@pytest.mark.parametrize("code", ["UNIT_SCALE_MISMATCH", "", None, ["UNAVAILABLE"]])
def test_unknown_refusal_code_cannot_pass_even_if_declared(case, answer, code):
    case["judging"]["accept_refusal_with_code"] = code
    refused = replace(answer, value=None, refusal={"code": code})
    result = run.judge_answer_case(case, refused)
    assert result.status == run.FAIL
    assert result.layers and "拒答码" in result.detail


def test_only_the_explicitly_permitted_valid_refusal_can_pass(case, answer, monkeypatch):
    case["judging"]["accept_refusal_with_code"] = "UNDEFINED_CONDITION_HIT"
    refused = replace(answer, value=None, refusal={"code": "UNDEFINED_CONDITION_HIT"})
    accepted = run.judge_answer_case(case, refused)
    assert accepted.status == run.PASS
    monkeypatch.setattr(run, "_EXPECTED", {case["id"]: case["expected"]})
    assert run._value_hits([accepted], {case["id"]: refused}) == (0, 1)
    unexpected = replace(refused, refusal={"code": "INTENT_INCOMPLETE"})
    assert run.judge_answer_case(case, unexpected).status == run.FAIL


def test_invalid_code_does_not_abort_suite(monkeypatch):
    from agent import answer as module

    bad = Answer("合成题", "hash", refusal={"code": "UNKNOWN"})
    monkeypatch.setattr(module, "answer_question", lambda *args, **kwargs: bad)
    report = run.run_suite(SAMPLE)
    assert report["counts"]["failed"] == 2
    assert all("拒答码" in r["detail"] for r in report["results"])


def test_refused_answer_with_numeric_value_is_not_a_valid_refusal(monkeypatch):
    from agent import answer as module

    bad = Answer("合成题", "hash", value=0, refusal={"code": "METRIC_NOT_DEFINED"})
    monkeypatch.setattr(module, "answer_question", lambda *args, **kwargs: bad)
    report = run.run_suite(SAMPLE)
    assert report["counts"]["failed"] == 2


def test_unlisted_fixture_rejected_before_execution(tmp_path, monkeypatch, capsys):
    suite = tmp_path / "sample"
    shutil.copytree(SAMPLE, suite)
    manifest = suite / "SHA256SUMS"
    original = manifest.read_text(encoding="utf-8")
    manifest.write_text("".join(line for line in original.splitlines(True)
                                if "fixtures/" not in line), encoding="utf-8")
    monkeypatch.setattr(run, "EVAL_ROOT", tmp_path)
    monkeypatch.setattr(run, "run_suite", lambda *a, **kw: pytest.fail("夹具未校验就执行"))
    assert run.main(["--suite", "sample"]) != 0
    assert "fixtures/sample.yaml" in capsys.readouterr().err
    manifest.write_text(original, encoding="utf-8")
    assert run.verify_freeze(suite) == (True, [])
