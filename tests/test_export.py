"""离线抽取导出的回归（`N-61`）。

这份测试守的是**一件事**：产品对外说出口的每一个数，都在人工核对过的清单里。

抽取器本身跑一次要开一份几百页的 PDF，所以过滤逻辑用一个假批次测
（`_fake_batch`），**真实产物则直接对着提交进仓库的那两份文件断言** ——
后者不花时间，却是唯一能守住「实际发货的数据」的那一道。
"""

from __future__ import annotations

import hashlib
import sys
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

from extractor import export as ex  # noqa: E402
from extractor.record import (  # noqa: E402
    BasisConfirmation, CellState, ExtractionStatus, RetrievalOutcome, SourceFreshness, make_batch_id,
)


@dataclass
class _Rec:
    field_id: str
    value: object
    page: int = 7
    column_header: str = "2023年12月31日"
    cell_state = CellState.VALUE_PRESENT
    basis_confirmation = BasisConfirmation.CONFIRMED
    status = ExtractionStatus.SUCCESS
    retrieval = RetrievalOutcome.GOT_VALUE
    source_freshness = SourceFreshness.REUSED_CACHED
    mapping_version: int = 1
    source_url: str = ""  """空串：假批次不联网，`export_one` 会因此把 `source_url` 落成 null。"""


class _Batch:
    def __init__(self, records, pdf, unavailable=()):
        self.entity = "600519"
        self.period = 2023
        self.pdf_sha256 = hashlib.sha256(pdf.read_bytes()).hexdigest()
        self.batch_id = make_batch_id(self.entity, self.period, self.pdf_sha256)
        self.records = records
        self.unavailable = list(unavailable)
        for record in records:
            record.pdf_sha256 = self.pdf_sha256
            record.batch_id = self.batch_id


def _write_verified(tmp_path, fields, pdf, extra_meta=None):
    meta = {
        "stock_code": "600519",
        "fiscal_year": 2023,
        "short_name": "测试公司",
        "source_pdf": str(pdf),
        "source_pdf_sha256": hashlib.sha256(pdf.read_bytes()).hexdigest(),
        "signed_off": "测试",
        "verification_sections": ["D.99"],
    }
    meta.update(extra_meta or {})
    path = tmp_path / "600519_2023.yaml"
    path.write_text(
        yaml.safe_dump({"meta": meta, "fields": fields}, allow_unicode=True), encoding="utf-8"
    )
    return path


@pytest.fixture
def pdf(tmp_path):
    p = tmp_path / "fake.pdf"
    p.write_bytes(b"%PDF-1.4 not really a pdf")
    return p


def _run(monkeypatch, tmp_path, allow, extracted, pdf, extra_meta=None):
    _write_verified(tmp_path, allow, pdf, extra_meta)
    monkeypatch.setattr(
        ex, "extract_batch", lambda *a, **k: _Batch([_Rec(f, v) for f, v in extracted.items()], pdf)
    )
    return ex.export_one("600519", 2023, pdf_path=pdf, verified_dir=tmp_path)


# --------------------------------------------------------------------------
# 准入清单：这四条是这个模块存在的理由
# --------------------------------------------------------------------------


def test_没核对过的字段不进产物(monkeypatch, tmp_path, pdf):
    """**红的时候是什么样**：抽取器新增一个字段，它没经过人工核对却出现在产物里，
    于是产品开始对外输出没人验过的数。这正是万华那 3 个 `notes.*` 曾经的处境。
    """
    payload = _run(
        monkeypatch,
        tmp_path,
        allow={"bs.total_assets": "100.5"},
        extracted={"bs.total_assets": Decimal("100.5"), "bs.没核对过的": Decimal("7")},
        pdf=pdf,
    )
    assert "bs.没核对过的" not in payload["row"]
    # 丢了什么必须留痕 —— 不留痕，「产品答不了这道题」就成了没人知道的事
    assert payload["dropped"] == ["bs.没核对过的"]


def test_取值对不上就整份不导出(monkeypatch, tmp_path, pdf):
    """**红的时候是什么样**：抽取器改了行缝合规则，某个字段悄悄取到了隔壁那一行。
    清单里的值抄自签署过的核对记录，所以这里会当场对不上。
    """
    with pytest.raises(ex.ExportRejected) as e:
        _run(
            monkeypatch,
            tmp_path,
            allow={"bs.total_assets": "100.5"},
            extracted={"bs.total_assets": Decimal("999")},
            pdf=pdf,
        )
    assert "bs.total_assets" in str(e.value)


