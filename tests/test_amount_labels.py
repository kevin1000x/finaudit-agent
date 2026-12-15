"""从报表粘贴单位标题时，金额和末位容差须一起换算，限定不能进入取数。"""

from decimal import Decimal

import pytest

from service import api


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(api, "_provider", lambda: None)


def verify(text):
    status, body = api.verify_endpoint({"text": text})
    assert status == 200 and body["report"]["read_as"] == "STATEMENT"
    return body["report"]["claims"]


BASE = "600519 2023年营运资金 "


@pytest.mark.parametrize("amount", [
    "1764.7491（亿元）", "1764.7491 (单位: 亿元)", "1764.7491人民币亿元",
    "（金额单位：亿元）1764.7491", "单位为亿元 1764.7491", "1764.7491（亿元人民币）",
    "1764.7491\n（亿元）", "1764.7491（单位：人民币亿元）",
])
def test_a_local_amount_label_rescales_value_and_ulp(amount):
    one, = verify(BASE + amount)
    assert one["verdict"] == "CONSISTENT", one["reason"]
    assert Decimal(one["stated_value"]) == Decimal("176474910000")
    assert Decimal(one["stated_tolerance"]) == Decimal("5000")
    assert one["answer"]["value"] == "176474906320.08"


@pytest.mark.parametrize(("header", "number", "unit"), [
    ("单位：亿元", "1764.7491", "亿元"),
    ("（单位：人民币亿元）", "1764.7491", "人民币亿元"),
    ("金额单位: 万元", "17,647,490.63", "万元"),
    ("单位为千元", "176474906.32", "千元"),
    ("百万元", "176474.906", "百万元"),
    ("单位：元", "176474906320.08", "元"),
])
def test_explicit_header_matches_an_inline_unit_but_keeps_the_original_question(header, number, unit):
    item, target = verify(header + "\n" + BASE + number)
    inline, = verify(BASE + number + unit)
    assert item["verdict"] == "NOT_CHECKABLE"
    assert target["verdict"] == inline["verdict"] == "CONSISTENT", target["reason"]
    assert unit in target["inherited"] and unit not in target["asked"]
    assert target["stated_text"] == number
    assert unit in target["reason"]
    for key in ("stated_value", "stated_tolerance"):
        assert target[key] == inline[key]
    assert target["answer"]["evidence"]["execution_hash"] == inline["answer"]["evidence"]["execution_hash"]


def test_unit_header_preserves_subject_and_does_not_rescale_a_ratio():
    _, _, first, ratio, second = verify(
        "600519 2023年\n单位：亿元\n营运资金1764.7491，毛利率91.96%，营运资金1764.7491"
    )
    assert first["verdict"] == ratio["verdict"] == second["verdict"] == "CONSISTENT"
    assert Decimal(ratio["stated_value"]) == Decimal("0.9196")
    assert "亿元" not in ratio["inherited"]
    assert "亿元" in first["inherited"] and "亿元" in second["inherited"]


@pytest.mark.parametrize("text", [
    BASE + "1764.7491万元（亿元）", BASE + "1764.7491（亿元）（单位：万元）",
    "单位：亿元\n" + BASE + "1764.7491万元", BASE + "1764.7491（亿元）（美元）",
    "单位：美元\n" + BASE + "1764.7491（亿元）",
    BASE + "1764.7491%（亿元）", "600519 2023年毛利率 91.96%（万元）",
])
def test_conflicting_or_incompatible_labels_are_not_compared(text):
    claim = verify(text)[-1]
    assert claim["verdict"] == "NOT_COVERED"
    assert "单位" in claim["reason"] and "允许的区间" not in claim["reason"]


def test_new_report_or_new_heading_stops_prior_scale():
    for earlier in ("600309 2019年", "600519 2022年"):
        last = verify(f"单位：万元\n{earlier}营运资金1，{BASE}176474906320.08")[-1]
        assert last["verdict"] == "CONSISTENT" and not last["inherited"]
    last = verify(f"单位：万元\n{BASE}1，单位：亿元，营运资金1764.7491")[-1]
    assert last["verdict"] == "CONSISTENT" and "亿元" in last["inherited"]


