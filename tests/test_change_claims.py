"""变动、比较和跨行区间不按年度水平等值判定。"""

import pytest

from service import api


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(api, "_provider", lambda: None)


def claims(fragment):
    status, body = api.verify_endpoint({"text": "贵州茅台 2023 年" + fragment})
    assert status == 200
    return body["report"]["claims"]


@pytest.mark.parametrize("fragment", [
    "毛利率变动91.96%", "毛利率（变动率）0.2%", "毛利率变化幅度为0.2%",
    "毛利率回升0.2%", "毛利率上行0.1%", "毛利率下调了0.2%", "毛利率下滑0.1%",
    "毛利率下行0.2%", "毛利率增幅91.96%", "毛利率降幅为2%", "毛利率跌幅为2%",
    "毛利率增速0.2%", "毛利率同 比 下 降3%", "营业收入同比增长率变动3%",
    "毛利率高出同行91.96%", "毛利率比同行高3%", "毛利率较行业平均水平低0.3%",
    "毛利率大幅下行了约2%", "毛利率较同业平均值高2%", "毛利率降2%", "毛利率涨了2%",
    "毛利率变动（%）3", "毛利率（变动率%）3",
])
def test_change_is_not_the_reported_level(fragment):
    claim, = claims(fragment)
    assert claim["verdict"] == "NOT_COVERED"
    assert "变动" in claim["reason"] or "等值" in claim["reason"]
    assert "允许的区间" not in claim["reason"]


@pytest.mark.parametrize("fragment, verdict", [
    ("营业收入同比增长率19.01%", "CONSISTENT"),
    ("营收同比增长19.01%", "AMBIGUOUS_BASIS"),
    ("营业收入增长率19.01%", "AMBIGUOUS_BASIS"),
    ("毛利率约91.96%", "CONSISTENT"),
    ("毛利率（合并范围变动后）91.96%", "CONSISTENT"),
    ("毛利率（无变动）91.96%", "CONSISTENT"),
    ("毛利率91.96%（没有明显变化）", "CONSISTENT"),
    ("毛利率为−91.96%", "INCONSISTENT"),
    ("流动比率 -4.62", "INCONSISTENT"),
])
def test_plain_levels_still_use_the_registered_metric(fragment, verdict):
    claim, = claims(fragment)
    assert claim["verdict"] == verdict
    assert "允许的区间" in claim["reason"]


@pytest.mark.parametrize("fragment", [
    "毛利率超90%", "毛利率已破90%", "毛利率未超92%", "毛利率不止90%",
    "毛利率上限92%", "毛利率下限90%", "毛利率最少90%", "毛利率90%多",
    "毛利率不 高 于92%", "毛利率91.96%以 上", "毛利率91.96%\n以 下",
    "毛利率91.96%以\n下", "毛利率接近92.00%", "毛利率91.96% 以\n上", "毛利率91.96%\n以\n上",
])
def test_thresholds_are_not_equalities(fragment):
    claim, = claims(fragment)
    assert claim["verdict"] == "NOT_COVERED"
    assert "等值" in claim["reason"]


@pytest.mark.parametrize("separator", [
    "—\n", "\n—", "\n—\n", "–\n", "－\n", "−\n", "\n-", " -\n", "\n- ", "——\n",
    " 和\n", "\n与",
])
def test_wrapped_range_does_not_judge_the_first_endpoint(separator):
    first, next_claim = claims("毛利率在90%" + separator + "92%之间，流动比率4.62")
    assert first["verdict"] == "NOT_COVERED"
    assert "不止一个数" in first["reason"]
    assert next_claim["verdict"] == "CONSISTENT"


@pytest.mark.parametrize("endpoint", [
    "176475百万元", "176475.00百万元", "176475．00", "2023.12亿元", "20231231元",
])
def test_numeric_range_endpoint_is_not_a_company_or_date(endpoint):
    first, second = claims(f"营运资金在176474百万元—\n{endpoint}，流动比率4.62")
    assert first["verdict"] == "NOT_COVERED" and "不止一个数" in first["reason"]
    assert second["verdict"] == "CONSISTENT"


@pytest.mark.parametrize("next_line", [
    "- 600309 2019 年流动比率4.62", "- 2023 年毛利率91.96%", "− 归母净利率50.6%",
    "- 600309.SH 2019年毛利率22.9%", "- 000001.sz 2023年流动比率4.62",
    "- 830799.BJ 2023年流动比率4.62", "- 2023-12-31流动比率4.62",
    "- 2023/6/30流动比率4.62", "- 2023.12.31流动比率4.62", "- 20231231流动比率4.62",
    "- 2023Q1流动比率4.62", "- 2023 q3 流动比率4.62", "- 2023H1流动比率4.62",
])
def test_a_new_bullet_is_not_a_range(next_line):
    first, _ = claims("毛利率91.96%\n" + next_line)
    assert first["verdict"] == "CONSISTENT"
