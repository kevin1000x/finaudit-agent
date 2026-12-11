"""显式口径限定不能在核查与提问中悄悄丢失。"""

import pytest

from agent.intent import parse_intent
from semantic_layer.resolve import Refusal
from service import api


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(api, "_provider", lambda: None)


def verify(text):
    status, payload = api.verify_endpoint({"text": text})
    assert status == 200
    return payload["report"]


@pytest.mark.parametrize("basis,metric,value", [
    ("母公司", "毛利率", "91.96%"),
    ("母 公 司报表", "流动比率", "4.62"),
    ("子公司口径", "资产负债率", "17.98%"),
    ("单体口径", "归母净利率", "50.6%"),
    ("非合并", "毛利率", "91.96%"),
    ("期初", "流动比率", "4.62"),
    ("初", "流动比率", "4.62"),
    ("年初", "流动比率", "1.23"),
    ("年报披露的上年", "毛利率", "91.96%"),
    ("年报的上期", "归母净利率", "50.6%"),
    ("上一年度", "毛利率", "1.5%"),
    ("以营业总收入为分母的", "毛利率", "91.96%"),
    ("按营业总收入口径计算的", "毛利率", "91.96%"),
    ("以负债合计为分母的", "流动比率", "4.62"),
    ("以非流动负债合计为分母的", "流动比率", "4.62"),
    ("把平均资产总计当作分母的", "资产负债率", "17.98%"),
    ("以营业收入为分母的", "流动比率", "4.62"),
])
def test_conflicting_scope_period_or_denominator_is_refused_in_both_modes(basis, metric, value):
    text = "贵州茅台2023年" + basis + metric
    claim, = verify(text + value)["claims"]
    assert claim["verdict"] == "NOT_COVERED"
    question = verify(text + "是多少？")["answer"]
    for answer in (question, claim["answer"]):
        assert answer["refused"] and answer["value"] is None
        assert answer["gate"] == "not_reached"
        # 拒答也要有执行哈希，但不能进入取数。
        assert answer["evidence"]["execution_hash"] and not answer["inputs"]


@pytest.mark.parametrize("scope", [
    "母公司口径", "期初", "年报披露的上年数据", "以营业总收入为分母",
])
@pytest.mark.parametrize("separator", ["，", "\n"])
def test_context_does_not_drop_a_conflicting_heading(scope, separator):
    report = verify("贵州茅台2023年" + scope + separator + "毛利率91.96%，归母净利率50.6%。"
                    "贵州茅台2023年合并毛利率91.96%")
    heading, first, second, fresh = report["claims"]
    assert heading["verdict"] == "NOT_CHECKABLE"
    assert first["verdict"] == second["verdict"] == "NOT_COVERED"
    assert fresh["verdict"] == "CONSISTENT"


@pytest.mark.parametrize("claim", [
    "归母净利率（分母为营业总收入）50.6%",
    "归母净利率（分母为营业收入净额）50.6%",
    "毛利率91.96%（分母：营业总收入）",
    "流动比率（分母取非流动负债合计）4.62",
    "毛利率（不以营业收入为分母）91.96%",
    "毛利率（分母为营业收入或营业总收入）91.96%",
    "流动比率4.62（期初余额）",
])
def test_postfix_qualifier_is_not_discarded(claim):
    result, = verify("600519 2023 年" + claim)["claims"]
    assert result["verdict"] == "NOT_COVERED"
    assert result["answer"]["refused"]


@pytest.mark.parametrize("claim", [
    "期末流动比率4.62",
    "合并报表的资产负债率17.98%",
    "归属于母公司股东的净利润口径下归母净利率50.6%",
    "以流动负债合计为分母的流动比率4.62",
    "毛利率（分母为营业收入）91.96%",
    "归母净利率（分母：营业收入）50.6%",
    "以营业收入作为分母的毛利率91.96%",
    "以资产总计为分母的资产负债率17.98%",
])
def test_explicit_supported_readings_stay_computable(claim):
    result, = verify("贵州茅台2023年" + claim)["claims"]
    # 声明分母不能消除资产负债率定义中的其他口径分歧。
    expected = "AMBIGUOUS_BASIS" if "资产负债率" in claim else "CONSISTENT"
    assert result["verdict"] == expected
    assert result["answer"]["evidence"]["execution_hash"]


def test_full_parent_attribution_alias_remains_available():
    got = parse_intent("600519 2023年扣除非经常性损益后归属于母公司股东的净利润", api._registry())
    assert got.metric_id == "net_profit_attributable_excl_nonrecurring"