def test_a_scale_in_a_claim_is_not_a_global_heading():
    first, second = verify(BASE + "1764.7491（亿元），营运资金176474906320.08")
    assert first["verdict"] == second["verdict"] == "CONSISTENT"
    assert "亿元" not in second["inherited"]


@pytest.mark.parametrize("prefix", [
    "600309 2019年（单位：亿元）", "600309 2019年\n单位：亿元",
    "600309\n单位：亿元", "2019年（单位：亿元）",
])
def test_scope_is_bound_to_the_header_before_the_first_number(prefix):
    claim = verify(prefix + "\n" + BASE + "176474906320.08")[-1]
    assert claim["verdict"] == "CONSISTENT"
    assert not claim["inherited"]


@pytest.mark.parametrize("amount", [
    "1764.7491 人民币 亿元", "1764.7491（单位：人民币 亿元）", "1764.7491 （以亿元计）",
    "1764.7491 RMB 亿元", "1764.7491 CNY 亿元", "1764.7491（单位： 亿 元）",
])
def test_spaced_yuan_labels_keep_their_scale(amount):
    item, = verify(BASE + amount)
    assert item["verdict"] == "CONSISTENT" and Decimal(item["stated_tolerance"]) == 5000


@pytest.mark.parametrize("amount", [
    "176474906320.08 人民币 亿元", "176474906320.08（单位：人民币 万元）",
    "1764.7491 亿元（人民币 千元）",
])
def test_a_currency_name_cannot_hide_the_scale(amount):
    item, = verify(BASE + amount)
    assert item["verdict"] not in ("CONSISTENT", "NOT_CHECKABLE")


@pytest.mark.parametrize("unit", [
    "亿元/股", "亿元／股", "亿元每股", "万元/人", "亿元/年", "亿元 / 吨", "万亿元", "亿万元",
])
@pytest.mark.parametrize("heading", [False, True])
def test_compound_quantity_is_not_truncated_to_the_first_multiplier(unit, heading):
    text = f"单位：{unit}\n{BASE}1764.7491" if heading else BASE + "1764.7491 " + unit
    claim = verify(text)[-1]
    assert claim["verdict"] == "NOT_COVERED"
    assert "单位" in claim["reason"] and "允许的区间" not in claim["reason"]


@pytest.mark.parametrize("header", ["单位：亿", "单位：亿人民币", "亿元（人民币）", "单位：人民币 亿元"])
def test_unambiguous_unit_abbreviations_in_table_titles(header):
    item = verify(header + "\n" + BASE + "1764.7491")[-1]
    assert item["verdict"] == "CONSISTENT" and Decimal(item["stated_tolerance"]) == 5000


@pytest.mark.parametrize("text", [
    "单位：万元（人民币）\n" + BASE + "176474906320.08",
    BASE + "1764.7491亿元（单位：元，币种：人民币）",
])
def test_scale_next_to_punctuation_cannot_hide_conflicting_units(text):
    claim = verify(text)[-1]
    assert claim["verdict"] in {"INCONSISTENT", "NOT_COVERED"}


def test_six_digit_amount_with_a_parenthetical_unit_is_not_a_stock():
    claim, = verify(BASE + "176475（百万元）")
    assert claim["verdict"] == "CONSISTENT"
    assert claim["answer"]["entity"] == "600519"


@pytest.mark.parametrize(("code", "year", "metric", "number", "unit"), [
    ("600519", 2023, "营运资金", "176475", "百万元"),
    ("600309", 2019, "自由现金流", "811813", "万元"),
])
def test_header_disambiguates_a_terminal_six_digit_amount(code, year, metric, number, unit):
    text = f"{code} {year}年{metric} {number}"
    inline, = verify(text + unit)
    header, claim = verify(f"单位：{unit}\n{text}")
    assert header["verdict"] == "NOT_CHECKABLE"
    assert claim["text"] == text and claim["asked"].endswith(text)
    assert claim["stated_text"] == number and unit in claim["inherited"]
    for key in ("verdict", "stated_value", "stated_tolerance"):
        assert claim[key] == inline[key]
    assert claim["answer"]["entity"] == code
    assert claim["answer"]["evidence"]["execution_hash"] == inline["answer"]["evidence"]["execution_hash"]


