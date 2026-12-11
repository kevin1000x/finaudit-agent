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