def test_清单里有却没抽到是回归不是覆盖面变化(monkeypatch, tmp_path, pdf):
    with pytest.raises(ex.ExportRejected) as e:
        _run(
            monkeypatch,
            tmp_path,
            allow={"bs.total_assets": "100.5", "bs.total_liabilities": "40"},
            extracted={"bs.total_assets": Decimal("100.5")},
            pdf=pdf,
        )
    assert "bs.total_liabilities" in str(e.value)


def test_清单里有却没抽到时_拒绝理由带上抽不到的原因(monkeypatch, tmp_path, pdf):
    """`D-049`：抽取器把「为什么没抽到」记在批次里。导出照旧整份拒绝，但要把原因说出来 ——
    只说「没抽到」的话，操作者得自己去翻年报才知道是标签写法变了还是整张表没找到。
    """
    from extractor import record as rec

    _write_verified(tmp_path, {"bs.total_assets": "100.5", "bs.total_liabilities": "40"}, pdf)
    why = rec.UnavailableField(
        field_id="bs.total_liabilities",
        namespace="bs",
        statement="合并资产负债表",
        scope=rec.UnavailableScope.FIELD,
        reason="bs.total_liabilities 的 label 变体在整份 PDF 上一次都没匹配上",
    )
    monkeypatch.setattr(
        ex,
        "extract_batch",
        lambda *a, **k: _Batch([_Rec("bs.total_assets", Decimal("100.5"))], pdf, [why]),
    )
    with pytest.raises(ex.ExportRejected) as e:
        ex.export_one("600519", 2023, pdf_path=pdf, verified_dir=tmp_path)
    assert "bs.total_liabilities" in str(e.value)
    assert "整份 PDF" in str(e.value)


def test_没有核对清单就不给导出(monkeypatch, tmp_path, pdf):
    monkeypatch.setattr(ex, "extract_batch", lambda *a, **k: _Batch([]))
    with pytest.raises(ex.ExportRejected):
        ex.export_one("000001", 2023, pdf_path=pdf, verified_dir=tmp_path)


def test_PDF不是核对时那一份就不给导出(monkeypatch, tmp_path, pdf):
    """核对结论**只对那一份 PDF 成立**。换一份 PDF 就是换了一份证据。"""
    with pytest.raises(ex.ExportRejected) as e:
        _run(
            monkeypatch,
            tmp_path,
            allow={"bs.total_assets": "100.5"},
            extracted={"bs.total_assets": Decimal("100.5")},
            pdf=pdf,
            extra_meta={"source_pdf_sha256": "0" * 64},
        )
    assert "不是核对时的那一份" in str(e.value)


def test_末位零不算不一致(monkeypatch, tmp_path, pdf):
    """`48697611501.20` 与 `48697611501.2` 是同一个数。

    核对记录里两种写法都出现过（`COMPUTED-VALUES.md` §5.1 的 AKShare 列省略末位零），
    按字符串比会把一致判成不一致，然后有人会去「修」清单 —— 那才是危险的。
    """
    payload = _run(
        monkeypatch,
        tmp_path,
        allow={"bs.total_assets": "48697611501.20"},
        extracted={"bs.total_assets": Decimal("48697611501.2")},
        pdf=pdf,
    )
    assert payload["row"]["bs.total_assets"] == Decimal("48697611501.2")


# --------------------------------------------------------------------------
# 渲染：数值必须加引号，否则精度被 YAML 悄悄改掉
# --------------------------------------------------------------------------


def test_数值加引号落盘_不经过float():
    """**红的时候是什么样**：`272699660092.25` 不加引号被读成 float，
    末几位悄悄变了 —— 而证据链上印着的是变过之后的数，没人看得出来。
    """
    payload = {
        "meta": {"stock_code": "600519", "fiscal_year": 2023, "short_name": "x", "full_name": "y"},
        "source_pdf_sha256": "a" * 64,
        "batch_id": "b",
        "source_url": None,
        "dropped": [],
        "row": {
            "stock_code": "600519",
            "fiscal_year": 2023,
            "bs.total_assets": Decimal("272699660092.25"),
            "notes.restatement_flag": True,
            "notes.business_combination_type": (),
        },
        "provenance": {},
    }
    text = ex.render_yaml(payload)
    back = yaml.safe_load(text)["rows"][0]
    assert back["bs.total_assets"] == "272699660092.25"      # 字符串，不是 float
    assert back["notes.restatement_flag"] is True            # 布尔还是布尔
    assert back["notes.business_combination_type"] == []


