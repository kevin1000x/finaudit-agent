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


@pytest.mark.parametrize("period", [
    "上半年", "三季度", "第三季度", "q3", "H1", "3月", "1H", "３Ｑ", "2 q", "01/01-06/30",
    "9/30", "09-30", "01.01至06.30", "2023.01.01—2023.09.30",
    "截至09.30日", "截止 9.30", "09.30日", "09.30止", "截至9.30", "09.30",
])
def test_non_annual_heading_blocks_silent_annual_inheritance(period):
    report = claims(period + "，毛利率91.96%，2023 年毛利率91.96%")
    assert report[-2]["verdict"] == "NOT_COVERED"
    assert "期间" in report[-2]["reason"]
    assert report[-1]["verdict"] == "CONSISTENT"


def test_unknown_company_in_quarterly_context_cannot_reuse_previous_company():
    report = claims("毛利率91.96%，宁德时代 2023 年上半年毛利率 32%，2023 年毛利率91.96%")
    assert report[-1]["verdict"] == "NOT_COVERED"
    assert "600519" not in report[-1]["asked"]


@pytest.mark.parametrize("fragment, verdict, reference, interval, tolerance", [
    ("毛利率91.96%", "CONSISTENT", "91.964937%", "[91.955%, 91.965%]", "0.00005"),
    ("毛利率91.9600%", "INCONSISTENT", "91.964937%", "[91.95995%, 91.96005%]", "0.0000005"),
    ("净利率50.6%", "AMBIGUOUS_BASIS", "50.60075%", "[50.55%, 50.65%]", "0.0005"),
    ("流动比率4.0", "INCONSISTENT", "4.623892", "[3.95, 4.05]", "0.05"),
    ("营运资金1,764.7491亿元", "CONSISTENT", "1764.749063亿元",
     "[1764.74905亿元, 1764.74915亿元]", "5000"),
])
def test_compare_in_declared_unit_without_rounding_evidence(fragment, verdict, reference, interval, tolerance):
    claim, = claims(fragment)
    assert claim["verdict"] == verdict
    assert reference in claim["reason"]
    assert interval in claim["reason"]
    assert Decimal(claim["stated_tolerance"]) == Decimal(tolerance)
    if fragment.startswith("毛利率"):
        assert claim["answer"]["value"] == "0.9196493724135797573790928685"


def test_preserve_significant_digits_beyond_decimal_default_precision():
    num = "0.91964937241357975737909286851"
    claim, = claims("毛利率" + num)
    assert claim["stated_value"] == num
    assert claim["verdict"] == "INCONSISTENT"


def test_synthetic_visible_before_evidence_and_in_exported_report():
    _, body = api.verify_endpoint({"text": "900001 2023 年毛利率50.6%，贵州茅台2023年毛利率91.96%"})
    summary = body["page"].split("小计")[0]
    assert "合成" in summary.split("2. 贵州茅台")[0]
    assert "合成" not in summary.split("2. 贵州茅台")[1]
    assert "每一个能核的数都有人签过字" not in body["page"]


@pytest.mark.parametrize("title", ["宁德时代", "2023 年宁德时代", "宁德时代 2023 年", "某银行："])
def test_unrecognised_heading_cannot_inherit_previous_entity(title):
    report = claims("毛利率91.96%\n" + title + "\n毛利率91.96%")
    assert report[-1]["verdict"] == "NOT_COVERED"
    assert "600519" not in report[-1]["asked"]


@pytest.mark.parametrize("text, verdict", [
    ("营运资金1764.7491\n亿元", "CONSISTENT"),
    ("毛利率91.96\n %", "CONSISTENT"),
    ("流动比率4.62\r\n%", "INCONSISTENT"),
    ("流动比率4.0\n至5.0", "NOT_COVERED"),
    ("毛利率91.96%\n以上", "NOT_COVERED"),
    ("毛利率91.96%\n以下", "NOT_COVERED"),
    ("流动比率4.0~\n5.0", "NOT_COVERED"),
])
def test_line_wrapping_does_not_drop_qualifier(text, verdict):
    claim, = claims(text)
    assert claim["verdict"] == verdict


@pytest.mark.parametrize("unit", ["万美元", "万港元", "亿港元", "万以上", "bp", "元/股"])
def test_amount_never_overrides_the_registered_company(unit):
    _, body = api.verify_endpoint({"text": "贵州茅台 2019 年营运资金600309" + unit + "，毛利率91.96%"})
    first, second = body["report"]["claims"]
    assert first["stated_text"].startswith("600309")
    assert first["verdict"] == second["verdict"] == "NOT_COVERED"
    assert "600309" not in second["asked"]


def test_missing_field_does_not_claim_company_omission():
    status, body = api.verify_endpoint({"text": "贵州茅台 2023 年加权平均净资产收益率 44%"})
    assert status == 200
    reason = body["report"]["claims"][0]["reason"]
    assert "未核验" in reason
    assert "公司未披露" not in body["page"].split("小计")[0]


@pytest.mark.parametrize("alias", ["存货周转天数", "总资产周转率"])
def test_model_cannot_decide_verdict_by_unit(alias):
    from agent.verify import read_input, Verdict
    report = read_input("600519 2023 年营运效率 50天", api._registry(),
                        source=api._pick_source(), ask_model=lambda _: alias)
    claim, = report.claims
    assert claim.verdict is Verdict.AMBIGUOUS_BASIS
    if alias == "总资产周转率":
        assert "单位" in claim.reason


