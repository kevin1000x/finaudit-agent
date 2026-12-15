"""本地年报 MD&A 段落检索。只认已登记的巨潮 PDF，不走 Web 问答路径。"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import hashlib
import io
import json
from pathlib import Path
import re
import sys
from typing import Iterable

import pdfplumber
import yaml

from extractor.download import MAX_DOWNLOAD_BYTES


_EXTRACTED = Path(__file__).resolve().parents[2] / "data" / "extracted"
# 两个已核对过标题和版面的沪市模板。缺失下一节时不能把后面几百页当成 MD&A。
_BOUNDARIES = {
    "第三节管理层讨论与分析": "第四节公司治理",
    "第四节经营情况讨论与分析": "第五节重要事项",
}


@dataclass(frozen=True)
class Paragraph:
    stock_code: str
    company: str
    year: int
    pdf_sha256: str
    section: str
    number: int
    page: int
    end_page: int
    text: str

    @property
    def citation(self) -> str:
        pages = str(self.page) if self.page == self.end_page else f"{self.page}–{self.end_page}"
        return (f"{self.company}（{self.stock_code}）{self.year} 年报，{self.section}，"
                f"MD&A 第 {self.number} 段，PDF 第 {pages} 页")


def _source(digest: str) -> dict:
    matches = []
    for file in _EXTRACTED.glob("*.yaml"):
        meta = yaml.safe_load(file.read_text(encoding="utf-8"))["meta"]
        if meta.get("kind") == "real" and meta.get("source_pdf_sha256") == digest:
            matches.append(meta)
    if len(matches) != 1:
        raise ValueError(f"SHA-256 未唯一匹配已登记年报：{digest}")
    return matches[0]


def _paragraphs(pdf, meta: dict) -> tuple[Paragraph, ...]:
    section = None
    result = []
    parts = []
    start = end = 0

    def flush():
        text = "".join(parts)
        parts.clear()
        # 排除小标题、勾选项、单位和仅有数字的表格残行。
        if text.endswith(("。", "！", "？", "。”", "；")) or ("。" in text and text.endswith("：")):
            result.append(Paragraph(
                meta["stock_code"], meta["short_name"], meta["fiscal_year"],
                meta["source_pdf_sha256"], section, len(result) + 1, start, end, text,
            ))

    for page, sheet in enumerate(pdf.pages, 1):
        lines = sheet.extract_text_lines(return_chars=False)
        previous_bottom = 0.0
        tables = [table.bbox for table in sheet.find_tables()]
        for line in lines:
            text = line["text"].strip()
            key = "".join(text.split())
            # 目录有页码与点线，正文交叉引用沿用正文字号。只取独立的大标题。
            if (line["bottom"] - line["top"] >= 13 and line["x0"] > 150
                    and re.fullmatch(r"第[一二三四五六七八九十]+节.+", key)):
                if not section:
                    if key in _BOUNDARIES:
                        section = key
                    continue
                flush()
                if key != _BOUNDARIES[section] or not result:
                    raise ValueError("MD&A 章节不连续或无可定位的段落")
                return tuple(result)
            if not section or re.fullmatch(r"\d{4}年年度报告|\d+/\d+", key):
                continue

            y = (line["top"] + line["bottom"]) / 2
            if any(top <= y <= bottom for _, top, _, bottom in tables):
                flush()
                continue

            # 两份年报的左边界约 90pt，首行缩进至 111/114pt，右边界约 532pt。
            # 在整行处换页时保留未完的段落，并记录末页。
            # 108pt 是列表的悬挂缩进，仍属于上一行。大段间距标志另起小节。
            if line["x0"] >= 110 or (previous_bottom and line["top"] - previous_bottom > 12):
                flush()
            previous_bottom = line["bottom"]
            if not parts:
                start = page
            end = page
            parts.append(text)
            if line["x1"] < 515 or key.startswith(("□", "√")):
                flush()
    raise ValueError("无法定位完整的 MD&A 章节")


def extract_mda(path: Path) -> tuple[Paragraph, ...]:
    """从同一份字节串识别报告和抽取段落，避免文件名或外部元数据冒充来源。"""
    with path.open("rb") as f:
        content = f.read(MAX_DOWNLOAD_BYTES + 1)
    if len(content) > MAX_DOWNLOAD_BYTES:
        raise ValueError("PDF 超过下载器的大小上限")
    meta = _source(hashlib.sha256(content).hexdigest())
    with pdfplumber.open(io.BytesIO(content)) as pdf:
        return _paragraphs(pdf, meta)


def search_mda(paragraphs: Iterable[Paragraph], query: str) -> tuple[Paragraph, ...]:
    """连续子串检索，忽略空白和大小写，保留章内原序及原编号。"""
    key = "".join(query.split()).casefold()
    if not key:
        raise ValueError("关键词不能为空")
    return tuple(p for p in paragraphs if key in "".join(p.text.split()).casefold())


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path, help="已登记的巨潮年报 PDF 路径")
    parser.add_argument("--query", help="可选，筛选含关键词的段落")
    args = parser.parse_args(argv)
    try:
        hits = extract_mda(args.pdf)
        if args.query is not None:
            hits = search_mda(hits, args.query)
            if not hits:
                raise LookupError("此年报的 MD&A 段落中未找到该关键词")
    except (LookupError, ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps([dict(asdict(p), citation=p.citation) for p in hits], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