# --------------------------------------------------------------------------
# 对**真的提交进仓库的那两份产物**断言 —— 这是唯一守得住实际发货数据的一道
# --------------------------------------------------------------------------

EXTRACTED = REPO_ROOT / "data" / "extracted"
VERIFIED = REPO_ROOT / "data" / "verified"


def _pairs():
    return sorted(p.name for p in EXTRACTED.glob("*.yaml")) if EXTRACTED.is_dir() else []


@pytest.mark.parametrize("name", _pairs())
def test_产物里的每个字段都在核对清单里且取值一致(name):
    got = yaml.safe_load((EXTRACTED / name).read_text(encoding="utf-8"))
    verified = ex.load_verified(VERIFIED / name)
    allow = verified["fields"]
    for key in ("stock_code", "fiscal_year", "source_pdf_sha256", "short_name",
                "full_name", "verification_sections", "signed_off"):
        assert got["meta"][key] == verified["meta"][key]
    assert set(got["provenance"]) == set(allow)
    assert len(got["rows"]) == 1
    row = got["rows"][0]
    fields = {k: v for k, v in row.items() if k not in ("stock_code", "fiscal_year")}
    assert set(fields) == set(allow), "产物的字段集必须**等于**核对清单，不多不少"
    for k, v in fields.items():
        assert ex._comparable(v) == ex._comparable(allow[k]), k


@pytest.mark.parametrize("name", _pairs())
def test_产物里不许出现本机绝对路径(name):
    """走本地 PDF 复跑时 `source_url` 是 `file://C:/Users/...`。

    那会把操作者的目录结构写进一个提交进仓库的文件 ——
    而这个仓库按 `D-005` 到 Phase 4 才决定要不要公开。
    """
    text = (EXTRACTED / name).read_text(encoding="utf-8")
    assert "file://" not in text
    assert "C:/Users" not in text and "C:\\Users" not in text


@pytest.mark.parametrize("name", _pairs())
def test_自称真实数据必须给得出PDF指纹(name):
    """`kind: real` 不是一句自我声明就算数。

    没有这条，往 `data/extracted/` 里放一份合成文件、写上 `kind: real`，
    它就会被当成年报原文对外展示 —— 那是这个项目最不能犯的错（`D-010`）。
    """
    meta = yaml.safe_load((EXTRACTED / name).read_text(encoding="utf-8"))["meta"]
    assert meta["kind"] == "real"
    assert len(str(meta["source_pdf_sha256"])) == 64
    assert meta["verification_sections"], "得说得出是哪一节核对的"


@pytest.mark.parametrize(("key", "value"), [
    ("source_pdf_sha256", ""), ("source_pdf_sha256", None), ("source_pdf_sha256", 123),
    ("stock_code", "600309"), ("fiscal_year", 2022), ("fiscal_year", 2023.5),
    ("short_name", ""), ("full_name", False), ("short_name", "  "),
    ("signed_off", ""), ("signed_off", True), ("verification_sections", []),
    ("verification_sections", [""]), ("verification_sections", "D.1"),
])
def test_invalid_verification_is_rejected_before_extraction(tmp_path, pdf, monkeypatch, key, value):
    _write_verified(tmp_path, {"bs.total_assets": "1"}, pdf, {key: value})
    monkeypatch.setattr(ex, "extract_batch", lambda *a, **kw: pytest.fail("清单未通过时不应抽取"))
    with pytest.raises(ex.ExportRejected):
        ex.export_one("600519", 2023, pdf, tmp_path)


@pytest.mark.parametrize("allow", [{}, [], {"stock_code": "1"}, {"a: b": "1"},
                                   {"bs.total_assets": None}, {"bs.total_assets": 1.1}])
