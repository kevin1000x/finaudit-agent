"""MD&A 只读检索。用合成版面检验分段与定位，真实年报另见 MDA.md。"""

import hashlib
import json
import os
from pathlib import Path
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
import yaml


def _line(text, *, left=90, right=300, top=100, height=11):
    return dict(text=text, x0=left, x1=right, top=top, bottom=top + height)


def _title(text):
    return _line(text, left=220, right=400, height=14)


def _page(*lines, tables=()):
    return SimpleNamespace(
        extract_text_lines=lambda **kwargs: list(lines),
        find_tables=lambda: [SimpleNamespace(bbox=t) for t in tables],
    )


@pytest.fixture()
def report(tmp_path, monkeypatch):
    from knowledge import mda

    path = tmp_path / "600519_2023.pdf"  # 文件名故意指向另一份年报
    path.write_bytes(b"synthetic source")
    meta = {
        "kind": "real", "stock_code": "123456", "short_name": "合成公司",
        "fiscal_year": 2019, "source_pdf_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }
    (tmp_path / "sample.yaml").write_text(yaml.safe_dump({"meta": meta}), encoding="utf-8")
    monkeypatch.setattr(mda, "_EXTRACTED", tmp_path)
    pages = []
    monkeypatch.setattr(mda.pdfplumber, "open", lambda stream: nullcontext(SimpleNamespace(pages=pages)))
    return path, pages


START = _title("第三节 管理层讨论与分析")
END = _title("第四节 公司治理")


def test_only_prose_within_heading_pair_keeps_cross_page_citation(report):
    from knowledge.mda import extract_mda, search_mda

    path, pages = report
    pages.extend([
        _page(_line("目录"), _line("第三节 管理层讨论与分析…… 2"), _line("第四节 公司治理…… 3")),
        _page(_line("详见第三节 管理层讨论与分析。"), START, _line("一、经营情况"),
              _line("第一段说明 MDI 的产", left=114, right=532), _line("2 / 5")),
        _page(_line("2019 年年度报告"), _line("能变化。"),
              _line("新增客户。", left=114), _line("第一段不应重复。", top=310),
              _line("最后一段。"), END, _line("董事会。"), tables=((90, 300, 532, 360),)),
    ])
    chunks = extract_mda(path)
    assert [p.text for p in chunks] == ["第一段说明 MDI 的产能变化。", "新增客户。", "最后一段。"]
    assert [p.number for p in chunks] == [1, 2, 3]
    first = chunks[0]
    assert (first.page, first.end_page, first.company, first.year) == (2, 3, "合成公司", 2019)
    assert first.stock_code == "123456"
    assert first.pdf_sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
    assert first.section == "第三节管理层讨论与分析"
    assert "MD&A 第 1 段" in first.citation
    assert "2–3" in first.citation
    assert search_mda(chunks, "mdi 的产能") == (first,)
    assert not search_mda(chunks, "董事会")
    with pytest.raises(ValueError):
        search_mda(chunks, " ")


def test_old_headings_and_cli(report, capsys):
    from knowledge.mda import main

    path, pages = report
    pages.append(_page(
        _title("第四节 经营情况讨论与分析"),
        _line("第一段。"), _line("第二段。"), _title("第五节 重要事项"),
    ))
    main([str(path), "--query", "第二"])
    hit, = json.loads(capsys.readouterr().out)
    assert hit["text"] == "第二段。"
    assert hit["number"] == 2
    assert "2019" in hit["citation"]
    assert hit["pdf_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("lines", [
    [_line("第三节 管理层讨论与分析"), _line("不是大标题。"), END],
    [_title("第三节 管理层讨论与分析……7"), _line("目录。"), END],
    [START, _line("有开头，没有结尾。")],
    [START, _line("不连续。"), _title("第五节 重要事项")],
    [START, START, _line("重复的开始。"), END],
    [START, _line("一、标题"), END],
])
def test_no_guess_when_boundaries_or_body_missing(report, lines):
    from knowledge.mda import extract_mda

    path, pages = report
    pages.append(_page(*lines))
    with pytest.raises(ValueError):
        extract_mda(path)


def test_reject_modified_or_unknown_file_before_pdf_parser(report, monkeypatch):
    from knowledge import mda

    path, _ = report
    path.write_bytes(path.read_bytes() + b"x")
    monkeypatch.setattr(mda.pdfplumber, "open", lambda *_: pytest.fail("不应解析未识别的 PDF"))
    with pytest.raises(ValueError, match="SHA-256"):
        mda.extract_mda(path)


def test_keep_hanging_continuation_and_do_not_merge_next_heading(report):
    # 茅台 PDF 第 18 页是悬挂缩进，第 21 页最后一行写满后紧跟下一小节。
    from knowledge.mda import extract_mda

    path, pages = report
    pages.append(_page(
        START,
        _line("1. 详见公司公告第 2023-", right=532),
        _line("014 号。", left=108),
        _line("预计增长。", left=111, right=532),
        _line("（四）风险", top=140),
        END,
    ))
    assert [p.text for p in extract_mda(path)] == ["1. 详见公司公告第 2023-014 号。", "预计增长。"]


def test_pdf_digest_must_be_unique(report, tmp_path):
    from knowledge.mda import extract_mda

    path, pages = report
    pages.append(_page(START, _line("第一段。"), END))
    (tmp_path / "duplicate.yaml").write_bytes((tmp_path / "sample.yaml").read_bytes())
    with pytest.raises(ValueError, match="SHA-256"):
        extract_mda(path)


def test_cli_no_results(report, capsys):
    from knowledge.mda import main

    path, pages = report
    pages.append(_page(START, _line("唯一段落。"), END))
    assert main([str(path), "--query", "未披露的信息"]) == 1
    output = capsys.readouterr()
    assert not output.out
    assert "未找到" in output.err


@pytest.mark.parametrize(("code", "year", "phrase", "start", "end"), [
    ("600519", 2023, "一是宏观经济风险", 21, 21),
    ("600309", 2019, "推进万华福建产业园的建设", 10, 11),
])
def test_live_paragraphs_relocate_on_reported_pages(code, year, phrase, start, end):
    """有本地年报时，将每段按页序回查 PDF 的纯文本。无网络访问。"""
    import pdfplumber

    from knowledge.mda import extract_mda, search_mda

    raw = Path(__file__).resolve().parents[1] / "data" / "raw"
    path = Path(os.environ.get("FINAUDIT_MDA_DIR", raw)) / f"{code}_{year}.pdf"
    if not path.exists() and "FINAUDIT_MDA_DIR" not in os.environ:
        pytest.skip(f"未提供本地年报：{path}")

    chunks = extract_mda(path)
    hit, = search_mda(chunks, phrase)
    assert (hit.stock_code, hit.year, hit.page, hit.end_page) == (code, year, start, end)
    with pdfplumber.open(path) as pdf:
        pages = {}
        for n in range(chunks[0].page, chunks[-1].end_page + 1):
            text = "".join(pdf.pages[n - 1].extract_text().split())
            pages[n] = text.removeprefix(f"{year}年年度报告").removesuffix(f"{n}/{len(pdf.pages)}")
    for p in chunks:
        source = "".join(pages[n] for n in range(p.page, p.end_page + 1))
        assert "".join(p.text.split()) in source, p.citation