@pytest.mark.parametrize("text", [
    "600519（单位：亿元）2023年营运资金是多少？",
    "单位：亿元\n600519 2023年营运资金是多少？",
    "600519 2023年营运资金是多少？（单位：万元）",
    "2023年营运资金是多少？股票代码 600519（单位：万元）",
])
def test_six_digit_company_codes_next_to_a_scale_remain_companies(text):
    code, body = api.verify_endpoint({"text": text})
    assert code == 200 and body["report"]["read_as"] == "QUESTION"
    assert body["report"]["answer"]["entity"] == "600519"


def test_six_digit_amount_with_different_scope_header_cannot_be_compared():
    text = "600309 2019年（单位：百万元）\n600519 2023年营运资金176475"
    _, body = api.verify_endpoint({"text": text})
    assert all(c["verdict"] in ("NOT_CHECKABLE", "NOT_COVERED") for c in body["report"]["claims"])


@pytest.mark.parametrize("header", [
    "单位：万元 币种：人民币", "单位:万元\t币种:CNY", "（金额单位：万元 币别：人民币）",
    "币种：人民币 金额单位：万元", "单位：万 币种：人民币",
])
def test_joint_heading_preserves_the_subject_and_amount_scale(header):
    _, _, claim = verify(f"600519 2023年\n{header}\n营运资金17647490.63")
    assert claim["verdict"] == "CONSISTENT", claim["reason"]
    assert claim["answer"]["entity"] == "600519"
    assert Decimal(claim["stated_value"]) == 176474906300
    assert Decimal(claim["stated_tolerance"]) == 50
    assert "万" in claim["inherited"]


@pytest.mark.parametrize("header", [
    "单位：万元 币种：人民币", "（单位：万元 币种：人民币）", "币种：人民币 单位：万元",
])
def test_joint_heading_cannot_turn_yuan_or_another_scale_into_a_match(header):
    bare = verify(f"{header}\n{BASE}176474906320.08")[-1]
    assert bare["verdict"] == "INCONSISTENT"
    assert Decimal(bare["stated_value"]) == 1764749063200800
    for text in (f"{header}\n{BASE}1764.7491亿元", f"{BASE}1764.7491亿元（{header}）"):
        claim = verify(text)[-1]
        assert claim["verdict"] == "NOT_COVERED" and "单位" in claim["reason"]


@pytest.mark.parametrize("header", [
    "单位：人民币", "单位：元 币种：人民币", "金额单位：万元 币别：CNY", "币种：美元", "币种：USD",
])
def test_currency_label_before_the_stock_and_year_is_not_an_amount_prefix(header):
    text = f"{header}\n600519 2023年营运资金是多少？"
    status, body = api.verify_endpoint({"text": text})
    assert status == 200 and body["report"]["read_as"] == "QUESTION"
    answer = body["report"]["answer"]
    assert answer["entity"] == "600519" and answer["period"] == 2023
    assert answer["value"] == "176474906320.08"


def test_joint_heading_keeps_foreign_currency_and_scale_separate():
    _, _, item = verify("600519 2023年\n单位：万元 币种：美元\n营运资金17647490.63")
    assert item["answer"]["entity"] == "600519"
    assert item["verdict"] == "NOT_COVERED" and "美元" in item["reason"]
    assert "万元" in item["inherited"]


def test_a_prefixed_amount_is_not_consumed_as_a_second_stock():
    first, second = verify(BASE + "人民币 600309，毛利率91.96%")
    assert first["verdict"] == "INCONSISTENT"
    assert first["stated_text"] == "600309"
    assert second["verdict"] == "CONSISTENT"
    assert first["answer"]["entity"] == second["answer"]["entity"] == "600519"
