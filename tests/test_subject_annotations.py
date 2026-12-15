"""括号内的主体也会切断跨句承接。"""

import pytest

from service import api


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(api, "_provider", lambda: None)


def verify(second):
    status, body = api.verify_endpoint({"text": (
        f"贵州茅台2023年毛利率91.96%，{second}，归母净利率50.6%，贵州茅台流动比率4.62"
    )})
    assert status == 200
    first, current, after, fresh = body["report"]["claims"]
    assert first["verdict"] == fresh["verdict"] == "CONSISTENT"
    return current, after


@pytest.mark.parametrize("second", [
    "营运资金（宁德时代 单位：美元）1764.7491亿元", "营运资金（宁德时代按美元计）1764.7491亿元",
    "毛利率（宁德时代）22.9%", "毛利率91.96%(宁德时代)", "毛利率（行业平均）91.96%",
    "其中毛利率（合并报表，五粮液）91.96%", "毛利率（2023年，同行）91.96%",
    "毛利率（CATL）22.9%", "毛利率（本期（宁德时代））22.9%",
    "毛利率（ＣＡＴＬ）22.9%", "毛利率（合并（本期），宁德时代）22.9%",
    "（毛利率：宁德时代）22.9%", "毛利率（A公司）22.9%", "毛利率（公司A）22.9%",
    "毛利率（A 公司）22.9%", "毛利率（本报告期，A公司）22.9%",
    "毛利率（单位：%，宁德时代）22.9%", "毛利率（分母为营业收入，宁德时代）22.9%",
])
def test_annotation_never_reuses_previous_company(second):
    current, after = verify(second)
    for item in (current, after):
        assert item["verdict"] == "NOT_COVERED", item["reason"]
        assert "600519" not in item["asked"]
        assert "主体" not in (item["inherited"] or "")
        assert not item["answer"]["inputs"]
    assert "没有沿用前一句的主体" in current["reason"]


@pytest.mark.parametrize("second", [
    "毛利率（合并报表）91.96%", "本年毛利率（合并口径）91.96%",
    "毛利率（合并报表（年报），分母为营业收入）91.96%", "毛利率91.96%（以营业收入为分母）",
    "毛利率91.96%（本期）", "毛利率（2023年度）91.96%", "毛利率（%）91.96%",
    "营运资金（金额单位：亿元）1764.7491", "营运资金（单位：人民币元）176474906320.08",
    "毛利率（本公司）91.96%", "毛利率（该公司）91.96%", "毛利率（合并、全年）91.96%",
    "营运资金1,764.7491亿元", "营运资金176,474,906,320.08元", "毛利率（本次年度报告）91.96%",
    "流动比率（报告期末）4.62", "流动比率（年末）4.62", "流动比率（本报告期）4.62",
    "流动比率（合并报表口径）4.62", "流动比率（合并口径下）4.62", "流动比率（无变动）4.62",
    "（流动比率）4.62", "归母净利率（2023年报）50.6%",
])
def test_basis_year_and_unit_are_not_another_company(second):
    for item in verify(second):
        assert item["verdict"] == "CONSISTENT", item["reason"]
        assert item["answer"]["entity"] == "600519"
        assert "主体 600519" in item["inherited"]
