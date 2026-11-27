"""`D-049`（台账 `N-99`）：抽取失败分两级。

- 共用前提缺失（报表范围、期间、单位与币种）⇒ **整表拒答**，同一份年报的其他表照常抽；
- 单一标签失配（一条标签在整份 PDF 上零命中）⇒ **只拒这一个字段**，其余照常。

这一组的重心是三种负控制：**错列、错报表、缺单位**。放宽之后，共用前提的失败
不许降级成逐字段 —— 否则同一张表里「凑巧绑得上」的字段会从错的列、错的表、
错的量纲上取数，而每一条单看都形态合法。
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest
import yaml

from extractor import record as rec
from extractor.mapping import load_pdf_mapping
from extractor.pipeline import (
    DEFAULT_EXTRACTION_PLAN,
    ExtractionSource,
    StatementView,
    extract_batch,
    extract_records,
)
from extractor.record import RecordKind, SourceFreshness
from semantic_layer.resolve import Refusal, RefusalCode

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURE = Path(__file__).parent / "fixtures" / "maotai_2023_bs_rows.json"
REAL_MAPPING_DIR = REPO_ROOT / "data" / "mappings" / "pdf"
PDF = REPO_ROOT / "data" / "raw" / "600519_2023.pdf"

ROW_VALUED = {RecordKind.STATEMENT_LINE, RecordKind.KPI_DISCLOSED}


@pytest.fixture(scope="module")
def raw() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def view(raw) -> StatementView:
    return StatementView.from_dict(raw)


@pytest.fixture(scope="module")
def bs():
    return load_pdf_mapping("bs", REAL_MAPPING_DIR)


@pytest.fixture
def source(raw) -> ExtractionSource:
    return ExtractionSource(
        stock_code=raw["source"]["stock_code"],
        fiscal_year=raw["source"]["fiscal_year"],
        pdf_sha256=raw["source"]["pdf_sha256"],
        source_url="file://fixture",
        freshness=SourceFreshness.REUSED_CACHED,
    )


def _bs_with(tmp_path: Path, field_id: str, **changes):
    """真实 `bs.yaml` 只改一条，其余条目原样。"""
    data = yaml.safe_load((REAL_MAPPING_DIR / "bs.yaml").read_text(encoding="utf-8"))
    hits = [e for e in data["entries"] if e["field_id"] == field_id]
    assert len(hits) == 1, f"bs.yaml 里应当恰好有一条 {field_id}"
    hits[0].update(changes)
    (tmp_path / "bs.yaml").write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return load_pdf_mapping("bs", tmp_path)


def _label_typo(tmp_path: Path, field_id: str):
    return _bs_with(
        tmp_path, field_id, label_variants=[{"label_fragments": ["这份年报上不存在的写法"]}]
    )


def _shape(batch) -> dict:
    """批次的形状，只计算不断言（断言写在测试体里，门禁 R1 不收间接断言 helper）。"""
    return {
        "records": [r.field_id for r in batch.records],
        "unavailable": {u.field_id for u in batch.unavailable},
        "scopes": {u.scope for u in batch.unavailable},
        "reasons": len({u.reason for u in batch.unavailable}),
    }


def _table_refused(mapping) -> dict:
    """整表拒答应有的形状：一条记录都没有，每个行值类字段都记为 `TABLE`，且是同一条原因。"""
    return {
        "records": [],
        "unavailable": {e.field_id for e in mapping.entries if e.kind in ROW_VALUED},
        "scopes": {rec.UnavailableScope.TABLE},
        "reasons": 1,
    }


# --------------------------------------------------------------------------
# 单一标签失配：只拒这一个字段
# --------------------------------------------------------------------------


def test_一条标签零命中只拒这一个字段_其余照常抽(tmp_path, view, source):
    mapping = _label_typo(tmp_path, "bs.lease_liabilities")
    batch = extract_records(view, mapping, source)

    assert batch.by_field("bs.lease_liabilities") is None
    [item] = [u for u in batch.unavailable if u.field_id == "bs.lease_liabilities"]
    assert item.scope is rec.UnavailableScope.FIELD
    assert "整份 PDF" in item.reason  # `L-36` 的判断原样留着，只是不再整份中止
    others = {e.field_id for e in mapping.entries} - {"bs.lease_liabilities"}
    assert {r.field_id for r in batch.records} == others


def test_依赖抽不到字段的指标拒算_理由带上原因(tmp_path, view, source):
    from extractor.formula import compute_metric
    from extractor.reconcile import reconcile_batch

    batch = extract_records(view, _label_typo(tmp_path, "bs.lease_liabilities"), source)
    assert reconcile_batch(batch).passed is True  # 恒等式三项都在，闸门照样过
    result = compute_metric("interest_bearing_debt_ratio", batch)
    assert isinstance(result, Refusal), result
    assert "bs.lease_liabilities" in result.detail
    assert "整份 PDF" in result.detail


def test_闸门字段抽不到时整批照旧拒答_理由带上原因(tmp_path, view, source):
    """`D-018` 不变：恒等式三项缺任一，闸门不通过，整批不产出数值。"""
    from extractor.formula import compute_metric
    from extractor.reconcile import reconcile_batch

    batch = extract_records(view, _label_typo(tmp_path, "bs.total_equity"), source)
    gate = reconcile_batch(batch)
    assert gate.passed is False
    assert gate.missing_fields == ("bs.total_equity",)
    result = compute_metric("debt_to_asset_ratio", batch)
    assert isinstance(result, Refusal), result
    assert result.code is RefusalCode.RECONCILIATION_FAILED
    assert "整份 PDF" in result.detail


# --------------------------------------------------------------------------
# 三种负控制：共用前提缺失必须整表拒答，不得降级成逐字段
# --------------------------------------------------------------------------


def test_负控制_错列_要的期间列绑不上时整表拒答(tmp_path, view, source):
    """只有一条要 `本期发生额`（资产负债表上没有这一列），**另外十四条的列都绑得上**。

    逐字段处理的话那十四条会照常产出 —— 而它们所在的表头刚刚被证明与映射对不上。
    """
    mapping = _bs_with(tmp_path, "bs.total_assets", column_header="本期发生额")
    batch = extract_records(view, mapping, source)
    assert _shape(batch) == _table_refused(mapping)
    assert "本期发生额" in batch.unavailable[0].reason


def test_负控制_错报表_视图不是要抽的那张表时整表拒答(view, bs, source):
    """母公司资产负债表的行项目是合并表的真子集，逐行都匹配得上 —— 所以必须在表一级拦。"""
    wrong = dataclasses.replace(view, anchor=dataclasses.replace(view.anchor, title="母公司资产负债表"))
    batch = extract_records(wrong, bs, source)
    assert _shape(batch) == _table_refused(bs)
    assert "母公司资产负债表" in batch.unavailable[0].reason


@pytest.mark.parametrize("attr, word", [("unit", "单位"), ("currency", "币种")])
def test_负控制_缺单位或币种时整表拒答(view, bs, source, attr, word):
    crippled = dataclasses.replace(view, header=dataclasses.replace(view.header, **{attr: ""}))
    batch = extract_records(crippled, bs, source)
    assert _shape(batch) == _table_refused(bs)
    assert word in batch.unavailable[0].reason


# --------------------------------------------------------------------------
# 批次的不变量：一个字段要么是记录，要么是抽不到，不能两样都是
# --------------------------------------------------------------------------


def _unavailable(field_id: str) -> "rec.UnavailableField":
    return rec.UnavailableField(
        field_id=field_id,
        namespace="bs",
        statement="合并资产负债表",
        scope=rec.UnavailableScope.FIELD,
        reason="测试用的原因",
    )


def test_已有记录的字段不能再记为抽不到(view, bs, source):
    batch = extract_records(view, bs, source)
    with pytest.raises(ValueError, match="bs.total_assets"):
        batch.add_unavailable(_unavailable("bs.total_assets"))


def test_记为抽不到的字段不能再补一条记录(tmp_path, view, bs, source):
    full = extract_records(view, bs, source)
    partial = extract_records(view, _label_typo(tmp_path, "bs.lease_liabilities"), source)
    with pytest.raises(ValueError, match="bs.lease_liabilities"):
        partial.add_record(full.by_field("bs.lease_liabilities"))


def test_闩死之后不接受抽不到(view, bs, source):
    from extractor.reconcile import reconcile_batch

    batch = extract_records(view, bs, source)
    reconcile_batch(batch)
    with pytest.raises(ValueError, match="闩死"):
        batch.add_unavailable(_unavailable("bs.不存在的字段"))


def test_一个字段都没抽到时整份拒答(view, bs, source):
    from extractor.pipeline import _batch_or_refusal

    wrong = dataclasses.replace(view, anchor=dataclasses.replace(view.anchor, title="母公司资产负债表"))
    result = _batch_or_refusal(extract_records(wrong, bs, source))
    assert isinstance(result, Refusal), result
    assert result.code is RefusalCode.UNAVAILABLE
    assert "母公司资产负债表" in result.detail

    full = extract_records(view, bs, source)
    assert _batch_or_refusal(full) is full


# --------------------------------------------------------------------------
# 真实年报（本机语料；PDF 永不进版本控制，没有就 skip）
# --------------------------------------------------------------------------


def test_真实年报_负控制_会计年度报晚一年时三张表整表拒答_附注照抽():
    """茅台 2023 年报按 2024 年度去抽：版面上的 `2023年度` 被解成「上期金额」。

    🔴 这正是逐字段会出事的地方：`is.operating_revenue_prior_as_presented` 要的是上期列，
    它**绑得上** —— 绑到的却是 2023 年的本期数。整表拒答把它和同表其他字段一起拦下。
    附注三个字段不依赖报表期间列，照常抽到：一张表失败不拖垮整份。
    """
    if not PDF.exists():
        pytest.skip(f"本机语料不在：{PDF}（PDF 永不进版本控制）")
    result = extract_batch("600519", 2024, pdf_path=PDF, plan=DEFAULT_EXTRACTION_PLAN)
    assert not isinstance(result, Refusal), result

    assert [r.field_id for r in result.records if r.kind in ROW_VALUED] == []
    unavailable = {u.field_id: u for u in result.unavailable}
    assert unavailable["is.operating_revenue_prior_as_presented"].scope is rec.UnavailableScope.TABLE
    assert {u.scope for u in result.unavailable} == {rec.UnavailableScope.TABLE}
    assert {u.statement for u in result.unavailable} == {"合并资产负债表", "合并利润表", "合并现金流量表"}
    assert {
        "notes.consolidation_scope_change",
        "notes.business_combination_type",
        "notes.restatement_flag",
    } <= {r.field_id for r in result.records}


def test_真实年报_年度对时一个字段都不缺():
    """已签署数据的回归：放宽之后茅台 2023 照旧整份抽全，没有一条记为抽不到。"""
    if not PDF.exists():
        pytest.skip(f"本机语料不在：{PDF}（PDF 永不进版本控制）")
    result = extract_batch("600519", 2023, pdf_path=PDF, plan=DEFAULT_EXTRACTION_PLAN)
    assert not isinstance(result, Refusal), result
    assert result.unavailable == []
    planned = {
        e.field_id
        for ns, stmt in DEFAULT_EXTRACTION_PLAN
        for e in load_pdf_mapping(ns).for_statement(stmt)
        if e.kind is not RecordKind.REPORT_METADATA
    }
    assert {r.field_id for r in result.records} == planned
