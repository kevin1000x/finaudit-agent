"""C5 的诊断实验独立于产品计分，正反样本均有已知方向和答案。"""

import pytest

from eval import h3


def test_vector_ranking_comes_from_text_and_query():
    docs = {"a": "销货收入", "b": "购入材料", "c": "购入材料"}
    assert h3.rank("购入", docs) == ["b", "c", "a"]
    assert h3.rank("销货", docs)[0] == "a"


def test_purchase_is_not_sale_and_partial_context_is_not_negative_evidence():
    report = h3.run()
    literal, positive = report["literal"], report["reversed_last_trade"]
    assert literal["relations"][-1] == ("本公司", "C")
    assert literal["walk"] == []
    assert literal["vector"][-1]["answer"] == []
    assert positive["walk"] == [("本公司", "A", "B", "C", "本公司")]
    assert positive["vector"][-1]["answer"] == positive["walk"]
    for experiment in (literal, positive):
        assert experiment["vector"][0]["answer"] is None


def test_no_reversed_edges_or_repeated_intermediate_stops():
    edges = [("X", "A"), ("B", "A"), ("A", "X"), ("A", "B"), ("B", "C")]
    assert set(h3.paths("X", edges)) == {
        ("X", "A"), ("X", "A", "B"), ("X", "A", "B", "C"), ("X", "A", "X")
    }


def test_real_policy_is_named_explicitly_and_shared_fields_are_not_metric_dependencies():
    report = h3.run()["named_policy"]
    expected = {
        "accounts_payable_turnover_days", "current_ratio", "debt_to_asset_ratio",
        "gross_profit_margin", "interest_bearing_debt_ratio", "net_working_capital",
        "period_expense_ratio",
    }
    assert report["definitions"] == 20
    assert {p[-1] for p in report["walk"]} == expected
    assert all(len(p) == 2 for p in report["walk"])
    assert report["direct_scan"] == report["walk"] == report["vector"][-1]["answer"]
    assert report["vector"][0]["answer"] != report["walk"]
    assert len(report["vector"][-1]["hits"]) == 20


def test_freeze_failure_aborts_before_experiment(monkeypatch):
    monkeypatch.setattr(h3, "verify_freeze", lambda directory: (False, ["坏题面"]))
    with pytest.raises(ValueError, match="坏题面"):
        h3.run()


def test_ablating_question_facts_keeps_source_and_changes_retrieval():
    result = h3.run()
    positive = result["reversed_last_trade"]
    assert positive["blind_vector"][-1]["answer"] == positive["walk"]
    assert positive["blind_vector"][0]["hits"] != positive["vector"][0]["hits"]
    assert len(result["execution_hash"]) == 64
    assert result == h3.run()


def test_incomplete_definitions_do_not_look_like_empty_closure(monkeypatch):
    registry = h3.Registry.load(h3.REPO_ROOT / "metrics")
    del registry.definitions["current_ratio"]
    monkeypatch.setattr(h3.Registry, "load", lambda *_: registry)
    with pytest.raises(ValueError, match="20"):
        h3.run()
