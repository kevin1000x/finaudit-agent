"""真实年报与抽取文件要能用完整指纹复核，且须对应实际选中的行。"""

import hashlib
from pathlib import Path

import pytest
import yaml

from service import api


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(api, "_provider", lambda: None)


@pytest.mark.parametrize(("code", "year"), [("600309", 2019), ("600519", 2023)])
def test_digest_matches_the_extracted_file_and_the_original_report(code, year):
    name = f"{code}_{year}"
    raw = (ROOT / "data" / "extracted" / f"{name}.yaml").read_bytes()
    expected = yaml.safe_load(raw)["meta"]["source_pdf_sha256"]
    pdf = ROOT / "data" / "raw" / f"{name}.pdf"
    if pdf.is_file():
        with pdf.open("rb") as source:
            assert hashlib.file_digest(source, "sha256").hexdigest() == expected

    question = f"{code} {year}年毛利率是多少？"
    result = api.answer_endpoint({"question": question})[1]
    assert result["answer"]["refused"] is False
    ev = result["answer"]["evidence"]
    assert ev["source_pdf_sha256"] == expected
    assert ev["extraction_sha256"] == hashlib.sha256(raw).hexdigest()
    for digest in (expected, ev["extraction_sha256"]):
        assert digest in result["page"]


@pytest.mark.parametrize("text", [
    "900001 2023年毛利率", "000651 2023年毛利率", "600519 2023年母公司毛利率",
])
def test_a_synthetic_missing_or_unselected_row_has_no_original_digest(text):
    result = api.answer_endpoint({"question": text})[1]
    for key in ("source_pdf_sha256", "extraction_sha256"):
        assert key not in result["answer"]["evidence"]
    assert "年报 PDF 完整指纹" not in result["page"]
    if result["answer"]["refused"]:
        assert "取的是 " not in result["page"]


def test_two_claims_do_not_share_a_document_digest():
    _, body = api.verify_endpoint({"text": "600519 2023年毛利率91.96%，600309 2019年毛利率30%"})
    one, two = [c["answer"]["evidence"] for c in body["report"]["claims"]]
    for key in ("source_pdf_sha256", "extraction_sha256"):
        assert one[key] in body["evidence"][0] and one[key] not in body["evidence"][1]
        assert two[key] in body["evidence"][1] and two[key] not in body["evidence"][0]


@pytest.fixture
def check_export(tmp_path):
    from agent.answer import FixtureSource, answer_question

    doc = yaml.safe_load((ROOT / "data/extracted/600519_2023.yaml").read_bytes())

    def run(metric):
        path = tmp_path / "test-export.yaml"
        path.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding="utf-8")
        return answer_question(f"600519 2023年{metric}", api._registry(), source=FixtureSource(path))

    return doc, run


@pytest.mark.parametrize(("field", "column", "metric"), [
    ("is.operating_cost", "2022年度", "毛利率"),
    ("is.operating_revenue_current", "2023年及2022年", "毛利率"),
    ("is.operating_revenue_current", "上期金额", "毛利率"),
    ("is.operating_revenue_prior_as_presented", "2023年度", "营业收入同比增长率"),
    ("is.operating_revenue_prior_as_presented", "本期金额", "营业收入同比增长率"),
    ("bs.total_assets", "2022年12月31日", "资产负债率"),
    ("bs.total_assets", "2023年1月1日", "资产负债率"),
    ("bs.total_assets", "2023年09/30", "资产负债率"),
    ("bs.total_assets", "2023年09.30", "资产负债率"),
    ("bs.total_assets", "2023年09-30", "资产负债率"),
    ("bs.total_assets", "期初余额", "资产负债率"),
])
def test_wrong_column_cannot_authorize_a_calculation(check_export, field, column, metric):
    doc, run = check_export
    doc["provenance"][field]["column_header"] = column
    answer = run(metric)
    assert answer.refused and answer.value is None
    assert answer.refusal["source"] == "answer:取数出处"


@pytest.mark.parametrize("state", ["EMPTY_CELL", "ROW_ABSENT", "unknown", True, None])
def test_cannot_assign_a_nonzero_amount_to_an_empty_or_missing_cell(check_export, state):
    doc, run = check_export
    doc["provenance"]["is.operating_cost"]["cell_state"] = state
    answer = run("毛利率")
    assert answer.refused and answer.refusal["source"] == "answer:取数出处"


@pytest.mark.parametrize("bad", [1, "true", "false", 0, "是", []])
def test_malformed_boolean_flag_does_not_silently_remove_a_warning(check_export, bad):
    doc, run = check_export
    doc["rows"][0]["notes.restatement_flag"] = bad
    answer = run("营业收入同比增长率")
    assert answer.refused and answer.value is None
    assert "notes.restatement_flag" in answer.refusal["detail"]


