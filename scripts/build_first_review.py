"""用两份已签署的公开年报和离线核查结果生成一张可转发的单文件复核页。

从仓库根目录运行 python scripts/build_first_review.py。只在生成时需要原件；
重放的是两段固定输入，页面不接收新声明，不是 H2 评测器。改版式请改同目录模板。
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
from decimal import Decimal
from pathlib import Path
from tempfile import NamedTemporaryFile
from unittest.mock import patch

import pdfplumber
import yaml

from service import api

ROOT = Path(__file__).resolve().parents[1]
PUBLIC = ROOT / "docs/public"
REVENUE = "is.operating_revenue_current"
PRIOR = "is.operating_revenue_prior_as_presented"
PARENT = "is.net_profit_attributable_to_parent"


def webp(data: bytes) -> str:
    return "data:image/webp;base64," + base64.b64encode(data).decode("ascii")


def excerpts(stem, expected_hash, locations):
    # 固定坐标只适用于这一版 PDF。哈希不同，不能拿另一版相同位置的内容证明这句话。
    raw = (ROOT / "data/raw" / f"{stem}.pdf").read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected_hash:
        raise ValueError(f"{stem} 年报与签署记录不符，停止生成")
    result = []
    with pdfplumber.open(io.BytesIO(raw), pages=list(locations)) as doc:
        for page in doc.pages:
            title, box, keyword = locations[page.page_number]
            cut = page.crop(box)
            if keyword not in cut.extract_text().replace(" ", ""):
                raise ValueError(f"{stem} 第 {page.page_number} 页的摘录缺少 {keyword}")
            image = cut.to_image(resolution=216, antialias=True).original
            buf = io.BytesIO()
            image.save(buf, format="WEBP", lossless=True)
            result.append(dict(page=page.page_number, title=title, key=keyword, image=webp(buf.getvalue())))
    if len(result) != len(locations):
        raise ValueError(f"{stem} 年报摘录不完整")
    return result


def choice(label, amount, rate):
    return {"label": label, "amount": f"{Decimal(amount):,.2f}", "rate": rate}


def snapshot(stem, text, url, locations):
    signed = yaml.safe_load((ROOT / "data/verified" / f"{stem}.yaml").read_text(encoding="utf-8"))
    meta = signed["meta"]
    # 与 README 测试同一条离线路径，不读本机模型配置，不外发文本。
    with patch.object(api, "_provider", return_value=None):
        status, result = api.verify_endpoint({"text": text})
    if status != 200:
        raise ValueError(f"{stem} 核查未返回报告：HTTP {status}")
    first, second = result["report"]["claims"]
    verdicts = [first["verdict"], second["verdict"]]
    answer = second["answer"]
    growth = stem == "600309_2019"
    expected = "INCONSISTENT" if growth else "AMBIGUOUS_BASIS"
    if verdicts != [expected, "CONSISTENT"] or first["answer"]["value"] != answer["value"]:
        raise ValueError(f"{stem} 判定或口径已变，请重新核对题解")
    if (answer["entity"], answer["period"]) != (meta["stock_code"], meta["fiscal_year"]):
        raise ValueError(f"{stem} 取数主体或年度不符")
    values = {k: Decimal(v) for k, v in answer["inputs"].items()}
    if any(v != Decimal(signed["fields"][k]) for k, v in values.items()):
        raise ValueError(f"{stem} 核查取值与签署记录不符")
    revenue = values[REVENUE]
    rate = Decimal(answer["value"])
    # 正式取值、结果来自引擎。以下两项人工对照只解释差别，不进入指标定义。
    if growth:
        if "restated" not in answer["flags"]:
            raise ValueError("万华比较期重述标记缺失")
        original = Decimal("60621193436.91")  # 第 6 页调整前列，不是引擎的可比数。
        choices = [choice("2018 年 · 调整后", values[PRIOR], f"{rate:+.2%}"),
                   choice("2018 年 · 调整前", original, f"{revenue / original - 1:+.2%}")]
    else:
        total = Decimal(signed["fields"]["is.net_profit"])
        choices = [choice("净利润", total, f"{total / revenue:.2%}"),
                   choice("归母净利润", values[PARENT], f"{rate:.2%}")]
    return {
        "code": meta["stock_code"], "year": meta["fiscal_year"], "name": meta["short_name"],
        "input": text, "verdicts": verdicts, "page": result["page"], "version": answer["metric_version"],
        "base": f"{revenue:,.2f}", "choices": choices, "correct": 0 if growth else 1,
        "url": "https://static.cninfo.com.cn/finalpage/" + url, "sha256": meta["source_pdf_sha256"],
        "sources": excerpts(stem, meta["source_pdf_sha256"], locations),
    }


def build():
    cases = [
        snapshot("600309_2019", "万华化学 2019 年营业收入同比增长率 12.26%，万华化学 2019 年营业收入同比增长率 -6.57%。",
                 "2020-03-31/1207432775.PDF", {
                     6: ("主要会计数据 · 两列上年数", (61, 393, 559, 465), "60,621,193,436.91"),
                     7: ("比较数据调整说明", (81, 71, 540, 121), "吸收合并万华化工"),
                     75: ("合并利润表 · 营业收入", (81, 416, 540, 509), "72,837,108,238.47"),
                 }),
        snapshot("600519_2023", "贵州茅台 2023 年净利率 50.6%，贵州茅台 2023 年归母净利率 50.6%。",
                 "2024-04-03/1219506510.PDF", {
                     63: ("合并利润表 · 营业收入", (82, 172, 539, 264), "147,693,604,994.14"),
                     64: ("合并利润表 · 净利润与归母净利润", (82, 201, 539, 369), "74,734,071,550.75"),
                 }),
    ]
    template = Path(__file__).with_name("first_review.template.html").read_text(encoding="utf-8")
    payload = json.dumps(cases, ensure_ascii=False, indent=2).replace("<", "\\u003c")
    return template.replace("{{LENS}}", webp((PUBLIC / "review-lens.webp").read_bytes())).replace("{{CASES}}", payload)


if __name__ == "__main__":
    doc = build()
    output = PUBLIC / "first-review.html"
    with NamedTemporaryFile(dir=PUBLIC, mode="w", encoding="utf-8", newline="\n", delete=False) as temp:
        temp.write(doc)
    Path(temp.name).replace(output)
    print(f"{output.name}: {output.stat().st_size:,} bytes")
