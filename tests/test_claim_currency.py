"""外币金额不能直接按人民币金额核对；原文中的币种标记可能跨行。"""

import pytest

from service import api


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(api, "_provider", lambda: None)


def claims(text):
    status, body = api.verify_endpoint({"text": text})
    assert status == 200
    assert body["report"]["read_as"] == "STATEMENT"
    return body["report"]["claims"]


@pytest.mark.parametrize("amount", [
    "USD 1764.7491 亿", "$1764.7491 亿", "1764.7491 亿（美元）", "1764.7491 亿美\ufeff元",
    "1764.7491 亿美\n元", "1764.7491 亿\n（美元）", "1764.7491 亿\n美\n元",
])
def test_foreign_amount_is_not_a_yuan_comparison(amount):
    claim, = claims("600519 2023年营运资金 " + amount)
    assert claim["verdict"] == "NOT_COVERED"
    assert "单位" in claim["reason"] and "换算" in claim["reason"]
    assert "允许的区间" not in claim["reason"]


@pytest.mark.parametrize("amount", [
    "1764.7491 亿 U S D", "1764.7491 亿卢布", "1764.7491亿日圆", "（币种：英镑）1764.7491 亿",
    "1764.7491 亿（单位：HKD）", "1764.7491 亿(US$)", "A$ 1764.7491亿", "1764.7491亿 ＵＳＤ",
    "HK$1764.7491 亿", "＄1764.7491 亿", "usd1764.7491 亿", "按欧元计 1764.7491 亿",
    "€1764.7491 亿", "GBP 1764.7491 亿", "JPY 1764.7491亿", "1764.7491亿韩元",
    "1764.7491 亿 U\nSD", "1764.7491\n亿美\n元", "USD\n1764.7491 亿",
])
def test_currency_wrapping_and_symbols(amount):
    report = claims("600519 2023年营运资金 " + amount)
    candidates = [c for c in report if c["stated_text"] is not None]
    assert len(candidates) == 1 and candidates[0]["verdict"] == "NOT_COVERED"
    assert "换算" in candidates[0]["reason"]


@pytest.mark.parametrize("title", ["单位：亿美元", "（币种：USD）", "金额单位：百万美元", "单位：亿 币种：港币", "币种：欧 元", "美元"])
def test_currency_heading_is_checked_even_with_full_entity_and_period(title):
    heading, claim = claims(title + "\n600519 2023 年营运资金 1764.7491 亿")
    assert heading["verdict"] == "NOT_CHECKABLE"
    assert claim["verdict"] == "NOT_COVERED" and "单位" in claim["reason"]
    assert claim["inherited"] and "前文限定" in claim["inherited"]


@pytest.mark.parametrize("amount", [
    "CNY 1764.7491 亿", "￥1764.7491 亿元", "人民币 1764.7491 亿", "1764.7491 亿元人民币",
    "1764.7491 亿（人民币）", "RMB 1764.7491 亿元", "1764.7491亿\n元", "¥1764.7491亿",
])
def test_yuan_amount_still_compares(amount):
    claim, = claims("600519 2023年营运资金 " + amount)
    assert claim["verdict"] == "CONSISTENT"


@pytest.mark.parametrize("prefix", ["USD ", "美金 ", "€", "HK$", "＄", "GBP"])
def test_foreign_amount_must_not_shift_inherited_company(prefix):
    first, second = claims("600519 2023 年营运资金 " + prefix + "600309，毛利率91.96%")
    assert first["verdict"] == "NOT_COVERED" and "单位" in first["reason"]
    assert first["stated_text"] == "600309"
    assert second["verdict"] == "CONSISTENT" and second["answer"]["entity"] == "600519"


@pytest.mark.parametrize("extra", ["美元汇率发生波动", "港元资产", "USDA", "公司使用美元结算"])
def test_an_independent_note_does_not_taint_the_adjacent_claim(extra):
    first, note, final = claims("600519 2023年营运资金1764.7491亿\n" + extra + "\n600519 2023年营运资金1764.7491亿元")
    assert first["verdict"] == final["verdict"] == "CONSISTENT"
    assert note["verdict"] == "NOT_CHECKABLE"


def test_foreign_marker_does_not_leak_into_a_new_claim():
    first, second = claims("600519 2023 年营运资金 USD 1764.7491 亿，营运资金 1764.7491 亿人民币")
    assert first["verdict"] == "NOT_COVERED" and second["verdict"] == "CONSISTENT"


