"""显式比例单位决定声明倍率和末位精度，不改财务口径。"""

from decimal import Decimal

import pytest

from service import api


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(api, "_provider", lambda: None)


def claims(text):
    status, body = api.verify_endpoint({"text": text})
    assert status == 200 and body["report"]["read_as"] == "STATEMENT"
    return body["report"]["claims"]


BASE = "贵州茅台2023年毛利率"


@pytest.mark.parametrize("display", [
    "（%）91.96", "(单位：％) 91.96", "（ % ）为91.96", "91.96（单位:%）",
    "91.96（百分比）", "91.96\n（%）", "单位为% 91.96", "为百分之91.96", "百分之 91.96",
    "百 分 之 91.96", "等于千分之919.6", "919.6（‰）", "（‰）919.6",
    "9.196成", "万分之9196", "9196‱", "（%）91.96％", "（%）百分之91.96",
])
def test_scale_and_tolerance_match_an_explicit_percentage(display):
    ref, = claims(BASE + "91.96%")
    item, = claims(BASE + display)
    assert item["verdict"] == "CONSISTENT", item["reason"]
    assert Decimal(item["stated_value"]) == Decimal(".9196")
    assert Decimal(item["stated_tolerance"]) == Decimal(".00005")
    assert item["answer"]["evidence"]["execution_hash"] == ref["answer"]["evidence"]["execution_hash"]


@pytest.mark.parametrize("display", [
    "（%）0.9196", "0.9196（%）", "百分之0.9196", "百 分 之0.9196", "（单位：%）0.9196",
])
def test_small_explicit_percentage_is_not_the_raw_fraction(display):
    item, = claims(BASE + display)
    assert item["verdict"] == "INCONSISTENT"
    assert Decimal(item["stated_value"]) == Decimal(".009196")
    assert Decimal(item["stated_tolerance"]) == Decimal(".0000005")
    assert "0.91955%" in item["reason"]


@pytest.mark.parametrize("label", ["单位：%", "单位是％", "（%）", "百分比", "百分数", "单位: 百分比"])
def test_ratio_column_applies_only_within_subject_and_period(label):
    _, _, a, b, c, d = claims(
        f"贵州茅台2023年\n{label}\n毛利率91.96，归母净利率50.6，营运资金1764.7491亿元，万华化学2019年毛利率0.2800"
    )
    assert [entry["verdict"] for entry in (a,b,c,d)] == ["CONSISTENT"] * 4
    assert all("前文限定" in item["inherited"] for item in (a,b))
    assert all("前文限定" not in (item["inherited"] or "") for item in (c,d))
    assert Decimal(b["stated_tolerance"]) == Decimal(".0005")
    assert Decimal(d["stated_value"]) == Decimal(".2800")


def test_change_of_report_period_and_explicit_new_header():
    _, a, _, b, c = claims("单位：%\n600519 2023年毛利率91.96，单位：‰，毛利率919.6，600519 2022年毛利率0.9187")
    assert a["verdict"] == b["verdict"] == "CONSISTENT"
    assert "‰" in b["inherited"]
    assert "前文限定" not in (c["inherited"] or "")
    assert Decimal(c["stated_value"]) == Decimal(".9187")


@pytest.mark.parametrize("display", [
    "（%）919.6‰", "百分之91.96‰", "百分之91.96%", "（‰）91.96％", "（单位：%）0.9196倍",
    "（%）（‰）91.96", "（%）91.96元", "1pct", "0.9196 PCT", "1个 百分 点",
    "1 百 分 点", "1基 点", "1bp", "1 bps", "9.196折", "9成半", "1个百分点",
    "（单位：百分点）1", "（单位：基点）1", "（pct）1", "1成多", "百分之-91.96%",
])
def test_unsupported_or_contradictory_scales_never_compare(display):
    item, = claims(BASE + display)
    assert item["verdict"] == "NOT_COVERED", item["reason"]
    assert "允许的区间" not in item["reason"]


@pytest.mark.parametrize("display", ["负百分之91.96", "−百分之91.96", "百分之负91.96", "百分之-91.96"])
def test_sign_is_preserved_on_either_side_of_prefix(display):
    item, = claims(BASE + display)
    assert item["verdict"] == "INCONSISTENT"
    assert Decimal(item["stated_value"]) == Decimal("-.9196")


def test_incompatible_percentage_labels_on_days_and_amounts():
    for text in ["营运资金（%）176474906320.08", "存货周转天数（%）100"]:
        item, = claims("600519 2023年" + text)
        assert item["verdict"] == "NOT_COVERED"


def test_ordinary_comments_and_ratio_defaults_are_not_a_percent_heading():
    items = claims(BASE + "0.9196，流动比率4.62，营运资金1,764.7491亿元")
    assert [x["verdict"] for x in items] == ["CONSISTENT"] * 3


