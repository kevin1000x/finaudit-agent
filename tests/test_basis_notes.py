import pytest
from semantic_layer.resolve import Registry


@pytest.fixture(scope="module")
def registry():
    return Registry.load()


def test_retrieves_versions_and_binds_evidence(registry):
    from knowledge.basis import explain

    note = explain("扣非净利润跨年能直接比较吗", registry)
    assert note["metric_definition_version"] == 2
    assert [s["version"] for s in note["data_source"]] == ["2008", "2023"]
    assert "股份支付" in note["analysis"]
    assert "不可直接比较" in note["analysis"]
    assert note == explain(note["query"], registry)
    assert note["execution_hash"] != explain("非经常性损益", registry)["execution_hash"]


def test_links_specific_rule_and_general_rule(registry):
    from knowledge.basis import explain

    answer = explain("新收入准则如何影响营业收入同比增长率", registry)
    assert [s["locator"] for s in answer["data_source"]] == ["第四十三条", "第六条"]
    assert "对可比期间信息不予调整" in answer["data_source"][0]["excerpt"]
    assert "重述" in answer["analysis"]
    assert "补充" in answer["analysis"] and "第十一条至第十六条" in answer["analysis"]
    rd = explain("研发费用是哪年开始单独列示的", registry)
    assert "2018" in rd["analysis"]
    assert "第 5 页" in rd["data_source"][0]["locator"]


@pytest.mark.parametrize("query", ["毛利率", "非经常性损益与研发费用", ""])
def test_unknown_and_combined_topics_do_not_guess(registry, query):
    from knowledge.basis import explain

    with pytest.raises(LookupError):
        explain(query, registry)


def test_definition_drift_does_not_relabel_notes():
    from knowledge.basis import explain

    registry = Registry.load()
    registry.definitions["period_expense_ratio"].version += 1
    with pytest.raises(ValueError):
        explain("期间费用率", registry)


def test_c4_checks_versions_and_required_conclusions():
    from eval.c4 import run, score
    from eval.run import EVAL_ROOT, load_cases

    rows = run()
    assert len(rows) == 3
    assert all(row["passed"] for row in rows)
    case = next(c for c in load_cases(EVAL_ROOT / "frozen-01") if c["id"] == "Q-C4-001")
    note = rows[0]["note"]
    assert not score(case, dict(note, data_source=note["data_source"][1:]))
    from knowledge.basis import execution_hash
    changed = dict(note, analysis="可直接比较")
    changed["execution_hash"] = execution_hash(changed)
    assert not score(case, changed)


def test_c4_detects_altered_evidence_even_after_rehash():
    from eval.c4 import run, score
    from eval.run import EVAL_ROOT, load_cases
    from knowledge.basis import execution_hash

    case = next(c for c in load_cases(EVAL_ROOT / "frozen-01") if c["id"] == "Q-C4-003")
    note = run()[2]["note"]
    assert not score(case, dict(note, execution_hash="0" * 64))
    for key in ("url", "locator", "excerpt"):
        changed = dict(note, data_source=[{**note["data_source"][0], key: "错误"}, note["data_source"][1]])
        changed["execution_hash"] = execution_hash(changed)
        assert not score(case, changed)