def test_legal_prior_column_flag_and_empty_zero_still_work(check_export):
    doc, run = check_export
    growth = run("营业收入同比增长率")
    assert not growth.refused and "restated" in growth.flags
    assert growth.provenance["is.operating_revenue_prior_as_presented"]["column_header"] == "2022年度"
    assert not run("有息负债率").refused
    doc["provenance"]["is.operating_revenue_prior_as_presented"]["column_header"] = "上期金额"
    assert not run("营业收入同比增长率").refused


def test_coverage_and_lookup_see_the_same_set_of_files(tmp_path, monkeypatch):
    from service import coverage

    monkeypatch.setattr(coverage, "SOURCE_DIRS", (("real", tmp_path),))
    raw = (ROOT / "data/extracted/600519_2023.yaml").read_bytes()
    (tmp_path / "one.yaml").write_bytes(raw)
    coverage.coverage.cache_clear()
    try:
        assert coverage.covered("600519", 2023)
        (tmp_path / "two.yaml").write_bytes(raw)
        assert api._pick_source().at("600519", 2023).conflict
        assert not coverage.covered("600519", 2023)
    finally:
        coverage.coverage.cache_clear()


@pytest.mark.parametrize("field", ["notes.consolidation_scope_change", "notes.restatement_flag"])
@pytest.mark.parametrize("value", ["true", 1])
def test_boolean_trigger_operands_must_be_boolean_even_without_enum(check_export, field, value):
    doc, run = check_export
    doc["rows"][0][field] = value
    metric = "少数股东权益占比" if field.endswith("scope_change") else "毛利率"
    result = run(metric)
    assert result.refused and field in result.refusal["detail"]


@pytest.mark.parametrize("header", [
    "2023年上半年", "2023年第一季度", "2023年1-6月", "2023年1月1日-2023年6月30日",
    "2023/01/01—2023/09/30", "2023年Q1", "2023年下半年", "本年1至3月",
    "2 0 2 2年度", "20 22年度", "２０ ２２年度", "2023 3Q", "2023 1H", "2022 3Q", "2023 ３Ｑ", "2023 3QFY23", "截至20230930",
    "2023年07/01-12/31", "2023年7/1至12/31", "2023年10.01-12.31", "2023年4/01-2023/12/31", "2023年10.31-2023.12.31",
    "2023年1H", "2023年01/01-06/30", "2023年１Ｑ", "2023年01.01至06.30",
])
def test_partial_period_column_is_not_a_full_year(check_export, header):
    doc, run = check_export
    doc["provenance"]["is.operating_cost"]["column_header"] = header
    result = run("毛利率")
    assert result.refused and result.refusal["source"] == "answer:取数出处"


@pytest.mark.parametrize("header", [
    "2023年度", "本期金额", "2023年1-12月", "2023年01/01-12/31", "2023年1月1日至2023年12月31日", "2023/01/01—2023/12/31",
])
def test_matching_annual_column_is_still_accepted(check_export, header):
    doc, run = check_export
    doc["provenance"]["is.operating_cost"]["column_header"] = header
    assert not run("毛利率").refused


@pytest.mark.parametrize(("code", "year", "count"), [("600519", 2023, 4), ("600309", 2019, 3)])
def test_empty_cells_are_identifiable_in_each_evidence_page(code, year, count):
    raw = (ROOT / "data" / "extracted" / f"{code}_{year}.yaml").read_bytes()
    locations = yaml.safe_load(raw)["provenance"]
    question = f"{code} {year}年有息负债率"
    _, body = api.answer_endpoint({"question": question})
    answer = body["answer"]
    assert not answer["refused"]
    for key, where in answer["provenance"].items():
        assert where["cell_state"] == locations[key]["cell_state"]
    assert body["page"].count("金额栏为空") == count

    _, result = api.verify_endpoint({"text": f"{question}1%，毛利率91.96%"})
    debt, margin = result["evidence"]
    assert debt.count("金额栏为空") == count and "金额栏为空" not in margin
    assert result["report"]["claims"][0]["answer"]["provenance"] == answer["provenance"]


@pytest.mark.parametrize("state", ["VALUE_PRESENT", None])
def test_do_not_infer_an_empty_cell_from_zero_alone(check_export, state):
    from agent.answer import render_answer

    doc, run = check_export
    key = "bs.bonds_payable"
    location = doc["provenance"][key]
    if state:
        location["cell_state"] = state
    else:
        del location["cell_state"]
    answer = run("有息负债率")
    assert not answer.refused
    assert answer.provenance[key].get("cell_state") == state
    definition = api._registry().definitions[answer.metric_id]
    assert render_answer(answer, definition).count("金额栏为空") == 3


