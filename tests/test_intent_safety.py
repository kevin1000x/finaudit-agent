"""单个问题必须指向一个确定的公司、指标和年度。"""

from pathlib import Path

import pytest

from agent.intent import Intent, parse_intent
from semantic_layer.resolve import Refusal, RefusalCode, Registry


@pytest.fixture(scope="module")
def registry():
    return Registry.load(Path(__file__).resolve().parents[1] / "metrics")


def unexpected_model(_):
    pytest.fail("歧义不可交给模型代选")


@pytest.mark.parametrize("metrics", [
    "流动比率和速动比率", "资产负债率与毛利率", "毛利率、资产负债率",
    "ROA 和加权平均净资产收益率", "营业收入同比增长率和有息负债率",
])
def test_two_metrics_cannot_be_reduced_to_one(registry, metrics):
    got = parse_intent(f"600519 2023 年的{metrics}分别是多少？", registry, unexpected_model)
    assert isinstance(got, Refusal)
    assert got.code is RefusalCode.INTENT_INCOMPLETE
    assert "多个指标" in got.detail


@pytest.mark.parametrize("metrics,alias", [
    ("加权平均净资产收益率", "加权平均净资产收益率"),
    ("有息负债率", "有息负债率"),
    ("ROA（总资产收益率）", "总资产收益率"),
    ("资产负债率和负债率", "资产负债率"),
])
def test_nested_and_repeated_aliases_keep_the_longest(registry, metrics, alias):
    got = parse_intent(f"600519 2023 年的{metrics}是多少？", registry, unexpected_model)
    assert isinstance(got, Intent)
    assert (got.matched_alias, got.metric_id) == (alias, registry.by_alias[alias])


@pytest.mark.parametrize("phrase", [
    "净 资产收益率", "净资产收益率和总资产收益率", "资产收益率与净资产收益率",
    "ROE", "全面摊薄 ROE", "roe 和 ROA",
])
def test_a_second_or_unqualified_roe_cannot_be_relabelled(registry, phrase):
    got = parse_intent(f"600519 2023 年{phrase}是多少？", registry, unexpected_model)
    assert isinstance(got, Refusal)
    assert got.code is RefusalCode.METRIC_NOT_DEFINED


@pytest.mark.parametrize("name", [
    "华鑫科技与南华鑫科技", "华鑫科技与华鑫科技集团", "华鑫科技股份控股",
    "华鑫科技公司集团", "华鑫科技有限公司子公司",
])
def test_all_name_occurrences_and_suffix_boundaries_are_checked(registry, name):
    got = parse_intent(
        f"{name} 2023 年毛利率", registry, entity_names={"华鑫科技": "900001"}
    )
    assert isinstance(got, Refusal)
    assert got.source == "intent:entity_table"


def test_short_name_is_only_absorbed_inside_the_longer_mention(registry):
    names = {"长风": "900001", "长风制造": "900002"}
    got = parse_intent("长风与长风制造 2023 年毛利率", registry, entity_names=names)
    assert isinstance(got, Refusal)
    assert "多家公司" in got.detail
    for name in ("长风制造", "长风制造股份有限公司的", "长风制造公司"):
        got = parse_intent(f"{name}毛利率 2023 年", registry, entity_names=names)
        assert isinstance(got, Intent) and got.entity == "900002"


@pytest.mark.parametrize("period", [
    "12023 年", "2023 年前三季度", "2023 年上半年", "2023年Q1", "2023年1Q",
    "2023年２ｈ", "2023年01/01-06/30", "2023年09-30", "2023年1.1至6.30",
    "2023年截至09.30日", "2023年截止 9.30", "2023年09.30日", "2023年09.30止", "2023年截至9.30", "2023年09.30",
])
def test_a_subannual_or_embedded_date_is_not_an_annual_period(registry, period):
    got = parse_intent(f"600519 {period}毛利率是多少", registry)
    assert isinstance(got, Refusal)
    assert got.code is RefusalCode.INTENT_INCOMPLETE


@pytest.mark.parametrize("when", [
    "q3", "Q 3", "H1", "h2", "中报", "第三季", "1月", "十月", "月度", "前9个月", "1-6月"
])
def test_partial_periods(when):
    from agent.intent import sub_annual_period

    assert sub_annual_period(f"2023 年{when}毛利率") is not None
    assert sub_annual_period("2023 年度的毛利率") is None


