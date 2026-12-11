"""自一段原文到最终判定，覆盖曾被误判成等值的声明。"""
from decimal import Decimal
from pathlib import Path

import pytest

from agent.verify import stated_value
from eval.freeze import _pregate_verify_case
from service import api


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(api, "_provider", lambda: None)


def claims(text):
    status, body = api.verify_endpoint({"text": "600519 2023 年" + text})
    assert status == 200
    return body["report"]["claims"]


def test_preserve_newline_boundaries_in_service_and_freeze():
    text = "600519 2023 年毛利率  91.96%\r\n\n归母净利率 50.6%"
    first, second = claims(text.split("年")[1])
    assert first["verdict"] == "CONSISTENT"
    assert "600519" in second["inherited"] and "2023" in second["inherited"]
    assert second["stated_text"] == "50.6%"
    case = {"conclusion": text, "expected": {"read_as": "STATEMENT",
            "claims": [{"text": c["text"], "verdict": c["verdict"]} for c in (first, second)]}}
    assert not _pregate_verify_case(Path("lines.yaml"), case)


@pytest.mark.parametrize("sign", ["−", "负", "－", "- ", "负 "])
def test_explicit_minus_cannot_turn_positive(sign):
    claim, = claims("毛利率为" + sign + "91.96%")
    assert claim["stated_text"] == sign + "91.96%"
    assert Decimal(claim["stated_value"]) == Decimal("-0.9196")
    assert claim["verdict"] == "INCONSISTENT"


@pytest.mark.parametrize("number", [".9196", "0.9196", "919.6‰", "９１．９６％"])
def test_equivalent_ratios(number):
    claim, = claims("毛利率为 " + number)
    assert Decimal(claim["stated_value"]) == Decimal("0.9196")
    assert claim["verdict"] == "CONSISTENT"


def test_six_digit_decimal_is_preserved():
    value = stated_value("毛利率为 0.919649")
    assert value.value == Decimal("0.919649")
    assert value.tolerance == Decimal("0.0000005")


@pytest.mark.parametrize("fragment", [
    "超过90%", "不低于91.96%", "≥ 91.96%", "不等于91.96%", "不是91.96%",
    "低于92%", "91.96%以上", "至少90%", "<92%", "≠91.96%", "（91.96%）",
    "91.96%以下", "91.96%以内", "大于90%", "为91.96%至", "!= 91.96%",
])
def test_only_simple_equality_can_be_compared(fragment):
    claim, = claims("毛利率" + fragment)
    assert claim["verdict"] == "NOT_COVERED"
    assert "等值" in claim["reason"]


@pytest.mark.parametrize("fragment", [
    "毛利率0.9196元", "毛利率0.9196天", "营运资金91.96%", "毛利率91.96bp",
    "毛利率91.96万股", "毛利率91.96万元", "毛利率0.9196美元",
])
def test_incompatible_units(fragment):
    claim, = claims(fragment)
    assert claim["verdict"] == "NOT_COVERED"
    assert "单位" in claim["reason"]


@pytest.mark.parametrize("period", ["上半年", "三季度", "第三季度", "q3", "H1", "3月"])
def test_non_annual_heading_blocks_silent_annual_inheritance(period):
    report = claims(period + "，毛利率91.96%，2023 年毛利率91.96%")
    assert report[-2]["verdict"] == "NOT_COVERED"
    assert "期间" in report[-2]["reason"]
    assert report[-1]["verdict"] == "CONSISTENT"


def test_unknown_company_in_quarterly_context_cannot_reuse_previous_company():
    report = claims("毛利率91.96%，宁德时代 2023 年上半年毛利率 32%，2023 年毛利率91.96%")
    assert report[-1]["verdict"] == "NOT_COVERED"
    assert "600519" not in report[-1]["asked"]