def test_invalid_approved_fields_cannot_be_loaded(tmp_path, pdf, allow):
    path = _write_verified(tmp_path, allow, pdf)
    with pytest.raises(ex.ExportRejected):
        ex.load_verified(path)


def test_duplicate_approved_value_is_ambiguous(tmp_path, pdf):
    path = _write_verified(tmp_path, {"bs.total_assets": "1"}, pdf)
    raw = path.read_text(encoding="utf-8").replace("fields:", "fields:\n  bs.total_assets: '2'")
    path.write_text(raw, encoding="utf-8")
    with pytest.raises(ex.ExportRejected):
        ex.verified_pairs(tmp_path)


@pytest.mark.parametrize("mismatch", [
    "entity", "period", "pdf_sha256", "batch_id", "record.pdf_sha256", "record.batch_id", "duplicate",
])
def test_batch_and_record_must_match_the_approved_pdf(monkeypatch, tmp_path, pdf, mismatch):
    key = "bs.total_assets"
    _write_verified(tmp_path, {key: "2"}, pdf)
    record = _Rec(key, Decimal(2))
    batch = _Batch([record], pdf)
    if mismatch == "duplicate":
        batch = _Batch([_Rec(key, Decimal(3)), record], pdf)
    else:
        target = record if mismatch.startswith("record.") else batch
        setattr(target, mismatch.split(".")[-1], "0" * 64)
    monkeypatch.setattr(ex, "extract_batch", lambda *a, **kw: batch)
    with pytest.raises(ex.ExportRejected):
        ex.export_one("600519", 2023, pdf, tmp_path)


def test_approval_comparison_does_not_round_or_collapse_collections():
    left, right = "12345678901234567890123456789.01", "12345678901234567890123456789.02"
    assert ex._comparable(left) != ex._comparable(Decimal(right))
    assert ex._comparable(left) == ex._comparable(Decimal(left + "0"))
    assert ex._comparable(["x,y"]) != ex._comparable(["x", "y"])
    assert ex._comparable(["b", "a"]) == ex._comparable(("a", "b"))


@pytest.mark.parametrize("value", ["NaN", "sNaN", "Infinity", "-Infinity"])
def test_neither_side_can_claim_a_nonfinite_amount(monkeypatch, tmp_path, pdf, value):
    with pytest.raises(ex.ExportRejected):
        _run(monkeypatch, tmp_path, {"bs.total_assets": value},
             {"bs.total_assets": Decimal(value)}, pdf)


@pytest.mark.parametrize("partial", [["--stock", "600519"], ["--year", "2023"]])
def test_incomplete_selector_never_turns_into_an_export_of_every_report(monkeypatch, tmp_path, partial):
    from extractor.__main__ import main

    monkeypatch.setattr(ex, "verified_pairs", lambda: pytest.fail("不能改成导出全部公司"))
    assert main(["export", "--out", str(tmp_path), *partial]) == 2


@pytest.mark.parametrize(("attr", "wrong"), [
    ("basis_confirmation", BasisConfirmation.UNCONFIRMED), ("status", ExtractionStatus.PARTIAL),
    ("source_freshness", SourceFreshness.UNKNOWN), ("retrieval", RetrievalOutcome.ATTEMPTED_UNKNOWN),
    ("cell_state", CellState.ROW_ABSENT), ("cell_state", CellState.EMPTY_CELL),
])
def test_published_amount_needs_a_complete_confirmed_record(monkeypatch, tmp_path, pdf, attr, wrong):
    key = "bs.total_assets"
    _write_verified(tmp_path, {key: "2"}, pdf)
    record = _Rec(key, Decimal(2))
    setattr(record, attr, wrong)
    monkeypatch.setattr(ex, "extract_batch", lambda *a, **kw: _Batch([record], pdf))
    with pytest.raises(ex.ExportRejected):
        ex.export_one("600519", 2023, pdf, tmp_path)


def test_yaml_escapes_line_breaks_and_controls_in_approved_text():
    value = "签署记录\n跨行\t含引号\""
    assert yaml.safe_load(ex._yaml_scalar(value)) == value


@pytest.mark.parametrize("bad", ["2__0", "20_0", "2,000", " 2 ", "NaN", "Infinity"])
def test_ambiguous_numeric_text_in_a_verification_file_is_not_accepted(tmp_path, pdf, bad):
    path = _write_verified(tmp_path, {"bs.inventory": bad}, pdf)
    with pytest.raises(ex.ExportRejected):
        ex.load_verified(path)


