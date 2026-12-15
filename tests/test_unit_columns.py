"""公司和年份与单位可同在一行。只有完整的列头能把倍率传给后文。"""

from decimal import Decimal

import pytest

from service import api


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(api, "_provider", lambda: None)


def rows(text):
    status, body = api.verify_endpoint({"text": text})
    assert status == 200 and body["report"]["read_as"] == "STATEMENT"
    return body["report"]["claims"]


@pytest.mark.parametrize("heading,subject", [
    ("600519 2023年（单位：%）", ""), ("单位：% 600519 2023年", ""),
    ("600519 2023 年度 （百分比）", ""), ("贵州茅台2023年（%）", ""),
    ("贵州茅台（600519）2023年（单位：％）", ""),
    ("600519（贵州茅台）2023年（单位：%）", ""),
    ("600519 2023年 单位：百分数", ""), ("贵州茅台2023 年（比例单位:%）", ""),
    ("600519（单位：％）", "2023年"), ("2023年（单位：%）", "600519 "),
    ("600519\n2023年（单位：%）", ""), ("贵州茅台\n2023年（单位：％）", ""),
    ("2023年\n600519（单位：%）", ""), ("2023年（单位：%）\n贵州茅台", ""),
    ("600519.SH 2023年（单位：%）", ""), ("SH.600519 2023年（单位：%）", ""),
])
def test_combined_header_keeps_units_accuracy_and_evidence(heading, subject):
    a, b, c = rows(f"{heading}\n{subject}毛利率91.96，归母净利率50.6，毛利率0.9196")[-3:]
    assert a["verdict"] == b["verdict"] == "CONSISTENT", a["reason"]
    assert c["verdict"] == "INCONSISTENT"
    assert Decimal(a["stated_value"]) == Decimal(".9196")
    assert Decimal(a["stated_tolerance"]) == Decimal(".00005")
    assert Decimal(c["stated_value"]) == Decimal(".009196")
    inline, = rows("600519 2023年毛利率91.96%")
    assert a["answer"]["evidence"]["execution_hash"] == inline["answer"]["evidence"]["execution_hash"]
    for entry in [a,b,c]:
        assert "前文限定" in entry["inherited"]
        assert "单位" not in entry["asked"] and "%" not in entry["asked"]


@pytest.mark.parametrize("heading", [
    "600519 2023年（%）", "单位：% 600519 2023年", "2023年（单位：%）", "600519\n2023年（单位：‰）",
])
def test_a_six_digit_value_is_not_a_question_or_a_company(heading):
    item = rows(f"{heading}\n毛利率600309")[-1]
    assert item["stated_text"] == "600309"
    assert item["answer"]["entity"] != "600309"
    item, after = rows(f"{heading}\n毛利率600519，归母净利率50.6%")[-2:]
    if "600519" not in heading:
        assert item["verdict"] == after["verdict"] == "NOT_COVERED"
        assert not after["answer"]["inputs"]


@pytest.mark.parametrize("heading", [
    "600519\n2023年（单位：亿元）", "600519 2023年度 亿元", "亿元 600519 2023年",
    "贵州茅台（600519）2023年（亿元）", "600519 2023年（单位：亿元）",
])
def test_combined_yuan_column(heading):
    item = rows(heading + "\n营运资金1764.7491")[-1]
    assert item["verdict"] == "CONSISTENT", item["reason"]
    assert Decimal(item["stated_value"]) == Decimal("176474910000")
    assert "亿元" in item["inherited"]


@pytest.mark.parametrize("header", [
    "宁德时代2023年（单位：亿元）", "宁德时代（600519）2023年（单位：亿元）",
    "600309 2019年（单位：亿元）", "600519 2022年（单位：亿元）",
    "600519 2023年营运资金（单位：亿元）", "600519 2023年行业平均（单位：亿元）",
])
def test_unrelated_columns_do_not_supply_the_scale(header):
    item = rows(f"{header}\n贵州茅台2023年营运资金1764.7491")[-1]
    assert item["verdict"] != "CONSISTENT"
    assert "亿元" not in (item["inherited"] or "")


@pytest.mark.parametrize("header", [
    "600519 2023年（单位：‰）（单位：%）", "600519 2023年（%）（‰）", "600519 2023年（%/‰）",
    "600519 2023年（单位：%或‰）", "600519 2023年（单位：百分点）",
])
def test_conflicting_or_delta_headings_block_level_comparisons(header):
    item = rows(header + "\n毛利率0.9196")[-1]
    assert item["verdict"] == "NOT_COVERED"
    assert "单位" in item["reason"] or "变动" in item["reason"]


