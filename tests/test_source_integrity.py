"""覆盖清单、实际取数和证据页必须使用同一份来源。"""

from pathlib import Path

import pytest
import yaml

from agent.answer import FixtureSource, answer_question
from service import api, coverage as cov


MOUTAI = Path(__file__).resolve().parents[1] / "data/extracted/600519_2023.yaml"
QUESTION = "900888 2024 年毛利率是多少？"
ROW = {
    "stock_code": "900888", "fiscal_year": 2024,
    "is.operating_revenue_current": "2000", "is.operating_cost": "1200",
    "notes.restatement_flag": False,
}


def sample():
    return {
        "meta": {"fixture_id": "sample", "kind": "real", "short_name": "甲公司",
                 "source_pdf_sha256": "a" * 64, "stock_code": "900888", "fiscal_year": 2024},
        "rows": [ROW.copy()],
        "provenance": {field: {"page": 7, "column_header": "2024年度"} for field in ROW if field.startswith("is.")},
    }


@pytest.fixture
def sources(tmp_path, monkeypatch):
    real = tmp_path / "real"
    synthetic = tmp_path / "synthetic"
    real.mkdir()
    synthetic.mkdir()
    monkeypatch.setattr(api, "_provider", lambda: None)
    monkeypatch.setattr(cov, "SOURCE_DIRS", (("real", real), ("synthetic", synthetic)))
    api._source.cache_clear()
    cov.coverage.cache_clear()

    def write(doc, name="one", *, directory=real):
        path = directory / (name + ".yaml")
        path.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding="utf-8")
        return path

    yield write, synthetic
    api._source.cache_clear()
    cov.coverage.cache_clear()


@pytest.mark.parametrize("digest", ["z" * 64, "a" * 63 + " ", 10**63, "太短"])
def test_invalid_sha256_is_not_real_and_quoted_numbers_are_safe(sources, digest):
    write, _ = sources
    doc = sample()
    doc["meta"]["source_pdf_sha256"] = digest
    path = write(doc)
    assert not FixtureSource(path).is_real
    assert cov.summary()["counts"]["real"] == 0
    _, body = api.answer_endpoint({"question": QUESTION})
    assert "annual-report:" not in body["answer"]["evidence"]["data_source"]
    assert not body["answer"]["provenance"]


def test_synthetic_directory_overrides_claimed_real_provenance(sources):
    write, synthetic = sources
    write(sample(), directory=synthetic)
    row, = cov.coverage()
    assert row.nature == "synthetic" and not row.short_name
    source = api._pick_source()
    assert source.entity_natures["甲公司"] == "synthetic"
    selected = source.at("900888", 2024)
    assert not selected.is_real and selected.batch_id.startswith("fixture:")
    _, body = api.answer_endpoint({"question": QUESTION})
    assert body["answer"]["value"] == "0.4"
    assert body["answer"]["provenance"] == {}
    assert "合成" in body["page"]


@pytest.mark.parametrize("key,other", [("stock_code", "900999"), ("fiscal_year", 2022)])
def test_inconsistent_meta_cannot_lend_another_row_a_pdf(sources, key, other):
    write, _ = sources
    doc = sample()
    doc["meta"][key] = other
    path = write(doc)
    assert cov.coverage() == ()
    selected = FixtureSource(path).at("900888", 2024)
    assert not selected.found
    assert "a" * 16 not in selected.batch_id
    _, body = api.answer_endpoint({"question": QUESTION})
    assert body["answer"]["refused"] and body["answer"]["value"] is None
    assert "冲突" in body["answer"]["refusal"]["detail"]
    assert "coverage_note" not in body


@pytest.mark.parametrize("split", [True, False])
@pytest.mark.parametrize("costs", [("1200", "800"), ("800", "1200")])
def test_duplicate_company_year_is_refused_in_either_order(sources, split, costs):
    write, _ = sources
    first, second = sample(), sample()
    first["rows"][0]["is.operating_cost"] = costs[0]
    second["rows"][0]["is.operating_cost"] = costs[1]
    if split:
        write(second, "two")
    else:
        first["rows"].extend(second["rows"])
    path = write(first)
    if not split:
        assert not FixtureSource(path).at("900888", 2024).found
    assert not cov.covered("900888", 2024)
    _, body = api.answer_endpoint({"question": QUESTION})
    answer = body["answer"]
    assert answer["refused"] and answer["value"] is None
    assert answer["refusal"]["code"] == "UNAVAILABLE"
    assert "冲突" in answer["refusal"]["detail"] and "冲突" in answer["evidence"]["data_source"]
    assert answer["evidence"]["execution_hash"] and answer["gate"] == "not_reached"
    assert "coverage_note" not in body
    _, verification = api.verify_endpoint({"text": "900888 2024年毛利率40%"})
    claim, = verification["report"]["claims"]
    assert claim["verdict"] == "NOT_COVERED" and "冲突" in claim["reason"]