@pytest.mark.parametrize("amount", ["2__0", "20_0", "010", "1:02", "12345", "yes", "0x30",
                                     "1.25", "'2e9999999'", "'2e9999999999999999999999'"])
def test_approval_reads_amounts_from_exact_decimal_text_only(tmp_path, pdf, amount):
    path = _write_verified(tmp_path, {}, pdf)
    raw = path.read_text(encoding="utf-8").replace("fields: {}", f"fields:\n  bs.inventory: {amount}")
    path.write_text(raw, encoding="utf-8")
    with pytest.raises(ex.ExportRejected):
        ex.load_verified(path)


@pytest.mark.parametrize(("key", "value"), [
    ("notes.restatement_flag", "1"), ("notes.consolidation_scope_change", "false"),
    ("notes.business_combination_type", True), ("notes.business_combination_type", ["OTHER"]),
    ("notes.business_combination_type", ["REVERSE_ACQUISITION", "REVERSE_ACQUISITION"]),
    ("bs.total_assets", []), ("is.operating_cost", False),
])
def test_approval_type_matches_the_field(tmp_path, pdf, key, value):
    with pytest.raises(ex.ExportRejected):
        ex.load_verified(_write_verified(tmp_path, {key: value}, pdf))


def test_rendered_text_preserves_yaml_line_separators():
    value = "a\x85b\x80\u2028内容\u2029c"
    assert yaml.safe_load(ex._yaml_scalar(value)) == value


def test_group_verification_finishes_before_writing_any_report(monkeypatch, tmp_path):
    from extractor.__main__ import main

    monkeypatch.setattr(ex, "verified_pairs", lambda: [("600519", 2023), ("600309", 2019)])

    def export(code, *_args, **_kwargs):
        if code == "600309":
            raise ex.ExportRejected("模拟第二家公司不匹配")
        return {}

    monkeypatch.setattr(ex, "export_one", export)
    monkeypatch.setattr(ex, "write_export", lambda *a, **kw: pytest.fail("尚有未核对的清单"))
    assert main(["export", "--out", str(tmp_path)]) == 2


def test_render_failure_does_not_truncate_the_last_good_export(tmp_path, monkeypatch):
    path = tmp_path / "600519_2023.yaml"
    path.write_bytes(b"previous\n")
    data = {"meta": {"stock_code": "600519", "fiscal_year": 2023}}

    def fail(_payload):
        raise ex.ExportRejected("渲染失败")

    monkeypatch.setattr(ex, "render_yaml", fail)
    with pytest.raises(ex.ExportRejected):
        ex.write_export(data, tmp_path)
    assert path.read_bytes() == b"previous\n"
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("url, keep", [
    ("https://static.cninfo.com.cn/finalpage/2024-04-03/1212345678.PDF", True),
    ("https://static.cninfo.com.cn/finalpage/2024-04-03/1212345678.pdf", True),
    ("https://static.cninfo.com.cn/finalpage/2024-04-03/123.PDF?token=private", False),
    ("https://static.cninfo.com.cn/finalpage/2024-04-03/１２３.PDF", False),
    ("file:///home/user/original.pdf", False),
    ("https://other.example/123.pdf", False),
])
def test_only_a_public_report_link_can_enter_the_export(monkeypatch, tmp_path, pdf, url, keep):
    key = "bs.total_assets"
    _write_verified(tmp_path, {key: "2"}, pdf)
    batch = _Batch([_Rec(key, Decimal(2), source_url=url)], pdf)
    monkeypatch.setattr(ex, "extract_batch", lambda *a, **kw: batch)
    result = ex.export_one("600519", 2023, pdf, tmp_path)
    assert result["source_url"] == (url if keep else None)