def test_the_column_ends_at_a_new_entity_or_period():
    _, first, other, prior = rows(
        "600519 2023年（单位：%）\n毛利率91.96，万华化学2019年毛利率0.28，600519 2022年毛利率0.9187"
    )
    assert first["verdict"] == other["verdict"] == "CONSISTENT"
    for item in (other, prior):
        assert "前文限定" not in (item["inherited"] or "")
    assert Decimal(prior["stated_value"]) == Decimal(".9187")


@pytest.mark.parametrize("header", [
    "600519 2023年12月31日（单位：亿元）", "600519 2023年年报（单位：亿元）",
    "600519 2023年合并报表（单位：亿元）", "贵州茅台（股票代码：600519）2023年（单位：亿元）",
    "600519 2023年（金额单位：亿元）（币种：人民币）", "600519 2023年（单位：%，金额单位：亿元）",
])
def test_annual_or_multi_column_heading_is_not_lost(header):
    a, b = rows(header + "\n营运资金1764.7491，营运资金176474906320.08")[-2:]
    assert a["verdict"] == "CONSISTENT"
    assert b["verdict"] == "INCONSISTENT"


@pytest.mark.parametrize("header", [
    "600519 2023年（单位：%，金额单位：亿元）", "600519 2023年（单位：亿元）（%）",
    "600519 2023年（单位：亿元、%）", "600519 2023年（比例单位：%）（金额单位：亿元）",
])
def test_amount_and_percentage_columns_apply_independently(header):
    a, b, c = rows(header + "\n毛利率91.96，营运资金1764.7491，毛利率0.9196")[-3:]
    assert a["verdict"] == b["verdict"] == "CONSISTENT"
    assert c["verdict"] == "INCONSISTENT"
    assert "亿元" not in a["inherited"] and "%" not in b["inherited"]


@pytest.mark.parametrize("label,statement", [
    ("（单位：亿元）（单位：万元）", "营运资金176474906320.08"),
    ("（单位：万元，亿元）", "营运资金176474906320.08"),
    ("（单位：%，‰）", "毛利率0.9196"), ("（单位：%；‰）", "毛利率0.9196"),
])
def test_incompatible_columns_never_revert_to_raw_numbers(label, statement):
    item = rows(f"600519 2023年{label}\n{statement}")[-1]
    assert item["verdict"] == "NOT_COVERED" and "单位" in item["reason"]


@pytest.mark.parametrize("heading,metric", [
    ("宁德时代2023年（单位：亿元）", "营运资金"),
    ("宁德时代2023年（单位：%）", "毛利率"),
    ("宁德时代（600519）2023年（单位：%）", "毛利率"),
    ("宁德时代（600519）2023年（单位：百万元）", "营运资金"),
])
def test_untrusted_column_still_prevents_a_value_from_becoming_a_stock(heading, metric):
    a, b = rows(f"{heading}\n{metric}600519，归母净利率50.6%")[-2:]
    assert a["stated_text"] == "600519"
    assert a["verdict"] == b["verdict"] == "NOT_COVERED"
    assert not a["answer"]["inputs"] and not b["answer"]["inputs"]


@pytest.mark.parametrize("label", [
    "美元", "美元（亿元）", "USD", "USD（单位：万元）", "欧元", "（USD）", "百万美元", "合并报表 单位：美元",
])
def test_currency_in_the_same_header_is_not_removed_with_the_subject(label):
    _, money, ratio = rows(f"600519 2023年 {label}\n营运资金176474906320.08，毛利率91.96%")
    assert money["verdict"] == "NOT_COVERED" and "外币" in money["reason"]
    assert ratio["verdict"] == "CONSISTENT"


@pytest.mark.parametrize("scope", ["合并报表", "合并财务报表", "年度报告", "年报", "本公司", "（合并）"])
def test_display_notes_are_allowed_before_a_unit(scope):
    _, item, wrong = rows(f"600519 2023年 {scope} 单位：亿元\n营运资金1764.7491，营运资金176474906320.08")
    assert item["verdict"] == "CONSISTENT" and wrong["verdict"] == "INCONSISTENT"


def test_same_name_on_a_new_period_does_not_inherit_foreign_currency():
    _, first, target = rows("600519 2022年 美元\n营运资金123.45，2023年营运资金176474906320.08")
    assert first["verdict"] == "NOT_COVERED"
    assert target["verdict"] == "CONSISTENT"
    assert "美元" not in (target["inherited"] or "")


