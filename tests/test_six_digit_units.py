"""表头和行内括号里有单位时，六位数既可能是数量，也可能是股票代码。"""

from decimal import Decimal

import pytest

from agent.intent import entity_codes
from service import api


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(api, "_provider", lambda: None)


def report(text):
    status, body = api.verify_endpoint({"text": text})
    assert status == 200
    return body["report"]


def codes(text):
    return [m[1] for m in entity_codes(text, api._registry())]


@pytest.mark.parametrize("label", [
    "营运资金（百万元）", "净营运资金（单位：百万元）为", "营运资金 (百万 元) ： ",
    "营运资金单位：百万元 ", "营运资金（人民币百万元）约为", "营运资金（以百万元计）",
    "营运资金是（金额单位：百万元）", "营运资金（百万元）为 +",
    "营运资金（百万元）达", "营运资金（百万元）达到",
])
def test_inline_label_between_metric_and_value(label):
    text = "600519 2023年" + label + "176475"
    assert codes(text) == ["600519"]
    [row] = report(text)["claims"]
    assert row["verdict"] in ("CONSISTENT", "AMBIGUOUS_BASIS"), row["reason"]
    assert row["answer"]["entity"] == "600519"
    assert row["text"] == text
    assert Decimal(row["stated_value"]) == Decimal("176475000000")
    assert Decimal(row["stated_tolerance"]) == Decimal("500000")


@pytest.mark.parametrize(("fragment", "value"), [
    ("营运资金（百万元）600519", "600519000000"),
    ("营运资金（单位：万元）600309", "6003090000"),
    ("毛利率（%）600519", "6005.19"),
    ("毛利率（%）是600519吗？", "6005.19"),
    ("毛利率600519（%）", "6005.19"),
    ("毛利率（单位：％）为600519", "6005.19"),
    ("毛利率（千分比）600519", "600.519"),
    ("毛利率（%）-600519", "-6005.19"),
    ("毛利率（‱）600519", "60.0519"),
    ("流动比率（倍）600519", "600519"),
])
def test_number_cannot_supply_a_missing_company_or_supersede_its_name(fragment, value):
    text = "2023年" + fragment
    assert not codes(text)
    [missing] = report(text)["claims"]
    assert missing["verdict"] == "NOT_COVERED" and missing["answer"]["refused"]
    [current] = report("贵州茅台" + text)["claims"]
    assert current["answer"]["entity"] == "600519"
    assert current["verdict"] == "INCONSISTENT"
    assert Decimal(current["stated_value"]) == Decimal(value)


@pytest.mark.parametrize("heading", ["单位：%", "单位：％", "（百分比）", "比例单位：%"])
def test_column_header_keeps_the_supplied_code_and_does_not_carry_the_value_as_an_entity(heading):
    data = report(heading + "\n600519 2023年毛利率600309，归母净利率50.6%")
    first, claim, following = data["claims"]
    assert first["verdict"] == "NOT_CHECKABLE"
    assert claim["verdict"] == "INCONSISTENT"
    assert Decimal(claim["stated_value"]) == Decimal("6003.09")
    assert claim["answer"]["entity"] == following["answer"]["entity"] == "600519"
    assert following["verdict"] == "CONSISTENT"


@pytest.mark.parametrize("text", [
    "600519（单位：万元）2023年营运资金是多少？", "单位：% 600519 2023年毛利率是多少？",
    "2023年营运资金600519", "2023年毛利率600519", "2023年毛利率（%）股票代码600519",
    "2023年毛利率（%）600519.SH", "毛利率（%）600519 2023年是多少？",
    "营运资金（百万元）600519 2023年是多少？", "2023年毛利率是多少？股票代码600519（%）",
    "2023年营运资金是多少？股票代码600519（百万元）",
])
def test_do_not_erase_an_explicit_code_or_a_bare_postposed_code(text):
    assert codes(text) == ["600519"]
    result = report(text)
    assert result["read_as"] == "QUESTION"
    assert result["answer"]["entity"] == "600519"


@pytest.mark.parametrize("text", [
    "毛利率（%）600519与600309 2023年", "单位：% 600519和600309 2023年毛利率",
    "营运资金（百万元）600519、600309 2023年", "2023年营运资金600519和600309",
])
def test_quantity_disambiguation_never_silently_drops_a_compared_stock(text):
    assert codes(text) == ["600519", "600309"]
    assert report(text)["answer"]["refused"]


@pytest.mark.parametrize("tail", ["（约数）", "左右", "附近", "上下", "以上", "以下", "以内", "以外"])
def test_a_numeric_note_or_comparison_is_not_a_company(tail):
    text = "600519 2023年营运资金（百万元）176475" + tail
    assert codes(text) == ["600519"]
    [claim] = report(text)["claims"]
    assert Decimal(claim["stated_value"]) == Decimal("176475000000")
    assert claim["verdict"] == ("NOT_COVERED" if tail.startswith("以") else "CONSISTENT")