@pytest.mark.parametrize("where", [
    {"page": True, "column_header": "2024年度"}, {"page": 0, "column_header": "2024年度"},
    {"page": 1, "column_header": " "}, {"page": -1, "column_header": None}, None,
])
def test_real_figure_without_reproducible_page_and_column_is_refused(sources, where):
    write, _ = sources
    doc = sample()
    doc["provenance"]["is.operating_cost"] = where
    write(doc)
    _, body = api.answer_endpoint({"question": QUESTION})
    assert body["answer"]["refused"] and body["answer"]["value"] is None
    assert "页码" in body["answer"]["refusal"]["detail"]
    assert "coverage_note" not in body


@pytest.mark.parametrize("bad", [
    ["malformed"], {"rows": [None]}, {"rows": "no"}, {"meta": "invalid"},
    {"rows": [{"stock_code": "900888", "fiscal_year": 2024.5}]},
    {"rows": [{"stock_code": "900888", "fiscal_year": True}]},
    {"rows": [{"stock_code": "900888", "fiscal_year": "none"}]},
])
def test_malformed_source_does_not_hide_valid_rows(sources, bad):
    write, _ = sources
    write(bad, "bad")
    write(sample())
    row, = cov.coverage()
    assert row.nature == "real" and row.stock_code == "900888"
    _, body = api.answer_endpoint({"question": QUESTION})
    assert body["answer"]["value"] == "0.4"


@pytest.mark.parametrize("invalid", ["rows: [", "rows: !!bool foo", "rows: !!timestamp foo", 'rows: !!int ""'])
def test_broken_yaml_does_not_hide_valid_sources(sources, invalid):
    write, _ = sources
    write({}, "broken").write_text(invalid, encoding="utf-8")
    write(sample())
    assert cov.covered("900888", 2024)
    assert api.answer_endpoint({"question": QUESTION})[1]["answer"]["value"] == "0.4"


@pytest.mark.parametrize("value", ["NaN", ".inf", "unreadable", float("inf"), True, {"x": 1}])
def test_invalid_numeric_input_causes_refusal(sources, value):
    write, _ = sources
    doc = sample()
    doc["rows"][0]["is.operating_revenue_current"] = value
    write(doc)
    status, body = api.answer_endpoint({"question": QUESTION})
    assert status == 200 and body["answer"]["refused"] and body["answer"]["value"] is None


@pytest.mark.parametrize("question", ["600309 2019 年毛利率是多少", "600519 2022 年毛利率是多少"])
def test_preselected_row_cannot_answer_another_key(question):
    source = FixtureSource(MOUTAI).at("600519", 2023)
    answer = answer_question(question, api._registry(), source=source)
    assert answer.refused and answer.value is None
    assert source.source_pdf_sha256[:16] not in answer.evidence["data_source"]


def test_at_reuses_snapshot_and_never_shares_mutable_rows(sources, monkeypatch):
    write, _ = sources
    doc = sample()
    doc["rows"][0]["notes.business_combination_type"] = ["x"]
    path = write(doc)
    original = FixtureSource(path)
    path.write_text("rows: []", encoding="utf-8")
    monkeypatch.setattr(yaml, "load", lambda *_: pytest.fail("行选择不应重复解析 YAML"))
    one = original.at("900888", 2024)
    one.row["notes.business_combination_type"].clear()
    one.row["is.operating_cost"] = 0
    one.provenance["is.operating_cost"]["page"] = 0
    one.entity_names.clear()
    other = one.at("900888", 2024)
    assert other.found and other.sha256 == original.sha256
    assert other.row["notes.business_combination_type"] == ["x"]
    assert other.row["is.operating_cost"] == 1200
    assert other.provenance["is.operating_cost"]["page"] == 7
    assert other.entity_names["甲公司"] == "900888"


def test_preselected_copy_cannot_change_a_result_under_the_original_hash():
    original = FixtureSource(MOUTAI)
    question = "600519 2023年毛利率是多少？"
    expected = answer_question(question, api._registry(), source=original)
    selected = original.at("600519", 2023)
    selected.row["is.operating_cost"] = 0
    selected.provenance["is.operating_cost"]["page"] = 1
    actual = answer_question(question, api._registry(), source=selected)
    assert not expected.refused and actual.to_dict() == expected.to_dict()