@pytest.mark.parametrize(("code", "year", "restated", "scope"), [
    ("600519", 2023, 5, 120), ("600309", 2019, 6, 169),
])
def test_active_flags_reference_their_own_annual_report_pages(code, year, restated, scope):
    _, body = api.verify_endpoint({"text": f"{code} {year}年毛利率91.96%，少数股东权益占比1%"})
    expected = [
        ("restated", "notes.restatement_flag", restated, "调整后"),
        ("scope_change", "notes.consolidation_scope_change", scope, None),
    ]
    for idx, (flag, key, page, column) in enumerate(expected):
        answer = body["report"]["claims"][idx]["answer"]
        assert not answer["refused"] and answer["flags"] == [flag]
        assert key not in answer["inputs"] and key not in answer["provenance"]
        assert answer["flag_inputs"] == {
            flag: {key: {"value": "是", "page": page, "column_header": column, "cell_state": "VALUE_PRESENT"}},
        }
        snippet = body["evidence"][idx]
        section = snippet.split("可比性标记（", 1)[1].split("\n\n", 1)[0]
        assert f"年报第 {page} 页" in section
        if column:
            assert f"「{column}」列" in section
        else:
            assert "None" not in section and "合并范围" in section
        assert snippet in body["page"]


@pytest.mark.parametrize("broken", [None, {"page": True}, {"page": 0}, {"page": 5, "cell_state": "EMPTY_CELL"}])
def test_active_warning_without_an_auditable_location_cannot_be_published(check_export, broken):
    doc, run = check_export
    field = "notes.restatement_flag"
    if broken is None:
        del doc["provenance"][field]
    else:
        doc["provenance"][field].update(broken)
    result = run("毛利率")
    assert result.refused and result.refusal["source"] == "answer:标记出处"
    assert field in result.refusal["detail"] and result.value is None


def test_flag_evidence_is_scoped_to_the_evaluated_triggers(check_export):
    doc, run = check_export
    doc["rows"][0]["notes.restatement_flag"] = False
    answer = run("毛利率")
    assert not answer.refused and answer.flags == [] and answer.to_dict()["flag_inputs"] == {}
    doc["rows"][0]["notes.restatement_flag"] = True
    answer = run("毛利率")
    serialized = answer.to_dict()
    serialized["flag_inputs"]["restated"]["notes.restatement_flag"]["page"] = 99
    assert answer.flag_inputs["restated"]["notes.restatement_flag"]["page"] == 5


@pytest.mark.parametrize("column", [None, "", "营业收入", "2023年度"])
def test_restatement_needs_the_header_it_was_meant_to_find(check_export, column):
    doc, run = check_export
    doc["provenance"]["notes.restatement_flag"]["column_header"] = column
    answer = run("毛利率")
    assert answer.refused and answer.refusal["source"] == "answer:标记出处"


def test_a_financial_amount_in_the_notes_still_requires_a_column(check_export):
    doc, run = check_export
    key = "notes.nonrecurring_pl_net_attributable_to_parent"
    doc["rows"][0][key] = "1.00"
    doc["provenance"][key] = {"page": 5, "column_header": None, "cell_state": "VALUE_PRESENT"}
    result = run("扣非归母净利润")
    assert result.refused and result.refusal["source"] == "answer:取数出处"


@pytest.mark.parametrize(("code", "year"), [("600519", 2023), ("600309", 2019)])
def test_unavailable_flag_explains_which_report_field_could_not_be_verified(code, year):
    query = f"{code} {year}年经营现金流量比率"
    _, body = api.answer_endpoint({"question": query})
    answer = body["answer"]
    assert answer["refused"] and answer["value"] is None and not answer["flags"]
    reason = answer["refusal"]
    assert reason["code"] == "UNEVALUABLE_CONDITION"
    assert reason["source"] == "flags.period_length_mismatch"
    assert "本报告期涵盖的月份数" in reason["detail"] and "未核验" in reason["detail"]
    assert "is_missing()" not in body["page"] and "undefined_conditions" not in body["page"]
    _, report = api.verify_endpoint({"text": query + "1.2"})
    claim, = report["report"]["claims"]
    assert claim["verdict"] == "NOT_COVERED"
    assert reason["detail"] in claim["reason"]
    assert reason["detail"] in "".join(report["evidence"][0].split())


def test_missing_trigger_field_does_not_blame_the_company(check_export):
    doc, run = check_export
    del doc["rows"][0]["notes.restatement_flag"]
    answer = run("毛利率")
    assert answer.refused
    refusal = answer.to_dict()["refusal"]
    assert refusal["source"] == "flags.restated"
    assert "本期是否经追溯重述或会计政策变更调整" in refusal["detail"]
    assert "未披露" not in refusal["detail"] and "未核验" in refusal["detail"]