@pytest.mark.parametrize(("label", "name"), [("百万元", "营运资金"), ("%", "毛利率")])
def test_identical_code_and_value_do_not_hide_a_change_of_report(label, name):
    rows = report(f"单位：{label}\n600309 2019年\n600519 2023年{name}600519")["claims"]
    assert rows[-1]["verdict"] == "NOT_COVERED"
    assert "允许的区间" not in rows[-1]["reason"]


@pytest.mark.parametrize("text", [
    "600519 2023年营运资金（百万元）为600309",
    "600519 2023年毛利率（%）为600309",
])
def test_explicit_quantity_does_not_switch_the_next_claim_to_another_company(text):
    claim, following = report(text + "，归母净利率50.6%")["claims"]
    assert claim["verdict"] == "INCONSISTENT"
    assert following["verdict"] == "CONSISTENT"
    assert claim["answer"]["entity"] == following["answer"]["entity"] == "600519"


@pytest.mark.parametrize("tail", [
    "（人民币）", "（约）", "（合并）左右", "（合并）整", "（四舍五入）", "（合并）", "(本期)", "整", ".", "．", "整（合并口径）",
    "（合并）（四舍五入）", "（本期，四舍五入）", " ( 四舍五入 ) .",
])
def test_display_notes_do_not_turn_a_value_into_a_company_for_the_next_claim(tail):
    text = "2023年营运资金（百万元）600519" + tail
    assert not codes(text)
    claim, following = report(text + "，归母净利率50.6%")["claims"]
    assert claim["verdict"] == following["verdict"] == "NOT_COVERED"
    assert not claim["answer"]["entity"] and not following["answer"]["entity"]
    assert claim["stated_text"] == "600519"

    first, second = report("600519 2023年营运资金（百万元）176475" + tail + "，归母净利率50.6%")["claims"]
    assert first["verdict"] == second["verdict"] == "CONSISTENT"
    assert first["answer"]["entity"] == second["answer"]["entity"] == "600519"
    assert Decimal(first["stated_value"]) == Decimal("176475000000")


@pytest.mark.parametrize(("unit", "metric"), [("百万元", "营运资金"), ("%", "毛利率")])
def test_display_notes_keep_inherited_units_without_creating_a_company(unit, metric):
    header, claim, following = report(f"单位：{unit}\n2023年{metric}600519（四舍五入），归母净利率50.6%")["claims"]
    assert header["verdict"] == "NOT_CHECKABLE"
    assert claim["verdict"] == following["verdict"] == "NOT_COVERED"
    assert not following["answer"]["entity"]


@pytest.mark.parametrize("text", [
    "2023年营运资金（百万元）600519.SH", "2023年营运资金（百万元）600519.SH（四舍五入）",
    "营运资金（百万元）600519（合并）2023年", "2023年营运资金（百万元）600519（贵州茅台）",
    "2023年营运资金（百万元）股票代码600519（本期）", "2023年营运资金600519（四舍五入）",
    "2023年营运资金（百万元）600519（本公司）", "2023年营运资金（百万元）600519（该公司）",
    "2023年营运资金（百万元）600519（公司）", "2023年营运资金（百万元）600519（合并、贵州茅台）",
])
def test_display_notes_still_allow_explicit_stock_codes(text):
    assert codes(text) == ["600519"]
    assert report(text)["read_as"] == "QUESTION"


@pytest.mark.parametrize(("ticker", "code"), [
    ("SH.600519", "600519"), ("sz.000001", "000001"), ("Bj.830799", "830799"),
])
def test_dotted_exchange_prefix_is_not_a_decimal(ticker, code):
    assert codes(ticker) == [code]
    assert codes(f"股票代码{ticker}（本期）") == [code]
    assert report(f"{ticker} 2023年毛利率")["read_as"] == "QUESTION"


def test_dotted_stock_code_and_a_fractional_claim_in_the_same_statement():
    first, second = report("贵州茅台（SH.600519）2023年毛利率.919649，归母净利率50.6%")["claims"]
    assert first["verdict"] == second["verdict"] == "CONSISTENT"
    assert first["answer"]["entity"] == second["answer"]["entity"] == "600519"
    assert Decimal(first["stated_value"]) == Decimal("0.919649")


@pytest.mark.parametrize("text", [
    ".600519", "．600519", "0.600519", "CASH.600519", "ＸSH.600519", "1SH.600519",
    "SH.600519A", "SZ.600519ｂ", "XX.600519", "BJ.600519.2",
])
def test_a_decimal_or_embedded_exchange_abbreviation_is_not_a_code(text):
    assert not codes(text)