@pytest.mark.parametrize("display", [
    "百分之0.9196", "百分之\u200b0.9196", "百分之\u20600.9196", "百分之\u200d0.9196",
])
def test_paste_boundaries_do_not_change_the_scale(display):
    item, = claims(BASE + display)
    assert Decimal(item["stated_value"]) == Decimal(".009196")


@pytest.mark.parametrize("display", [
    "－\u200b百分之91.96", "负的百分之91.96", "负百分之91.96", "﹣百分之91.96",
])
def test_sign_and_words_are_retained_in_the_record(display):
    item, = claims(BASE + display)
    assert item["verdict"] == "INCONSISTENT"
    assert Decimal(item["stated_value"]) == Decimal("-.9196")
    assert item["stated_text"] == display and display in item["reason"]


# `N-104`（2026-12-17 操作者裁定）：比例词前的破折号、±、括号或第二个符号，与裸数前一样按正负不明拒判，
# 不填猜出来的数。原先「–百分之」按负号读、判「不一致」；「—百分之」「±百分之」的那个字符被跳过，
# 按正数判成「一致」，报告里的原文也少了它；括号与双重符号虽拒判，报告里却填着猜出来的数。
@pytest.mark.parametrize("display", [
    "–百分之91.96", "– 百分之91.96", "–" + chr(0x200B) + "百分之91.96", "–的百分之91.96",
    "—百分之91.96", "―百分之91.96", "‐百分之91.96", "‑百分之91.96", "‒百分之91.96", "﹘百分之91.96",
    "±百分之91.96", "∓百分之91.96", "（百分之91.96）", "(百分之91.96)",
    "负-百分之91.96", "负百分之-91.96", "—千分之919.6", "（万分之9196）", "变动–百分之91.96",
])
def test_unclear_sign_before_ratio_words_is_not_compared(display):
    item, = claims(BASE + display)
    assert item["verdict"] == "NOT_COVERED"
    assert item["stated_value"] is None
    assert "正负不明" in item["reason"]


@pytest.mark.parametrize("display", [
    "0.9196折合上年水平", "百万分之9196", "十万分之9196", "千分之千分之919.6", "万分之百分之91.96",
    "增幅为百分之91.96", "降幅为百分之91.96", "回升百分之91.96",
    "变动百分之91.96", "变动﹣91.96%", "接近百分之91.96", "增幅（单位：%）91.96",
    "（单位：万元、%）0.9196", "（%/‰）0.9196", "（%或‰）0.9196",
    "91.96%‰", "9.196成％", "91.96%元", "1ｐｃｔ", "1个点", "9成 半", "9成 多",
    "百分之91.96\n至百分之92", "91.96%—\n百分之92", "9.196成\n—9.3成", "9196‱至\n9200‱",
])
def test_compound_scales_changes_ranges_and_unknown_units_fail_closed(display):
    item, = claims(BASE + display)
    assert item["verdict"] == "NOT_COVERED", item["reason"]
    assert "允许的区间" not in item["reason"]


@pytest.mark.parametrize("display", ["0.9196成为行业第一", "0.9196 成本略高", "0.9196折算后"])
def test_words_starting_with_a_unit_are_not_scales(display):
    item, = claims(BASE + display)
    assert item["verdict"] == "CONSISTENT"
    assert Decimal(item["stated_value"]) == Decimal(".9196")


@pytest.mark.parametrize("text,value", [
    ("单位：% 贵州茅台2023年毛利率0.9196", ".009196"),
    ("贵州茅台2023年毛利率单位：% -91.96", "-.9196"),
    ("贵州茅台2023年毛利率91.96\n（ % ）", ".9196"),
    ("单位：% 600519 2023年毛利率91.96", ".9196"),
])
def test_inline_label_with_whitespace(text, value):
    item, = claims(text)
    assert Decimal(item["stated_value"]) == Decimal(value)
    assert item["answer"]["entity"] == "600519"


def test_metric_annotation_does_not_define_the_scales_of_other_columns():
    title, current = claims(BASE + "（%）\n流动比率4.62")
    assert title["verdict"] == "NOT_CHECKABLE"
    assert current["verdict"] == "CONSISTENT"
    assert "前文限定" not in (current["inherited"] or "")
    _, rate, conflict, _, fresh = claims(
        "单位：%\n" + BASE + "91.96，流动比率（倍）462，单位：倍，流动比率4.62"
    )
    assert rate["verdict"] == fresh["verdict"] == "CONSISTENT"
    assert conflict["verdict"] == "NOT_COVERED"


@pytest.mark.parametrize("scope", ["", "贵州茅台"])
def test_six_digit_percentage_does_not_supply_a_company(scope):
    item, = claims(scope + "2023年毛利率百分之600519")
    assert item["verdict"] == ("INCONSISTENT" if scope else "NOT_COVERED")
    assert Decimal(item["stated_value"]) == Decimal("6005.19")