def test_sign_does_not_cross_a_masked_year():
    amount = stated_value("600519 毛利率 - 2023 年 10%")
    assert amount and amount.text == "10%"


@pytest.mark.parametrize("title", ["天齐锂业", "人福医药", "万华化学子公司", "元祖股份"])
def test_company_heading_is_not_a_wrapped_unit(title):
    report = claims(f"流动比率4.62\n{title}\n毛利率91.96%")
    assert report[0]["verdict"] == "CONSISTENT"
    assert report[-1]["verdict"] == "NOT_COVERED"


@pytest.mark.parametrize("unit", ["亿人民币", "亿元人民币", "亿左右", "亿元", "亿\n元"])
def test_amount_remains_scaled_before_qualifier(unit):
    claim, = claims("营运资金1764.75" + unit)
    assert claim["verdict"] == "CONSISTENT"
    assert Decimal(claim["stated_value"]) == Decimal("176475000000")


@pytest.mark.parametrize("suffix", ["亿\n美元", "亿 美元", "亿美元", "亿港币", "亿欧元"])
def test_foreign_currency_is_not_compared_to_yuan(suffix):
    claim, = claims("营运资金1764.75" + suffix)
    assert claim["verdict"] == "NOT_COVERED"
    assert "单位" in claim["reason"]


def test_wrapped_comparison_after_multiple():
    claim, = claims("流动比率4.0倍\n以上")
    assert claim["verdict"] == "NOT_COVERED"


def test_qualified_amount_does_not_become_another_company():
    _, body = api.verify_endpoint({"text": "贵州茅台 2019 年营运资金600309万左右，毛利率28.0%"})
    first, second = body["report"]["claims"]
    assert first["stated_text"] == "600309万"
    assert second["verdict"] == "NOT_COVERED"
    assert "600309" not in second["asked"]


def test_machine_readable_reason_agrees_with_report_on_field_gaps():
    _, body = api.verify_endpoint({"text": "600519 2023 年加权平均净资产收益率是多少？"})
    detail = body["report"]["answer"]["refusal"]["detail"]
    assert "未核验" in detail
    assert "公司未披露" not in detail


@pytest.mark.parametrize("fragment, expected", [
    ("流动比率4.62\n%不变", "INCONSISTENT"),
    ("营运资金1764.75\n亿元的规模", "CONSISTENT"),
    ("流动比率4.62元不变", "NOT_COVERED"),
    ("营运资金1764.75 亿 美元", "NOT_COVERED"),
    ("营运资金1764.75 亿\n美元", "NOT_COVERED"),
    ("营运资金1764.75 亿元人民币\n以上", "NOT_COVERED"),
])
def test_unit_boundaries_depend_on_context(fragment, expected):
    claim, = claims(fragment)
    assert claim["verdict"] == expected


@pytest.mark.parametrize("span", [
    "01/01-12/31", "1月1日至12月31日", "度（2023-01-01至2023-12-31）",
    "度（2023.01.01—2023.12.31）", "1-12月",
])
def test_a_complete_calendar_year_is_a_period_not_an_amount(span):
    _, reply = api.verify_endpoint({"text": "600519 2023 年" + span + "毛利率是多少？"})
    assert reply["report"]["read_as"] == "QUESTION"
    assert not reply["report"]["answer"]["refused"]
    claim, = claims(span + "毛利率91.96%")
    assert claim["stated_text"] == "91.96%"
    assert claim["verdict"] == "CONSISTENT"


@pytest.mark.parametrize("span", [
    "度（2022-01-01至2022-12-31）", "度（2022-01-01至2023-12-31）", "1/1-12/30",
    "07 / 01-12/31", "10.31 - 2023.12.31", "07/01-12/31", "7/1至12/31", "10.01-12.31", "4/01-2023/12/31", "10.31-2023.12.31",
    "度 3QFY23", "度截至20230930", "度（2023/01/01—2023/12/31）一季度",
])
def test_full_date_support_does_not_override_another_date(span):
    assert claims(span + "，毛利率91.96%")[-1]["verdict"] == "NOT_COVERED"


def test_an_explicit_closing_date_can_identify_a_year_end_balance():
    _, reply = api.verify_endpoint({"text": "600519 2023年12/31资产负债率是多少？"})
    assert reply["report"]["read_as"] == "QUESTION"
    assert not reply["report"]["answer"]["refused"]
    assert claims("12/31资产负债率17.98%")[0]["verdict"] == "AMBIGUOUS_BASIS"


@pytest.mark.parametrize("interval", [
    "流动比率4-5倍", "净利率10-20%", "营运资金约1.5-2.3亿元", "流动比率4.1至4.7倍",
])
def test_quantity_ranges_are_not_nonannual_dates(interval):
    first, second = claims(interval + "，毛利率91.96%")
    assert first["verdict"] == "NOT_COVERED"
    assert second["verdict"] == "CONSISTENT"


@pytest.mark.parametrize("fragment", [
    "毛利率2023年12.31%", "营运资金2023年12.31 亿元", "2023年毛利率1.01至12.31%",
    "流动比率2023年12.31", "流动比率2023年 12.31", "营运资金2023年20230930元",
    "营运资金2023年20230930.00元",
])
def test_annual_date_mask_does_not_swallow_declared_quantities(fragment):
    _, body = api.verify_endpoint({"text": "600519 " + fragment})
    assert body["report"]["read_as"] == "STATEMENT"
    claim, = body["report"]["claims"]
    assert claim["verdict"] == ("NOT_COVERED" if "至" in fragment else "INCONSISTENT")