@pytest.mark.parametrize("label", [
    "单位：美元", "单位：百万美元", "单位：USD", "币种：港币", "币种：人民币", "单位：人民币", "单位：CNY",
])
def test_a_pure_currency_label_also_masks_a_six_digit_amount(label):
    title = f"2023年（{label}）"
    for text in (title + "\n营运资金600519", title + "营运资金600519"):
        a, b = rows(text + "，归母净利率50.6%")[-2:]
        assert a["stated_text"] == "600519"
        assert a["verdict"] == b["verdict"] == "NOT_COVERED"
        assert not a["answer"]["inputs"] and not b["answer"]["inputs"]
    a, b = rows("600519 " + title + "\n营运资金600309，归母净利率50.6%")[-2:]
    assert a["stated_text"] == "600309" and a["answer"]["entity"] == "600519"
    if "人民币" in label or "CNY" in label:
        assert a["verdict"] == "INCONSISTENT"
    else:
        assert a["verdict"] == "NOT_COVERED" and "外币" in a["reason"]
    assert b["verdict"] == "CONSISTENT"


def test_separate_currency_does_not_supersede_a_quantity_scale():
    a = rows("600519 2023年（单位：百万元）\n币种：人民币\n营运资金176475")[-1]
    assert a["verdict"] == "CONSISTENT"
    assert Decimal(a["stated_value"]) == 176475000000


@pytest.mark.parametrize("label", [
    "（合并报表，单位：亿元）", "（单位：亿元，合并报表）", "单位：亿元 （合并口径）",
    "合并资产负债表（单位：亿元）", "合并利润表（单位：亿元）", "（金额单位：亿元）（本期）",
])
def test_a_display_note_never_silences_an_explicit_amount_unit(label):
    a,b = rows(f"600519 2023年{label}\n营运资金176474906320.08，营运资金1764.7491")[-2:]
    assert a["verdict"] == "INCONSISTENT"
    assert b["verdict"] == "CONSISTENT"


def test_mixed_bracket_and_plain_heading_conflict():
    item = rows("600519 2023年（单位：亿元）单位：万元\n营运资金176474906320.08")[-1]
    assert item["verdict"] == "NOT_COVERED" and "单位" in item["reason"]


@pytest.mark.parametrize("label", ["单位：亿元、美元", "美元，亿元", "单位：亿元、百万美元", "单位：亿元，HKD"])
def test_currency_in_a_list_cannot_be_hidden_by_a_bracket(label):
    item = rows(f"600519 2023年（{label}）\n营运资金1764.7491")[-1]
    assert item["verdict"] == "NOT_COVERED" and "外币" in item["reason"]


@pytest.mark.parametrize("scope", ["主要财务数据", "主要财务指标", "资产负债表", "尚未核验的统计范围"])
@pytest.mark.parametrize("unit,claim", [("亿元", "营运资金176474906320.08"), ("%", "毛利率0.9196")])
def test_incomplete_title_cannot_make_the_default_scale_look_correct(scope, unit, claim):
    a, _, b = rows(f"600519 2023年{scope}（单位：{unit}）\n{claim}\n单位：{unit}\n{claim}")[-3:]
    assert a["verdict"] == "NOT_COVERED"
    assert "单位" in a["reason"] and "允许的区间" not in a["reason"]
    assert b["verdict"] == "INCONSISTENT"


def test_expired_label_is_disclosed_as_a_disambiguator_only():
    item = rows("600309 2019年（单位：百万元）\n600519 2023年营运资金176475")[-1]
    assert item["verdict"] == "NOT_COVERED" and "百万元" in item["reason"]
    assert "未沿用" in item["reason"]


@pytest.mark.parametrize("header,statement", [
    ("600309 2019年（单位：百万元）", "600519 2023年营运资金176475"),
    ("600309 2019年（单位：%）", "600519 2023年毛利率600519"),
    ("（单位：百万元）", "营运资金600519"), ("（单位：人民币）", "2023年营运资金600519"),
    ("宁德时代2023年（单位：美元）", "2023年营运资金600519"),
    ("600519 2023年（单位：美元）", "600309 2019年营运资金600519"),
])
def test_only_using_a_header_to_disambiguate_preserves_indexed_evidence(header, statement):
    item = rows(f"{header}\n{statement}")[-1]
    assert item["verdict"] == "NOT_COVERED"
    assert item["asked"] != statement and item["asked"].endswith(statement)
    assert item["inherited"] and "仅用于区分" in item["inherited"]
    assert "未沿用" in item["inherited"]


def test_six_digits_with_a_valid_scale_show_the_unit_only_once():
    item = rows("600519 2023年（单位：百万元）\n营运资金176475")[-1]
    assert item["verdict"] == "CONSISTENT"
    assert item["inherited"].count("百万元") == 1 and "未沿用" not in item["inherited"]
