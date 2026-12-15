"""明确行业或公司标注时，不能只凭其余代码或简称核算一条声明。"""

import pytest

from service import api


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(api, "_provider", lambda: None)


def verify(text):
    status, body = api.verify_endpoint({"text": text})
    assert status == 200
    return body["report"]


@pytest.mark.parametrize("topic", [
    "600519 2023年行业平均毛利率", "600519 2023年行业中位数毛利率", "贵州茅台2023年毛利率（同业平均）",
    "贵州茅台2023年同行业均值毛利率", "贵州茅台2023年板块平均毛利率", "600519 2023年行业毛利率均值",
    "贵州茅台2023年毛利率（宁德时代）", "600519 2023年毛利率(宁德时代)", "600519 2023年毛利率（A公司）",
    "600519 2023年毛利率（合并，宁德时代）", "贵州茅台2023年毛利率（同行中位数）",
    "宁德时代（600519）2023年毛利率", "宁德时代 (600519.SH) 2023年毛利率",
    "宁德时代（股票代码：600519）2023年毛利率", "600519（宁德时代）2023年毛利率",
    "A公司（600519）2023年毛利率", "600519（A公司）2023年毛利率",
    "宁德时代（证券代码：600519）2023年毛利率", "宁德时代（SH600519）2023年毛利率",
    "宁德时代（股票代码 600519）2023年毛利率", "宁德时代（代码：600519）2023年毛利率",
    "宁德时代（600519，上海）2023年毛利率", "宁德时代 (SH.600519) 2023年毛利率",
    "2023年毛利率（宁德时代 600519）", "600519 2023年毛利率（公司名称=宁德时代）",
    "600519 2023年毛利率（宁德时代/合并）", "600519 2023年毛利率（合并／宁德时代）",
    "600519 2023年（宁德时代）毛利率", "贵州茅台（宁德时代）2023年毛利率",
    "600519（合并）（宁德时代）2023年毛利率", "600519 2023年毛利率（宁德时代（合并））", "600519 2023年毛利率（宁德时代2023年）",
    "600519 2023年毛利率（宁德时代；合并）", "600519 2023年毛利率（宁德时代：合并）",
    "600519 2023年毛利率（公司名称：宁德时代）", "600519 2023年可比公司毛利率均值", "600519 2023年同行毛利率均值",
])
def test_conflicting_subject_blocks_question_claim_and_carry(topic):
    answer = verify(topic + "是多少？")["answer"]
    assert answer["refused"] and not answer["inputs"] and answer["gate"] == "not_reached", topic
    current, after, fresh = verify(topic + "91.96%，归母净利率50.6%，贵州茅台2023年毛利率91.96%")["claims"]
    for item in (current, after):
        assert item["verdict"] == "NOT_COVERED"
        assert item["answer"]["refused"] and not item["answer"]["inputs"]
        assert "允许的区间" not in item["reason"]
    assert fresh["verdict"] == "CONSISTENT"


@pytest.mark.parametrize("topic", [
    "贵州茅台（600519）2023年毛利率", "贵州茅台酒股份有限公司（600519.SH）2023年毛利率",
    "600519（贵州茅台）2023年毛利率", "请问贵州茅台（600519）2023年毛利率",
    "贵州茅台（股票代码：600519）2023年毛利率", "公司（600519）2023年毛利率",
    "股票代码（600519）2023年毛利率", "600519（2023年）毛利率",
    "600519 2023年毛利率（合并）", "600519 2023年毛利率（%）",
    "600519 2023年毛利率（以营业收入为分母）", "600519 2023年毛利率（贵州茅台）",
    "600519 2023年毛利率（合并范围变动后）", "600519 2023年毛利率（本期）",
    "请帮我核对贵州茅台（600519）2023年毛利率", "请帮我核对贵州茅台（证券代码：600519）2023年毛利率",
    "贵州茅台（SH600519）2023年毛利率", "贵州茅台（600519，上海）2023年毛利率",
    "600519 2023年毛利率（2023年度报告）", "600519 2023年毛利率（按合并口径）",
    "600519 2023年毛利率（年报数据）", "600519 2023年毛利率（合并数）",
    "600519 2023年毛利率（详见年报）", "2023年毛利率（贵州茅台 600519）",
    "600519 2023年毛利率（合并报表数据）", "600519 2023年毛利率（本期实际）",
    "600519 2023年毛利率（年末数）", "600519 2023年毛利率（本年度实际数）",
])
def test_known_company_and_qualifiers_preserve_official_data(topic):
    current, after = verify(topic + "91.96%，归母净利率50.6%")["claims"]
    assert current["verdict"] == after["verdict"] == "CONSISTENT"
    assert current["answer"]["entity"] == after["answer"]["entity"] == "600519"


@pytest.mark.parametrize("heading", [
    "宁德时代（600519）2023年", "600519（宁德时代）2023年",
    "宁德时代（600519）", "贵州茅台2023年毛利率（宁德时代）",
])
def test_unknown_label_in_a_heading_cannot_pass_on_a_trusted_code(heading):
    title, current, after, fresh = verify(
        heading + "\n2023年毛利率91.96%，归母净利率50.6%，贵州茅台毛利率91.96%"
    )["claims"]
    assert title["verdict"] == "NOT_CHECKABLE"
    assert current["verdict"] == after["verdict"] == "NOT_COVERED"
    assert not current["answer"]["inputs"] and not after["answer"]["inputs"]
    assert fresh["verdict"] == "CONSISTENT"


@pytest.mark.parametrize("topic", [
    "归母净利率（归属于母公司股东）", "归母净利率（归母）", "流动比率（年末值）",
    "流动比率（期末值）", "资产负债率（期末数）", "毛利率（综合）", "毛利率（年报披露）",
    "总资产收益率（ROA）", "流动比率（约数）", "流动比率（四舍五入）", "毛利率（单位：%）",
])
def test_registered_alias_or_rounding_note_is_not_a_different_company(topic):
    current, after = verify(f"600519 2023年{topic}1，毛利率91.96%")["claims"]
    assert not current["answer"]["refused"], current["reason"]
    assert after["verdict"] == "CONSISTENT"


@pytest.mark.parametrize("invalid", [
    "宁德时代（600519）毛利率91.96%", "宁德时代（600519）2023年销售额10亿元",
    "宁德时代（600519）2022年毛利率91.96%", "宁德时代（600519）2023年第四季度毛利率91.96%",
    "600519 2023年毛利率（证券简称：宁德时代）91.96%",
])
def test_a_rejected_claim_never_lends_its_mismatched_code_to_the_next_claim(invalid):
    first, next_claim = verify(invalid + "，2023年归母净利率50.6%")["claims"]
    for item in (first, next_claim):
        assert item["verdict"] == "NOT_COVERED"
        assert not item["answer"]["inputs"]
    assert "600519" not in next_claim["asked"]
