"""从两份已核导出生成复核材料。这里只查材料可追踪性，不能代替 AC-06 盲复核。"""

from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from agent.answer import FixtureSource, _shown, answer_question, render_answer
from extractor.formula import field_refs, parse_formula
from scripts import check_h2_selfcontained as check
from semantic_layer.explain import short_field_names
from semantic_layer.resolve import Registry

ROOT = Path(__file__).resolve().parents[1]
# 两份已核导出均不包含下面三项所需的全部字段。不能让「全部拒答」通过矩阵。
INCOMPLETE = {
    "net_profit_attributable_excl_nonrecurring": (
        "UNDEFINED_CONDITION_HIT", "notes.nonrecurring_pl_net_attributable_to_parent",
    ),
    "roe_weighted_average": ("UNDEFINED_CONDITION_HIT", "kpi.roe_weighted_average_disclosed"),
    "operating_cash_flow_ratio": ("UNEVALUABLE_CONDITION", "notes.reporting_period_months"),
}
TRIGGER_FIELDS = {
    "restated": "notes.restatement_flag",
    "scope_change": "notes.consolidation_scope_change",
}


def compact(value):
    return "".join(value.split())


@pytest.fixture(scope="module")
def registry():
    return Registry.load_for_query(ROOT / "metrics")


@pytest.mark.parametrize(("code", "year"), [("600519", 2023), ("600309", 2019)])
def test_replay_each_registered_definition_against_an_export(code, year, registry):
    path = ROOT / "data" / "extracted" / f"{code}_{year}.yaml"
    source = FixtureSource(path)
    export = yaml.safe_load(path.read_bytes())
    raw = export["rows"][0]
    assert INCOMPLETE.keys() < registry.definitions.keys()
    for key, definition in registry.definitions.items():
        prompt = f"{code} {year}年{definition.display_name}是多少？"
        answer = answer_question(prompt, registry, source=source)
        assert (answer.metric_id, answer.entity, answer.period) == (key, code, year), prompt
        page = render_answer(answer, definition, registry.vocabulary.descriptions)
        labels = short_field_names(definition)
        assert answer.evidence["source_pdf_sha256"] == export["meta"]["source_pdf_sha256"]
        for digest in ("source_pdf_sha256", "extraction_sha256", "execution_hash"):
            assert answer.evidence[digest] in page, (prompt, digest)
        assert not check.check_one(prompt, page), prompt
        if key in INCOMPLETE:
            reason, field = INCOMPLETE[key]
            assert answer.refused and answer.refusal["code"] == reason, prompt
            assert not answer.flags and answer.value is None
            assert field not in raw and answer.inputs == {field: _shown(None)}
            assert compact(labels[field] + _shown(None)) in compact(page)
            continue
        assert not answer.refused and answer.value is not None, prompt
        fields = set(field_refs(parse_formula(definition.formula)))
        assert fields == answer.inputs.keys() == answer.provenance.keys()
        inputs = compact(check._section(page, check.H_INPUTS))
        for field in fields:
            assert answer.inputs[field] == str(raw[field])
            where = export["provenance"][field]
            assert answer.provenance[field] == {k: where[k] for k in ("page", "column_header", "cell_state")}
            location = f"年报第{where['page']}页「{where['column_header']}」列"
            assert compact(labels[field] + str(raw[field]) + location) in inputs
            # 单独挖掉任何一个值；页码、列头、其余字段以及附录都还在。
            changed = replace(answer, inputs={**answer.inputs, field: ""})
            gaps = check.check_one(prompt, render_answer(changed, definition))
            assert any("G1" in gap for gap in gaps), (prompt, field)
        # 两份公开导出中这两个布尔值都为真，不能让标记和证据同时消失。
        expected = {f.name for f in definition.flags} & TRIGGER_FIELDS.keys()
        assert set(answer.flags) == answer.flag_inputs.keys() == expected
        for flag, entries in answer.flag_inputs.items():
            assert entries.keys() == {TRIGGER_FIELDS[flag]}
            warning = compact(page.split("可比性标记（", 1)[1].split("\n\n", 1)[0])
            for field, item in entries.items():
                assert raw[field] is True and item["value"] == "是"
                assert compact(labels[field] + f"是年报第{item['page']}页") in warning
                for prop in ("page", "column_header", "cell_state"):
                    assert item[prop] == export["provenance"][field][prop]


def test_missing_warning_needs_both_the_offending_field_and_the_rule(registry):
    source = FixtureSource(ROOT / "data" / "extracted" / "600519_2023.yaml")
    answer = answer_question("600519 2023年经营现金流量比率", registry, source=source)
    definition = registry.definitions[answer.metric_id]
    page = render_answer(answer, definition)
    assert check.classify(page) == "flag_missing"
    assert not check.check_one("example", page)
    assert not check.check_one("example", page.replace("\n", "\r\n"))
    assert "↳ flags.period_length_mismatch" in page
    assert "notes.reporting_period_months" in answer.inputs
    swapped = page.replace(check.H_FLAG_MISSING, check.H_WHY_HIT)
    for broken in (
        render_answer(replace(answer, inputs={}), definition),
        swapped,
        swapped.replace("↳ flags.period_length_mismatch", "↳ ").replace("↳ UNEVALUABLE_CONDITION", "↳ "),
        page.replace("↳ flags.period_length_mismatch", "↳ flags.unknown"),
        render_answer(replace(answer, refusal=dict(answer.refusal, detail="")), definition),
        page.replace("notes.reporting_period_months\n", "notes.other\n"),
        page.replace("↳ flags.period_length_mismatch", "↳ "),
        page.replace("↳ UNEVALUABLE_CONDITION", "↳ UNAVAILABLE"),
        page.replace("  这次执行\n", ""),
        page.replace("notes.reporting_period_months != 12", "notes.other != 12"),
    ):
        assert check.check_one("example", broken)


@pytest.mark.parametrize(("code", "year", "page"), [("600309", 2019, 169), ("600519", 2023, 120)])
def test_note_section_page_does_not_claim_to_pinpoint_a_checkbox(code, year, page, registry):
    source = FixtureSource(ROOT / "data" / "extracted" / f"{code}_{year}.yaml")
    answer = answer_question(f"{code} {year} 年少数股东权益占比", registry, source=source)
    rendered = render_answer(answer, registry.definitions[answer.metric_id])
    assert f"年报第 {page} 页起" in rendered
    assert "合并范围的变更" in rendered and "后续页" in rendered