def test_cli_reports_failed_publication_and_preserves_previous_file(monkeypatch, tmp_path, capsys):
    from extractor.__main__ import main

    path = tmp_path / "600519_2023.yaml"
    path.write_bytes(b"previous\n")
    data = {"meta": {"stock_code": "600519", "fiscal_year": 2023}}
    monkeypatch.setattr(ex, "export_one", lambda *a, **kw: data)
    monkeypatch.setattr(ex, "render_yaml", lambda payload: "new\n")

    def fail(tmp, target):
        assert tmp.read_bytes() == b"new\n" and target == path
        raise OSError("模拟写入错误")

    monkeypatch.setattr(Path, "replace", fail)
    assert main(["export", "--stock", "600519", "--year", "2023", "--out", str(tmp_path), "--json"]) == 2
    captured = capsys.readouterr()
    assert "模拟写入错误" in captured.err and "600519/2023" in captured.err and not captured.out
    assert path.read_bytes() == b"previous\n"
    assert list(tmp_path.iterdir()) == [path]


def test_cli_cannot_use_one_pdf_for_several_companies(monkeypatch, tmp_path, pdf):
    from extractor.__main__ import main

    monkeypatch.setattr(ex, "verified_pairs", lambda: [("600519", 2023), ("600309", 2019)])
    monkeypatch.setattr(ex, "export_one", lambda *a, **kw: pytest.fail("尚未指定公司"))
    assert main(["export", "--pdf", str(pdf), "--out", str(tmp_path)]) == 2


@pytest.mark.parametrize("missing", ["signature", "section", "both", "blank", "primary"])
def test_wanhua_notes_have_a_separate_approval(tmp_path, missing):
    path = tmp_path / "600309_2019.yaml"
    doc = ex.load_verified(VERIFIED / path.name)
    meta = doc["meta"]
    if missing in ("signature", "both"):
        del meta["signed_off_d19"]
    if missing in ("section", "both"):
        meta["verification_sections"].remove("D.19")
    if missing == "blank":
        meta["signed_off_d19"] = "  "
    if missing == "primary":
        meta["verification_sections"].remove("D.18")
    path.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding="utf-8")
    with pytest.raises(ex.ExportRejected):
        ex.load_verified(path)


@pytest.mark.parametrize("alias", [False, True])
def test_output_directory_cannot_replace_the_admission_manifests(tmp_path, monkeypatch, alias):
    from extractor.__main__ import main

    directory = tmp_path / "verified"
    directory.mkdir()
    path = directory / "600519_2023.yaml"
    path.write_bytes(b"signed record\n")
    monkeypatch.setattr(ex, "VERIFIED_DIR", directory)
    target = directory
    if alias:
        target = tmp_path / "alias"
        try:
            target.symlink_to(directory, target_is_directory=True)
        except (NotImplementedError, OSError):  # Windows 未开开发者模式时没有建链接的权限
            pytest.skip("当前系统不支持创建符号链接")
    data = {"meta": {"stock_code": "600519", "fiscal_year": 2023}}
    monkeypatch.setattr(ex, "render_yaml", lambda payload: "replacement\n")
    with pytest.raises(ex.ExportRejected):
        ex.write_export(data, target)
    monkeypatch.setattr(ex, "export_one", lambda *a, **kw: pytest.fail("不能向核对清单目录导出"))
    assert main(["export", "--stock", "600519", "--year", "2023", "--out", str(target)]) == 2
    assert path.read_bytes() == b"signed record\n"


def test_cli_reports_mapping_failure_without_publishing(tmp_path, monkeypatch, pdf, capsys):
    from extractor.__main__ import main
    from extractor.pipeline import MappingZeroHit

    def fail(*_args, **_kwargs):
        raise MappingZeroHit("模拟列映射失效")

    _write_verified(tmp_path, {"bs.total_assets": "2"}, pdf)
    monkeypatch.setattr(ex, "VERIFIED_DIR", tmp_path)
    monkeypatch.setattr(ex, "extract_batch", fail)
    target = tmp_path / "out"
    assert main(["export", "--out", str(target), "--json"]) == 2
    captured = capsys.readouterr()
    assert "模拟列映射失效" in captured.err and not captured.out
    assert not target.exists()


@pytest.mark.parametrize("value", ["\ufffe", "\uffff", "\udfff"])
def test_nonportable_yaml_characters_cannot_enter_approved_text(tmp_path, pdf, value):
    path = _write_verified(tmp_path, {"bs.total_assets": "1"}, pdf)
    raw = path.read_text(encoding="utf-8").replace("short_name: 测试公司", f'short_name: "\\u{ord(value):04x}"')
    path.write_text(raw, encoding="utf-8")
    with pytest.raises(ex.ExportRejected):
        ex.load_verified(path)
