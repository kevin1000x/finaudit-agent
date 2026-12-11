"""用现场渲染的证据检查 G1，页码和列头不能代替计算输入。"""

from dataclasses import replace
from pathlib import Path

import pytest

from agent.answer import Answer, FixtureSource, answer_question, render_answer
from scripts import check_h2_selfcontained as check
from semantic_layer.resolve import Registry


ROOT = Path(__file__).resolve().parents[1]


def test_年报页码列头和空格说明不能替代输入金额():
    registry = Registry.load_for_query(ROOT / "metrics")
    source = FixtureSource(ROOT / "data/extracted/600519_2023.yaml")
    answer = answer_question("600519 2023 年有息负债率", registry, source=source)
    assert not answer.refused and answer.inputs and answer.provenance
    definition = registry.definitions[answer.metric_id]
    assert check.check_one("sample", render_answer(answer, definition)) == []

    # 保留每一项的页码、日期和说明，只去掉计算取值。
    missing = replace(answer, inputs=dict.fromkeys(answer.inputs, ""))
    page = render_answer(missing, definition)
    assert any(check.H_INPUTS in gap for gap in check.check_one("sample", page))


@pytest.mark.parametrize("field", ["营业成本", "营业成本（2023年度）", "营业成本 2023年度", "调整与否"])
def test_同节另一项有金额也不能代替缺少的取值(field):
    answer = Answer(
        question="示例", question_sha256="sample", value="0.2",
        inputs={"营业收入": "100", field: ""},
        provenance={field: {"page": 45, "column_header": "2023年度"}},
    )
    gaps = check.check_one("sample", render_answer(answer))
    assert any(check.H_INPUTS in gap for gap in gaps)


@pytest.mark.parametrize("value", [
    "0", "-12.34", "1E-7", "是", "否", "（空值）", "（缺失：数据源里没有这一行）",
])
@pytest.mark.parametrize("length", [27, 31])
def test_折行的取值仍可辨认(value, length):
    answer = Answer(
        question="示例", question_sha256="sample", value="0",
        inputs={"长" * length: value},
    )
    assert check.check_one("sample", render_answer(answer)) == []
