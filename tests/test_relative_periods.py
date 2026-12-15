"""相对时间阻断期间的承接，不抹掉上一句已知的公司。"""

import pytest

from agent.intent import parse_intent
from semantic_layer.resolve import Refusal
from service import api


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(api, "_provider", lambda: None)


def verify(text):
    status, body = api.verify_endpoint({"text": text})
    assert status == 200
    return body["report"]


@pytest.mark.parametrize("fragment", [
    "600519下一年度毛利率22.9%", "次年毛利率91.96%", "下年度毛利率91.96%",
    "下期毛利率91.96%", "前一个会计年度毛利率91.96%", "下个财年毛利率91.96%",
    "上个报告期毛利率91.96%", "上一报告期毛利率91.96%", "毛利率（上个年度）91.96%",
    "毛利率91.96%（上一个报告期）", "毛利率（下 一 会 计 期 间）91.96%",
    "毛利率91.96%（上一 会计 年度）", "毛利率91.96%（上个报告期）", "下 一 报 告 期毛利率91.96%",
    "600519上一报告年度毛利率91.96%", "上一报告期间毛利率91.96%", "600519上个会计期毛利率91.96%",
    "600519合并口径下期流动比率4.62", "600519合并口径下年毛利率22.9%",
    "600519前期末流动比率4.62", "600519次期毛利率22.9%", "600519上月毛利率22.9%",
    "600519下一财政年度毛利率22.9%", "上一财务年度毛利率91.96%",
    "毛利率（下月）22.9%", "上个月毛利率91.96%", "下个月毛利率91.96%",
    "本月毛利率91.96%", "次月毛利率91.96%",
])
def test_relative_period_does_not_reuse_or_republish_the_anchor_year(fragment):
    first, relative, following, fresh = verify(
        f"贵州茅台2023年毛利率91.96%，{fragment}，归母净利率50.6%，2023年毛利率91.96%"
    )["claims"]
    assert first["verdict"] == fresh["verdict"] == "CONSISTENT"
    assert fresh["answer"]["entity"] == "600519"
    for claim in (relative, following):
        assert claim["verdict"] == "NOT_COVERED"
        assert "期间 2023" not in (claim["inherited"] or "")
        assert "2023" not in claim["asked"]
        assert claim["answer"]["refused"] and not claim["answer"]["inputs"]


@pytest.mark.parametrize("when", [
    "下一年", "上一个年度", "次年", "上一报告期", "上个会计年度", "上期", "下一会计期间",
    "前期末", "次期", "上月", "下月", "上一财政年度", "下一个财务年度", "合并口径下期",
])
def test_relative_time_is_refused_even_when_the_publication_year_is_explicit(when):
    question = verify(f"600519 2023年报中{when}毛利率是多少？")["answer"]
    assert question["refused"] and question["gate"] == "not_reached"
    claim, = verify(f"600519 2023年报中{when}毛利率91.96%")["claims"]
    assert claim["verdict"] == "NOT_COVERED"

    def unexpected(_):
        pytest.fail("相对期间不能交给别名模型")

    intent = parse_intent(f"600519 2023年报中{when}盈利如何", api._registry(), unexpected)
    assert isinstance(intent, Refusal)


def test_relative_heading_does_not_disappear_before_a_complete_claim():
    title, claim, following, fresh = verify(
        "上个报告期\n600519 2023年毛利率91.96%，归母净利率50.6%，2023年毛利率91.96%"
    )["claims"]
    assert title["verdict"] == "NOT_CHECKABLE"
    assert claim["verdict"] == following["verdict"] == "NOT_COVERED"
    assert "上个报告期" in claim["asked"]
    assert fresh["verdict"] == "CONSISTENT"


def test_a_relative_period_cannot_hide_a_new_company():
    _, relative, year_only, fresh = verify(
        "贵州茅台2023年毛利率91.96%，宁德时代上个报告期毛利率22.9%，"
        "2023年归母净利率50.6%，600519 2023年毛利率91.96%"
    )["claims"]
    for claim in (relative, year_only):
        assert claim["verdict"] == "NOT_COVERED"
        assert "600519" not in claim["asked"]
    assert fresh["verdict"] == "CONSISTENT"


@pytest.mark.parametrize("text", [
    "本次年度报告披露的600519 2023年毛利率91.96%",
    "此次年报披露的600519 2023年毛利率91.96%",
    "600519 2023年合并口径下年末流动比率4.62",
    "600519 2023年合并口径下期末流动比率4.62",
    "600519 2023年合并口径下年度毛利率91.96%",
    "600519 2023年合并口径下年报毛利率91.96%",
    "600519 2023年当前期末流动比率4.62",
])
def test_words_across_an_annual_report_or_accounting_basis_are_not_dates(text):
    claim, = verify(text)["claims"]
    assert claim["verdict"] == "CONSISTENT"


@pytest.mark.parametrize("text", [
    "本次年度报告披露的600519 2023年次年毛利率91.96%",
    "600519 2023年合并口径下期初流动比率4.62",
])
def test_annual_report_and_basis_exceptions_do_not_suppress_another_marker(text):
    claim, = verify(text)["claims"]
    assert claim["verdict"] == "NOT_COVERED"


@pytest.mark.parametrize("metric", [
    "本期期间费用率", "营业收入同比增长率", "应收账款周转期",
    "当前期间费用率", "合并口径下期间费用率", "本次期间费用率",
])
def test_registered_metric_names_are_not_relative_periods(metric):
    answer = verify(f"600519 2023年{metric}是多少？")["answer"]
    assert not answer["refused"] and answer["value"] is not None
