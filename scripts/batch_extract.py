#!/usr/bin/env python
"""整批读数器：在一个有抽样框的样本上数「抽成几份、拒答几份、为什么」（`D-048`，`R-4`）。

## 这不是门禁

它不产生通过/不通过判定，已登记在 `scripts/check_gates.py` 的 `NOT_GATES` 里。
退出码只说明脚本有没有跑完。读数由人写进 `docs/agent/phase-01.5/BATCH-SH2024.md`。

## 为什么在仓库里

理由同 `probe_fields.py` 抬头（台账 `A-10`）：留在 scratchpad 里的探测等于没做过。
2026-11-12 又丢了一次：`R-4` 第一遍整批的脚本和 171 行结果放在 scratchpad，
两天后目录被清空，只能重跑。

## 它不做什么

- 不改 PDF 侧的任何值（`D-013`），只记状态、拒答码、零命中的字段名和记录数。
- 不判「这份该不该抽成」。拒答是 fail-closed 的正常出口；`summarize` 只按结构归类
  （异常类型、锚点个数、零命中的字段），不看任何数值。
- PDF 不进仓库：读上游 `cninfo-financial-analyzer` 的 `data/raw/rvp/`，只读不写。
  结果写进 `data/results/`（已在 `.gitignore`）。

## 用法（仓库根目录）

    export PYTHONDONTWRITEBYTECODE=1
    python -X utf8 scripts/batch_extract.py extract \\
        --pdf-dir ../cninfo-financial-analyzer/data/raw/rvp \\
        --manifest ../cninfo-financial-analyzer/data/results/rvp_manifest.json \\
        --year 2024 --out data/results/batch-sh2024
    python -X utf8 scripts/batch_extract.py crosscheck --pdf-dir ... --manifest ... --year 2024 --out data/results/batch-sh2024
    python -X utf8 scripts/batch_extract.py summarize --out data/results/batch-sh2024 > summary.md

`crosscheck` 要联网（AKShare），每次取数后停 1.5 秒；响应存进 `<out>/akshare/`，再跑时回放。
每个输出目录对应一次实验。换年度、样本或抽取器版本时使用新目录。
抽取按股票续跑；对照会重试上次未取得响应的股票，汇总取每股最近一次结果。

## `D-049` 之后的两个读数

`D-049` 起一张表或一个字段抽不到，不再中止整份。`extract` 每行记下计划字段（`planned`）
与抽不到的明细（`unavailable`，带范围与原因），状态分 `OK`（一个不缺）/ `PARTIAL` / `REFUSED` / `EXCEPTION`。
`summarize` 分别报「整份完成数」与「可用字段 / 计划字段」（`N-99` 判据）。
改前跑的目录（行里没有 `planned`）照旧能汇总，只是不报逐字段读数。

负控制（错列）：把会计年度报晚一年，只跑整份抽全的那几份，三张报表应当整表拒答：

    python -X utf8 scripts/batch_extract.py extract --pdf-dir ... --manifest ... --year 2024 \\
        --as-year 2025 --stocks 600282 600285 ... --out data/results/<新目录>
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

def _done(path: Path) -> set:
    if not path.is_file():
        return set()
    return {json.loads(line)["stock"] for line in path.read_text(encoding="utf-8").splitlines() if line.strip()}


def _rows(path: Path) -> list:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _append(path: Path, row: dict) -> None:
    with path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def checked_pdfs(pdf_dir: Path, manifest_path: Path, year: int) -> dict:
    """计数前先检查样本完整性，包括断点续跑时已处理的文件。"""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    expected = {s for s, entry in manifest.items() if entry["status"] == "ok"}
    files = {p.name.split("_")[0]: p for p in pdf_dir.glob(f"*_{year}.pdf")}
    if not expected or set(files) != expected:
        raise ValueError("PDF 名单与清单下载成功的名单不符")
    for stock, pdf in files.items():
        with pdf.open("rb") as fh:
            if hashlib.file_digest(fh, "sha256").hexdigest() != manifest[stock]["sha256"]:
                raise ValueError(f"{stock} PDF SHA-256 与清单不符")
    return {s: (files[s], manifest[s]) for s in sorted(files)}


def _planned_fields(plan) -> list:
    """计划里每一个会产出记录的字段。`REPORT_METADATA` 进 `derived` 不进记录，不算。"""
    from extractor.mapping import load_pdf_mapping
    from extractor.record import RecordKind

    return sorted(
        e.field_id
        for ns, stmt in plan
        for e in load_pdf_mapping(ns).for_statement(stmt)
        if e.kind is not RecordKind.REPORT_METADATA
    )


def phase_extract(
    pdf_dir: Path,
    manifest_path: Path,
    year: int,
    out: Path,
    as_year: int | None = None,
    stocks: list[str] | None = None,
) -> None:
    from extractor.pipeline import DEFAULT_EXTRACTION_PLAN, extract_batch
    from extractor.reconcile import reconcile_batch
    from extractor.record import CellState, RetrievalOutcome

    files = checked_pdfs(pdf_dir, manifest_path, year)
    if stocks:
        outside = sorted(set(stocks) - set(files))
        if outside:
            raise ValueError(f"样本外的股票代码：{outside}")
        files = {s: files[s] for s in sorted(set(stocks))}
    planned = _planned_fields(DEFAULT_EXTRACTION_PLAN)
    fiscal_year = year if as_year is None else as_year
    target = out / "extract.jsonl"
    done = _done(target)
    for stock, (pdf, entry) in files.items():
        if stock in done:
            continue
        row = {"stock": stock, "title": entry.get("title"), "sha_ok": True,
               "fiscal_year": fiscal_year, "planned": planned}
        t0 = time.time()
        try:
            batch = extract_batch(stock, fiscal_year, pdf_path=pdf, plan=DEFAULT_EXTRACTION_PLAN)
        except Exception as exc:  # 记下来，不吞：异常类型本身就是一类结果
            row.update(status="EXCEPTION", error=type(exc).__name__, detail=str(exc)[:300])
        else:
            if hasattr(batch, "records"):
                unavailable = [
                    {"field_id": u.field_id, "statement": u.statement, "scope": u.scope.value,
                     "reason": u.reason[:300]}
                    for u in batch.unavailable
                ]
                no_value = {
                    r.field_id: ("attempted_unknown" if r.retrieval is RetrievalOutcome.ATTEMPTED_UNKNOWN
                                 else "row_absent")
                    for r in batch.records
                    if r.retrieval is RetrievalOutcome.ATTEMPTED_UNKNOWN or r.cell_state is CellState.ROW_ABSENT
                }
                row.update(status="PARTIAL" if unavailable else "OK", n_records=len(batch.records),
                           fields=sorted(r.field_id for r in batch.records), unavailable=unavailable,
                           no_value=no_value,
                           # 闸门判定会闩死批次；这里已记完，之后不再往批次里加东西。
                           gate_passed=bool(reconcile_batch(batch).passed))
            else:
                row.update(status="REFUSED", code=batch.code.name, detail=str(batch.detail)[:300])
        row["seconds"] = round(time.time() - t0, 1)
        _append(target, row)
        note = row.get("code", row.get("error", "")) or f"缺 {len(row.get('unavailable') or [])}"
        print(stock, row["status"], note, row["seconds"], "s", flush=True)


def phase_crosscheck(pdf_dir: Path, manifest_path: Path, year: int, out: Path, limit: int | None) -> None:
    from extractor.crosscheck import (
        CrossCheckVerdict,
        cross_validate_batch,
        fetch_reference,
        load_all_akshare_mappings,
        references_from_payload,
    )
    from extractor.pipeline import DEFAULT_EXTRACTION_PLAN, extract_batch

    files = checked_pdfs(pdf_dir, manifest_path, year)
    rows = _rows(out / "extract.jsonl")
    if (len(rows) != len(files) or {r["stock"] for r in rows} != set(files)
            or not all(r["sha_ok"] for r in rows)):
        raise ValueError("离线记录不完整或未通过哈希核对")
    ok = [r for r in rows if r["status"] == "OK"]
    target = out / "crosscheck.jsonl"
    fixtures = out / "akshare"
    fixtures.mkdir(exist_ok=True)
    done = {r["stock"] for r in _rows(target) if r["status"] == "OK"}
    tables = load_all_akshare_mappings()
    count = 0
    for r in ok:
        stock = r["stock"]
        if stock in done:
            continue
        if limit is not None and count >= limit:
            break
        count += 1
        row = {"stock": stock}
        fixture = fixtures / f"{stock}_{year}.json"
        if fixture.is_file():
            payload = json.loads(fixture.read_text(encoding="utf-8"))
            row["reference"] = "replayed"
        else:
            payload = fetch_reference(stock, year)
            time.sleep(1.5)
            if not isinstance(payload, dict):
                row.update(status="REFERENCE_REFUSED", detail=str(getattr(payload, "detail", payload))[:300])
                _append(target, row)
                print(stock, row["status"], flush=True)
                continue
            tmp = fixture.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(fixture)
            row["reference"] = "fetched"
        batch = extract_batch(stock, year, pdf_path=pdf_dir / f"{stock}_{year}.pdf", plan=DEFAULT_EXTRACTION_PLAN)
        outcome = cross_validate_batch(batch, references_from_payload(payload, tables), period=f"{year}1231")
        verdicts = {v.name: 0 for v in CrossCheckVerdict}
        reasons: dict = {}
        disagreements = []
        for res in outcome.results:
            verdicts[res.verdict.name] += 1
            if res.verdict is CrossCheckVerdict.INCOMPARABLE and res.incomparable_reason is not None:
                reasons[res.incomparable_reason.name] = reasons.get(res.incomparable_reason.name, 0) + 1
            if res.verdict is CrossCheckVerdict.DISAGREES:
                disagreements.append({
                    "field": res.field_id,
                    "pdf": None if res.pdf_value is None else str(res.pdf_value),
                    "ref": None if res.reference_value is None else str(res.reference_value),
                    "diff": None if res.difference is None else str(res.difference),
                    "ref_column": res.reference_column,
                })
        row.update(status="OK", verdicts=verdicts, incomparable=reasons, disagreements=disagreements,
                   unreferenced=list(outcome.unreferenced))
        _append(target, row)
        print(stock, verdicts, flush=True)


def field_readings(rows: list) -> dict | None:
    """`D-049`（`N-99` 判据）的两个读数，外加每个字段的去向。

    - `complete`：一个字段都不缺的报告份数（与改前「整份成功」同一口径）；
    - `available` / `planned`：抽到的计划字段数 / 计划字段数。拒答与异常的报告照样进分母，分子记 0。
    - `no_value`：`available` 里不带值的记录（`ROW_ABSENT` / `ATTEMPTED_UNKNOWN`）按类计数。
      它们是记录，公式却拒算（`formula._operand`），所以单独报，不混进分子了事。
    - `gate_passed`：勾稽闸门（`D-018`）通过的份数。闸门不过，这一份一个指标都算不了 ——
      资产负债表整表拒答时就是这样，哪怕利润表与现金流量表都抽到了。

    行里没有 `planned`（改前跑的那一批）就返回 `None`：宁可不报，不拿别的东西凑一个分母。
    """
    if not rows or any("planned" not in r for r in rows):
        return None
    per: dict = defaultdict(lambda: {"extracted": 0, "table": 0, "field": 0, "whole": 0})
    no_value: Counter = Counter()
    available = planned = complete = gate_passed = 0
    for r in rows:
        plan = list(r["planned"])
        fields = set(r.get("fields") or ()) & set(plan)
        scope = {u["field_id"]: u["scope"] for u in r.get("unavailable") or ()}
        planned += len(plan)
        available += len(fields)
        complete += r["status"] == "OK"
        gate_passed += r.get("gate_passed") is True
        no_value.update(kind for f, kind in (r.get("no_value") or {}).items() if f in fields)
        for f in plan:
            if f in fields:
                per[f]["extracted"] += 1
            elif f in scope:
                per[f][scope[f]] += 1
            elif r["status"] in ("REFUSED", "EXCEPTION"):
                per[f]["whole"] += 1
            else:
                # 批次交出来了，这个字段却既没抽到也没记为抽不到 —— 那是抽取器的缺陷，不是一类结果。
                raise ValueError(f"{r['stock']} 的 {f} 既不在记录里，也不在 unavailable 里")
    return {"reports": len(rows), "complete": complete, "available": available,
            "planned": planned, "no_value": dict(no_value), "gate_passed": gate_passed,
            "per_field": dict(per)}


def _table_reason_kind(reason: str) -> str:
    """整表拒答的原因按结构归类，口径与 `category` 一致。不看任何数值。"""
    m = re.search(r"在这份 PDF 上定位到 (\d+) 个锚点", reason)
    if m:
        return f"锚点 = {m.group(1)}"
    if "找不到含 '项目' 的表头行" in reason:
        return "锚点后找不到表头"
    if "读不到" in reason and ("单位" in reason or "币种" in reason):
        return "缺单位或币种"
    if "绑不到口径" in reason:
        return "期间列绑不上"
    if "版面视图的锚点是" in reason:
        return "视图不是要抽的表"
    return "其他"


def category(row: dict) -> str:
    """只按结构归类：异常类型、零命中的字段、锚点个数。不看任何数值。"""
    if row["status"] in ("OK", "PARTIAL"):
        return row["status"]
    detail = row.get("detail") or ""
    if row["status"] == "EXCEPTION":
        m = re.match(r"(\S+) 的 label 变体", detail)
        if row.get("error") == "MappingZeroHit" and m:
            return "MappingZeroHit:" + m.group(1)
        if "表头里绑不到口径" in detail:
            return "表头未能绑定期间列"
        return "EXCEPTION:" + str(row.get("error"))
    m = re.search(r"'([^']+)' 在这份 PDF 上定位到 (\d+) 个锚点", detail)
    if m:
        return f"锚点 {m.group(1)} = {m.group(2)}"
    if "找不到含 '项目' 的表头行" in detail:
        return "锚点后找不到表头"
    if "读不到单位与币种" in detail:
        return "缺单位或币种"
    return "REFUSED:" + str(row.get("code"))


def summarize(out: Path, financial_stocks: set[str]) -> str:
    rows = _rows(out / "extract.jsonl")
    if financial_stocks - {r["stock"] for r in rows}:
        raise ValueError("金融分组包含样本外股票代码")
    cats, cats_fin, members = Counter(), Counter(), defaultdict(list)
    for r in rows:
        c = category(r)
        financial = r["stock"] in financial_stocks
        (cats_fin if financial else cats)[c] += 1
        members[c].append(r["stock"] + ("*" if financial else ""))
    lines = [f"# 整批读数（{len(rows)} 份）", "",
             f"sha_ok：{sum(1 for r in rows if r['sha_ok'])} / {len(rows)}",
             f"单列金融样本（按传入的股票代码，带 *）：{len(financial_stocks)} 份", "",
             "| 结果 | 其余样本 | 单列金融样本 |", "|---|---:|---:|"]
    order = sorted(set(cats) | set(cats_fin), key=lambda k: (-(cats[k] + cats_fin[k]), k))
    lines += [f"| {c} | {cats[c]} | {cats_fin[c]} |" for c in order]
    lines += ["", "OK 的记录数分布：" + json.dumps(dict(Counter(r.get("n_records") for r in rows if r["status"] == "OK")))]
    secs = sorted(r["seconds"] for r in rows)
    if secs:
        lines.append(f"耗时：合计 {sum(secs):.0f} 秒，中位 {secs[len(secs) // 2]} 秒")
    lines += ["", "## 逐类名单", ""]
    lines += [f"- **{c}**（{len(members[c])}）：{', '.join(members[c])}" for c in order]

    readings = field_readings(rows)
    if readings is None:
        lines += ["", "（这一批是 `D-049` 之前跑的，行里没有计划字段，不报逐字段读数。）"]
    else:
        lines += ["", "## 两个读数（D-049）", "",
                  f"整份完成数：{readings['complete']} / {readings['reports']}",
                  f"可用字段：{readings['available']} / {readings['planned']}（拒答与异常的报告照样进分母）",
                  "其中不带值、公式拒算的记录：" + json.dumps(readings["no_value"], ensure_ascii=False),
                  f"勾稽闸门通过（能算指标的前提，D-018）：{readings['gate_passed']} / {readings['reports']}",
                  "", "| 字段 | 抽到 | 整表拒 | 单字段拒 | 整份没出来 |", "|---|---:|---:|---:|---:|"]
        for f in sorted(readings["per_field"]):
            c = readings["per_field"][f]
            lines.append(f"| `{f}` | {c['extracted']} | {c['table']} | {c['field']} | {c['whole']} |")
        tables = Counter()
        for r in rows:
            seen = {(u["statement"], _table_reason_kind(u["reason"]))
                    for u in r.get("unavailable") or () if u["scope"] == "table"}
            tables.update(seen)
        lines += ["", "整表拒答（按报表与原因，每份报告每张表计一次）：", "",
                  "| 报表 | 原因 | 份数 |", "|---|---|---:|"]
        lines += [f"| {s} | {k} | {n} |" for (s, k), n in sorted(tables.items(), key=lambda kv: -kv[1])]

    crows = list({r["stock"]: r for r in _rows(out / "crosscheck.jsonl")}.values())
    if crows:
        tot, reasons, dis = Counter(), Counter(), []
        for r in crows:
            tot.update(r.get("verdicts") or {})
            reasons.update(r.get("incomparable") or {})
            dis += [(r["stock"], d) for d in r.get("disagreements") or []]
        lines += ["", f"## crosscheck（{len(crows)} 份）", "",
                  "判定合计：" + json.dumps(dict(tot), ensure_ascii=False),
                  "不可比原因：" + json.dumps(dict(reasons), ensure_ascii=False),
                  "无对照映射的记录：" + str(sum(len(r["unreferenced"]) for r in crows if r["status"] == "OK")),
                  "对照源拒答：" + str(sum(1 for r in crows if r.get("status") == "REFERENCE_REFUSED")), "",
                  "| 股票 | 一致 | 不一致 | 不可比 |", "|---|---:|---:|---:|"]
        for r in crows:
            v = r.get("verdicts") or {}
            lines.append(f"| {r['stock']} | {v.get('AGREES', '')} | {v.get('DISAGREES', '')} | {v.get('INCOMPARABLE', '')} |")
        if dis:
            lines += ["", "| 股票 | 字段 | PDF | AKShare | 差额 | AKShare 列 |", "|---|---|---:|---:|---:|---|"]
            lines += [f"| {s} | `{d['field']}` | {d['pdf']} | {d['ref']} | {d['diff']} | {d['ref_column']} |" for s, d in dis]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("phase", choices=("extract", "crosscheck", "summarize"))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--pdf-dir", type=Path)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--year", type=int)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--financial-stocks", nargs="+", default=[], help="汇总时单列的金融样本股票代码")
    parser.add_argument("--as-year", type=int, help="负控制：按这个会计年度去抽（PDF 仍按 --year 取）")
    parser.add_argument("--stocks", nargs="+", help="只跑这几份（须在样本内）")
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    if args.phase == "extract":
        if not (args.pdf_dir and args.manifest and args.year):
            parser.error("extract 需要 --pdf-dir、--manifest、--year")
        phase_extract(args.pdf_dir, args.manifest, args.year, args.out, args.as_year, args.stocks)
    elif args.phase == "crosscheck":
        if not (args.pdf_dir and args.manifest and args.year):
            parser.error("crosscheck 需要 --pdf-dir、--manifest、--year")
        phase_crosscheck(args.pdf_dir, args.manifest, args.year, args.out, args.limit)
    else:
        sys.stdout.write(summarize(args.out, set(args.financial_stocks)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
