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


@pytest.mark.parametrize("metric_id", [
    "period_expense_ratio", "net_profit_attributable_excl_nonrecurring", "revenue_growth_yoy",
])
def test_all_registered_names_route_to_the_same_note(registry, metric_id):
    from knowledge.basis import explain

    definition = registry.definitions[metric_id]
    canonical = explain(metric_id, registry)
    for alias in [definition.display_name, *definition.aliases]:
        note = explain(f"{alias}与{definition.display_name}跨年可比吗", registry)
        assert note["metric_id"] == explain(alias, registry)["metric_id"] == metric_id
        assert note["metric_definition_version"] == definition.version
        assert note["analysis"] == canonical["analysis"]
        assert note["data_source"] == canonical["data_source"]


@pytest.mark.parametrize("query", [
    "期间费用率和营业收入增长率", "收入准则对三费占比的影响",
    "扣非后净利润与收 入 同 比", "period_expense_ratio 和非经常性损益",
])
def test_registered_alias_cannot_hide_a_second_topic(registry, query):
    from knowledge.basis import explain

    with pytest.raises(LookupError):
        explain(query, registry)


def test_semantic_drift_at_same_version_rejects_static_explanation(tmp_path):
    import yaml
    from knowledge.basis import explain

    registry = Registry.load()
    definition = registry.definitions["revenue_growth_yoy"]
    metric = yaml.safe_load(definition.path.read_text(encoding="utf-8"))
    definition.path = tmp_path / definition.path.name
    # D-034 只改给人读的备注不影响口径。
    metric["derivation"]["note"] = "另一段解释"
    definition.path.write_text(yaml.safe_dump(metric), encoding="utf-8")
    assert explain("收入准则", registry)["metric_id"] == definition.metric_id

    # 改动条款号会使原说明引用的依据失效。
    metric["standard_basis"][-1]["article"] = "其他条款"
    definition.path.write_text(yaml.safe_dump(metric), encoding="utf-8")
    with pytest.raises(ValueError, match="指纹"):
        explain("收入准则", registry)


@pytest.mark.parametrize("altered", [None, "0" * 64, "not-a-digest"])
def test_c4_rehash_does_not_authorize_a_different_definition(registry, altered):
    from eval.c4 import score
    from eval.run import EVAL_ROOT, load_cases
    from knowledge.basis import execution_hash, explain

    case = next(c for c in load_cases(EVAL_ROOT / "frozen-01") if c["id"] == "Q-C4-003")
    note = explain(case["question"], registry)
    assert score(case, note)
    if altered is None:
        del note["metric_fingerprint"]
    else:
        note["metric_fingerprint"] = altered
    note["execution_hash"] = execution_hash(note)
    assert not score(case, note)


@pytest.mark.parametrize("field, value", [("version", 2.0), ("sha256", "x" * 64), ("sha256", "A" * 64)])
def test_invalid_fingerprint_record_cannot_authorize_a_note(tmp_path, monkeypatch, field, value):
    import json
    from knowledge import basis

    metric_id = "period_expense_ratio"
    record = {"version": 2, "sha256": "1" * 64, field: value}
    monkeypatch.setattr(basis, "_METRICS", tmp_path)
    (tmp_path / "_fingerprints.json").write_text(
        json.dumps({"definitions": {metric_id: record}}), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="指纹"):
        basis.registered_fingerprint(metric_id, 2)


def test_missing_reference_table_rejects_a_previously_valid_note(tmp_path, monkeypatch, registry):
    from eval.c4 import score
    from eval.run import EVAL_ROOT, load_cases
    from knowledge import basis

    case = next(c for c in load_cases(EVAL_ROOT / "frozen-01") if c["id"] == "Q-C4-002")
    note = basis.explain(case["question"], registry)
    assert score(case, note)
    monkeypatch.setattr(basis, "_METRICS", tmp_path)
    assert not score(case, note)
    with pytest.raises(OSError):
        basis.explain(case["question"], registry)


@pytest.mark.parametrize("query", [
    "my_period_expense_ratio_adjusted", "revenue_growth_yoy1", "应收账款占营业收入同比例增长",
])
def test_embedded_identifier_or_unrelated_phrase_is_not_a_topic(registry, query):
    from knowledge.basis import explain

    with pytest.raises(LookupError):
        explain(query, registry)


def test_valid_metric_mentions_keep_word_boundaries(registry):
    from knowledge.basis import explain

    for query in ["请解释revenue_growth_yoy的口径", "metric revenue_growth_yoy 口径", "营业收入同比有变化吗"]:
        assert explain(query, registry)["metric_id"] == "revenue_growth_yoy"


def test_c4_requires_text_even_if_container_keys_match_all_markers(registry):
    from eval.c4 import _MARKERS, score
    from eval.run import EVAL_ROOT, load_cases
    from knowledge.basis import execution_hash, explain

    case = next(c for c in load_cases(EVAL_ROOT / "frozen-01") if c["id"] == "Q-C4-003")
    note = explain(case["question"], registry)
    assert score(case, note)
    for bad in [dict.fromkeys(_MARKERS[case["id"]]), list(_MARKERS[case["id"]]), None]:
        altered = dict(note, analysis=bad)
        altered["execution_hash"] = execution_hash(altered)
        assert not score(case, altered)