@pytest.mark.parametrize("amount", [
    "1764.7491亿\nＵＳＤ", "1764.7491亿\n（货币单位：美元）", "1764.7491亿元\nUSD", "USD\n1764 亿",
])
def test_wrapped_foreign_unit_belongs_to_the_amount(amount):
    claim, = claims("600519 2023年营运资金 " + amount)
    assert claim["verdict"] == "NOT_COVERED" and "单位" in claim["reason"]


def test_parenthetical_exchange_rate_is_not_a_currency_label():
    claim, = claims("600519 2023年营运资金（美元汇率稳定）为1764.7491亿元人民币")
    assert claim["verdict"] == "CONSISTENT"


def test_currency_header_does_not_replace_the_company():
    _, _, claim = claims("600519 2023 年\n单位：美元\n营运资金 1764.7491 亿")
    assert claim["verdict"] == "NOT_COVERED" and "换算" in claim["reason"]
    assert claim["answer"]["entity"] == "600519"


def test_currency_heading_stays_on_the_same_company_until_reset():
    _, first, ratio, second, yuan, third = claims(
        "单位：美元\n600519 2023 年营运资金 1764.7491 亿，毛利率91.96%，营运资金 1764.7491 亿，"
        "营运资金 1764.7491 亿元人民币，营运资金 1764.7491 亿"
    )
    assert first["verdict"] == second["verdict"] == "NOT_COVERED"
    assert all("美元" in claim["inherited"] for claim in (first, second))
    assert ratio["verdict"] == yuan["verdict"] == third["verdict"] == "CONSISTENT"
    assert "美元" not in ratio["inherited"]


def test_explicit_switch_of_company_clears_currency_heading():
    _, first, second = claims("单位：港元\n600309 2019 年营运资金 100 亿，600519 2023年营运资金1764.7491亿")
    assert first["verdict"] == "NOT_COVERED" and second["verdict"] == "CONSISTENT"


@pytest.mark.parametrize("note", ["注释", "美元汇率波动", "人民币汇率波动", "说明（人民币汇率）"])
def test_intervening_comment_does_not_cancel_an_explicit_currency(note):
    amount = "600519 2023年营运资金1764.7491亿"
    _, first, _, second = claims(f"单位：美元\n{amount}，{note}，{amount}")
    assert first["verdict"] == second["verdict"] == "NOT_COVERED"
    assert "美元" in second["reason"]


def test_explicit_change_of_period_or_currency_ends_heading_scope():
    _, first, next_year = claims("单位：港元\n600519 2022 年营运资金 100 亿，2023年营运资金1764.7491亿")
    assert first["verdict"] == "NOT_COVERED" and next_year["verdict"] == "CONSISTENT"
    _, first, _, same_year = claims("单位：港元\n600519 2023 年营运资金 100 亿，单位：人民币，营运资金1764.7491亿")
    assert first["verdict"] == "NOT_COVERED" and same_year["verdict"] == "CONSISTENT"


@pytest.mark.parametrize("amount", [
    "1764.7491 亿（美元计价）", "1764.7491 亿（折合美元）", "1764.7491 亿（币别：美元）",
    "USD约为 1764.7491 亿", "按美元折算 1764.7491 亿",
])
def test_explicit_conversion_and_currency_annotations_block_comparison(amount):
    claim, = claims("600519 2023年营运资金 " + amount)
    assert claim["verdict"] == "NOT_COVERED" and "换算" in claim["reason"]


@pytest.mark.parametrize(("suffix", "expected"), [
    ("美元汇率稳定", "CONSISTENT"), ("美元计价", "NOT_COVERED"), ("美元", "NOT_COVERED"),
])
def test_yuan_amount_and_following_foreign_currency_note(suffix, expected):
    claim, = claims("600519 2023年营运资金1764.7491亿元 " + suffix)
    assert claim["verdict"] == expected


@pytest.mark.parametrize("prefix", ["USD$", "USD $", "HKD＄", "CAD $", "ＵＳＤ＄"])
def test_iso_currency_code_followed_by_a_currency_symbol(prefix):
    claim, = claims(f"600519 2023年营运资金 {prefix}1,764.7491亿")
    assert claim["verdict"] == "NOT_COVERED" and "换算" in claim["reason"]