def test_ambiguous_name_inside_one_file_cannot_be_revived_in_another(sources):
    write, _ = sources
    write({"entities": [{"short_name": "甲公司", "stock_code": code}
                        for code in ("900888", "900999")], "rows": []})
    write(sample(), "two")
    source = api._pick_source()
    assert "甲公司" in source.ambiguous_names
    assert "甲公司" not in source.entity_names
    assert api.answer_endpoint({"question": "甲公司 2024年毛利率"})[1]["answer"]["refused"]


def test_warm_service_uses_one_snapshot_for_coverage_and_many_claims(sources, monkeypatch):
    write, _ = sources
    write(sample())
    api._flags()
    api._registry()
    loads = []
    load = yaml.load

    def record(*args, **kwargs):
        loads.append(1)
        return load(*args, **kwargs)

    monkeypatch.setattr(yaml, "load", record)
    assert cov.covered("900888", 2024)
    text = "，".join(["900888 2024年毛利率40%"] * 24)
    report = api.verify_endpoint({"text": text})[1]["report"]
    assert report["counts"]["CONSISTENT"] == 24
    assert len(loads) == 1


@pytest.mark.parametrize("duplicate", [
    "  is.operating_cost: '1200'", "  kind: real", "    page: 7",
])
def test_duplicate_yaml_fields_are_not_silently_overwritten(sources, duplicate):
    write, _ = sources
    path = write(sample())
    raw = path.read_text(encoding="utf-8")
    assert duplicate in raw
    replacement = duplicate.split(":")[0] + ": 0"
    path.write_text(raw.replace(duplicate, duplicate + "\n" + replacement, 1), encoding="utf-8")
    assert not cov.covered("900888", 2024)
    _, body = api.answer_endpoint({"question": QUESTION})
    assert body["answer"]["refused"] and body["answer"]["value"] is None


@pytest.mark.parametrize("question", [
    "乙公司 2024年毛利率是多少", "乙公司（900888）2024年毛利率是多少",
])
def test_name_from_another_file_does_not_authorize_a_real_row(sources, question):
    write, synthetic = sources
    write(sample())
    write({"entities": [{"short_name": "乙公司", "stock_code": "900888"}],
           "rows": []}, "other", directory=synthetic)
    _, body = api.answer_endpoint({"question": question})
    answer = body["answer"]
    assert answer["refused"] and "冲突" in answer["refusal"]["detail"]
    assert "source_pdf_sha256" not in answer["evidence"]
    assert "annual-report:" not in answer["evidence"]["data_source"]
    for good in ("甲公司 2024年毛利率", QUESTION):
        assert api.answer_endpoint({"question": good})[1]["answer"]["value"] == "0.4"


@pytest.mark.parametrize("value", ["1e1000000", "1e-1000009", "1e-999999"])
def test_extreme_decimal_is_rejected_before_overflow(sources, value):
    write, _ = sources
    doc = sample()
    doc["rows"][0]["is.operating_revenue_current"] = value
    write(doc)
    _, body = api.answer_endpoint({"question": QUESTION})
    assert body["answer"]["refused"] and body["answer"]["value"] is None


@pytest.mark.parametrize("prefix", [
    "乙公司2024年", "乙公司（900888）2024年", "乙公司2024年毛利率40%", "乙公司，2024年",
])
def test_cross_source_alias_cannot_be_laundered_by_inheriting_the_code(sources, prefix):
    write, synthetic = sources
    write(sample())
    write({"entities": [{"short_name": "乙公司", "stock_code": "900888"}],
           "rows": []}, "other", directory=synthetic)
    text = prefix + "，毛利率40%，毛利率60%，甲公司2024年毛利率40%，毛利率40%"
    claims = api.verify_endpoint({"text": text})[1]["report"]["claims"]
    for claim in claims[-4:-2]:
        assert claim["verdict"] == "NOT_COVERED"
        assert "冲突" in claim["reason"]
        assert claim["answer"]["value"] is None
        assert "source_pdf_sha256" not in claim["answer"]["evidence"]
    explicit, inherited = claims[-2:]
    assert explicit["verdict"] == inherited["verdict"] == "CONSISTENT"
    assert inherited["asked"] == "900888 2024年 毛利率40%"


def test_recheck_alias_again_when_a_following_year_changes_the_source(sources):
    write, synthetic = sources
    write(sample())
    write({"entities": [{"short_name": "乙公司", "stock_code": "900888"}],
           "rows": [dict(ROW, fiscal_year=2023)]}, "other", directory=synthetic)
    text = "乙公司2023年毛利率40%，2024年毛利率40%，2023年毛利率40%"
    previous, wrong, restored = api.verify_endpoint({"text": text})[1]["report"]["claims"]
    assert previous["verdict"] == restored["verdict"] == "CONSISTENT"
    assert wrong["verdict"] == "NOT_COVERED" and "冲突" in wrong["reason"]