@pytest.mark.parametrize("qualifier", ["母公司", "期初", "上年同期"])
def test_model_cannot_select_a_different_statement_or_time(qualifier):
    def unexpected(_):
        pytest.fail("不支持的时间和报表范围不交给别名模型")

    got = parse_intent(f"600519 2023年{qualifier}赚头如何", api._registry(), unexpected)
    assert isinstance(got, Refusal)


def test_model_alias_is_still_checked_against_the_definition():
    got = parse_intent("600519 2023年以营业总收入为分母的盈利水平", api._registry(), lambda _: "毛利率")
    assert isinstance(got, Refusal)
    assert "营业收入" in got.detail and "分母" in got.detail


@pytest.mark.parametrize("heading", [
    "母公司口径", "以营业总收入为分母", "以其他收入为分母", "期初", "前三季度",
])
def test_standalone_heading_still_applies_when_the_next_claim_names_the_company(heading):
    report = verify(heading + "，贵州茅台2023年毛利率91.96%，归母净利率50.6%。"
                    "贵州茅台2023年合并毛利率91.96%")
    _, first, second, reset = report["claims"]
    assert first["verdict"] == second["verdict"] == "NOT_COVERED"
    assert first["answer"]["refused"] and first["inherited"]
    assert reset["verdict"] == "CONSISTENT"


@pytest.mark.parametrize("extra", [
    "（合并报表，分母为营业总收入）",
    "(合并报表, 分母为营业总收入)",
    "（合并报表，\n分母为营业总收入）",
    "（分母为营业收入、营业总收入）",
    "（分母为营业收入，营业总收入）",
    "（分母为营业收入，分母也可以是其他收入）",
    "（调整后，个别财务报表）",
    "（合并报表，上一期）",
    "（前一年度）",
])
def test_parenthetical_bases_stay_with_the_claim(extra):
    first, second = verify("贵州茅台2023年毛利率91.96%" + extra + "，贵州茅台2023年流动比率4.62")["claims"]
    assert first["verdict"] == "NOT_COVERED"
    assert second["verdict"] == "CONSISTENT"


def test_nested_parentheses_may_contain_the_registered_denominator():
    first, second = verify("贵州茅台2023年毛利率91.96%（合并报表（年报），分母为营业收入），流动比率4.62")["claims"]
    assert first["verdict"] == second["verdict"] == "CONSISTENT"


@pytest.mark.parametrize("name", ["宁德时代", "五粮液"])
def test_compatible_basis_heading_cannot_reintroduce_an_unrelated_company(name):
    _, unknown, following = verify(
        f"贵州茅台2023年以营业收入为分母，{name}毛利率91.96%，归母净利率50.6%"
    )["claims"]
    for claim in (unknown, following):
        assert claim["verdict"] == "NOT_COVERED"
        assert claim["answer"]["entity"] != "600519"
        assert "贵州茅台" not in claim["asked"]


def test_compatible_denominator_preserves_only_the_accepted_context():
    _, first, second = verify(
        "贵州茅台2023年以营业收入为分母，毛利率91.96%，归母净利率50.6%"
    )["claims"]
    assert first["verdict"] == second["verdict"] == "CONSISTENT"
    assert "以营业收入为分母" in first["asked"]
    assert "贵州茅台" not in first["asked"]
    assert first["answer"]["entity"] == "600519"


def test_partial_restatement_cannot_override_a_separate_entity_scope():
    _, first, second, reset = verify(
        "母公司口径，贵州茅台2023年毛利率91.96%，贵州茅台归母净利率50.6%。"
        "贵州茅台2023年合并报表毛利率91.96%"
    )["claims"]
    assert first["verdict"] == second["verdict"] == "NOT_COVERED"
    assert reset["verdict"] == "CONSISTENT"


@pytest.mark.parametrize("clause", ["分母为营业收入", "以营业收入为分母", "（分母为营业收入）"])
def test_qualified_heading_with_only_a_field_preserves_the_known_subject(clause):
    known = verify(f"贵州茅台2023年，{clause}，毛利率91.96%")["claims"][-1]
    assert known["verdict"] == "CONSISTENT"
    assert known["answer"]["entity"] == "600519"
    unknown = verify(f"贵州茅台2023年，宁德时代{clause}，毛利率91.96%")["claims"][-1]
    assert unknown["verdict"] == "NOT_COVERED"
    assert "600519" not in unknown["asked"]