@pytest.mark.parametrize("amount", [
    "600519 万元", "600519亿元", "600519 元", "600519.10", "600519％", "600519 %",
    "0.600519", ".600519", "1,600519", "600519,000元", "600519 个百分点", "600519股",
])
def test_quantities_do_not_become_stocks(amount):
    from agent.intent import entity_codes

    text = f"900001 2023 年营运资金 {amount}"
    assert [m.group(1) for m in entity_codes(text)] == ["900001"]


def test_codes_in_names_and_ticker_notation():
    from agent.intent import entity_codes

    for text in ("贵州茅台（600519）", "600519.SH", "600519. 2023 年", "600519，2023 年"):
        assert [m.group(1) for m in entity_codes(text)] == ["600519"]


def test_embedded_english_letters_do_not_resolve_to_a_registered_abbreviation(registry):
    got = parse_intent("600519 2023 年的 BROAD 指标是多少？", registry)
    assert isinstance(got, Refusal)
    assert got.code is RefusalCode.METRIC_NOT_DEFINED


def test_qualified_roe_and_stock_list_still_work(registry):
    for alias in ("加权平均ROE", "加权ROE"):
        got = parse_intent(f"600519 2023 年{alias}", registry, unexpected_model)
        assert isinstance(got, Intent) and got.metric_id == "roe_weighted_average"
    got = parse_intent("600519,600309 2023 年毛利率", registry, unexpected_model)
    assert isinstance(got, Refusal) and "多个主体" in got.detail


@pytest.mark.parametrize("question", [
    "600309 万华化学 2019 年的毛利率",
    "600309 2019 年年报中期间费用率",
])
def test_company_and_metric_words_are_not_units_or_months(registry, question):
    got = parse_intent(question, registry)
    assert isinstance(got, Intent) and got.entity == "600309"


def test_ambiguous_question_cannot_be_handed_to_model(registry):
    for text in ("600519 2023年上半年的毛利情况", "600519 2023 年的净资 产收益率"):
        got = parse_intent(text, registry, unexpected_model)
        assert isinstance(got, Refusal)


@pytest.mark.parametrize("years", ["2022—2023 年", "2022 和 2023 年", "2022至2023年"])
def test_a_year_range_does_not_silently_use_the_last_year(registry, years):
    got = parse_intent(f"600519 {years}毛利率是多少？", registry)
    assert isinstance(got, Refusal)
    assert "2022" in got.detail and "2023" in got.detail


@pytest.mark.parametrize("period", ["前三季度", "第 2 季度", "12月", "前十个月"])
def test_period_explanation_quotes_the_full_marker(period):
    from agent.intent import sub_annual_period

    assert sub_annual_period(f"2023 年{period}毛利率") == period


def test_one_listed_code_does_not_authorize_a_multi_company_question(registry):
    names = {"华鑫科技": "900001", "长风制造": "900003"}
    for companies in ("华鑫科技（900001）与长风制造", "长风制造和900001", "900001、长风制造"):
        got = parse_intent(f"{companies} 2023 年毛利率", registry, entity_names=names)
        assert isinstance(got, Refusal)
        assert "多个主体" in got.detail
    # 明示的单一代码仍优先于旁注，延续既有契约。
    got = parse_intent("长风制造（900001）2023 年毛利率", registry, entity_names=names)
    assert isinstance(got, Intent) and got.entity == "900001"


def test_separate_short_alias_can_be_an_independent_metric(registry):
    got = parse_intent("600519 2023 年有息负债率与负债率", registry, unexpected_model)
    assert isinstance(got, Refusal) and "多个指标" in got.detail


def test_each_registered_alias_and_machine_id_still_resolves(registry):
    for alias, expected in registry.by_alias.items():
        got = parse_intent(f"600519 2023 年{alias}", registry, unexpected_model)
        assert isinstance(got, Intent), alias
        assert got.metric_id == expected


@pytest.mark.parametrize("fragment", ["1.23%", "0.91", "12.31 亿元", "1.2倍", "1.01 万元"])
def test_decimal_amounts_are_not_dates(fragment):
    from agent.intent import sub_annual_period

    assert sub_annual_period("600519 2023年" + fragment) is None
