"""离线抽取导出：把抽取结果落盘，让服务能回答**真实公司**（`N-61`）。

## 这一步为什么必须存在

Phase 1.5 建成的抽取器一直是在测试与人工核对里**现跑**的，产物没留下来。
`src/service/` 因此只能读到合成夹具 —— 服务能答的全是虚构公司。
中间缺的就是这一步：跑一次抽取器，把结果写成
`data/extracted/<code>_<year>.yaml`，服务只读它。

**它不是计划任务**（人手动跑，加一家公司跑一次），
**也不是记录系统**（内容可由公开年报重新推导，删掉重跑得到同一份）。
⇒ 不碰 `D-021` 豁免三的两句判据。

## 🔴 准入清单：只导出**人工逐字段核对过的**字段

这个模块最要紧的一行不是「怎么写文件」，是**「不写哪些字段」**。

抽取质量在没核对过的字段上是**未知的**。产品一旦对外输出没人验过的数，
「可审计」这个卖点当场赔光 —— 那比答错一道题严重得多。

⇒ `data/verified/<code>_<year>.yaml` 是准入清单，**导出只认它**：

| 情形 | 处置 | 为什么 |
|---|---|---|
| 抽到了、清单里没有 | **丢掉**，并把丢了哪些写进产物的 `meta.dropped` | 抽取器合法地比核对过的多（万华那 3 个 `notes.*`）。丢掉是保守方向，且**留痕** |
| 清单里有、没抽到 | **整份拒绝导出** | 这是回归：昨天还能取到的字段今天取不到了 |
| 两边都有、值对不上 | **整份拒绝导出** | 要么抽取器变了，要么清单抄错了。**两种都不该继续往下走** |

第三条是这套设计的关键：清单里的取值**抄自签署过的核对记录，不是抄自抽取器**。
抄错的后果是导出失败，**不是**导出一个错的数 —— 失败方向是安全的。

## 产物里为什么要带出处

服务读到的每一行都要能回答「这个数是从哪一页哪一列来的」。
`provenance` 那一段就是给这个用的 —— `D-003` 说证据链是第一类产物不是日志，
那么把页码留在一个跑完就丢的进程内存里，等于没有。
"""

from __future__ import annotations

import hashlib
import json
import re
from decimal import Decimal, InvalidOperation, getcontext
from pathlib import Path
from tempfile import TemporaryDirectory

from semantic_layer._yaml import load_yaml
from semantic_layer.resolve import Refusal

from .notes import COMBINATION_ITEMS
from .pipeline import DEFAULT_EXTRACTION_PLAN, extract_batch
from .record import (
    BasisConfirmation, CellState, ExtractionStatus, RetrievalOutcome, SourceFreshness, make_batch_id,
)

__all__ = [
    "ExportRejected",
    "VERIFIED_DIR",
    "EXTRACTED_DIR",
    "export_one",
    "load_verified",
    "render_yaml",
    "verified_pairs",
    "write_export",
    "export_directory",
]

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
VERIFIED_DIR = REPO_ROOT / "data" / "verified"
EXTRACTED_DIR = REPO_ROOT / "data" / "extracted"


class ExportRejected(Exception):
    """导出被拒。**不是异常情况，是这个模块存在的理由** —— 见模块 docstring 的表。"""


def verified_pairs(verified_dir: Path | None = None) -> list:
    """有准入清单的 `(股票代码, 年度)`。**产品的覆盖面上限就是这个集合。**"""
    directory = VERIFIED_DIR if verified_dir is None else Path(verified_dir)
    if not directory.is_dir():
        return []
    out = []
    for path in sorted(directory.glob("*.yaml")):
        meta = load_verified(path)["meta"]
        out.append((meta["stock_code"], meta["fiscal_year"]))
    return out


def _identity(stock_code, year) -> str:
    if (not isinstance(stock_code, str) or not re.fullmatch("[0-9]{6}", stock_code)
            or type(year) is not int or not 1000 <= year <= 9999):
        raise ExportRejected("股票代码须为六位文本，年度须为四位整数")
    return f"{stock_code}_{year}.yaml"


def _approved_text(value) -> bool:
    # PyYAML 可从转义序列构造出不能按 UTF-8 原样写回并读出的码点。
    return (isinstance(value, str) and bool(value.strip())
            and not re.search(r"[\ud800-\udfff\ufffe\uffff]", value))


def load_verified(path: Path) -> dict:
    """验证清单结构和文件身份。签署内容本身仍需人工核验。"""
    path = Path(path)
    try:
        data = load_yaml(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ExportRejected(f"无法读取核对清单 {path.name}：{exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("meta"), dict):
        raise ExportRejected(f"{path.name} 缺少有效的 meta")
    meta = data["meta"]
    if path.name != _identity(meta.get("stock_code"), meta.get("fiscal_year")):
        raise ExportRejected(f"{path.name} 与清单中的公司或年度不一致")
    for key in ("short_name", "full_name"):
        if key in meta and not _approved_text(meta[key]):
            raise ExportRejected(f"{path.name} 的 {key} 须为非空公司名称")
    digest = meta.get("source_pdf_sha256")
    if not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest):
        raise ExportRejected(f"{path.name} 缺少有效的 source_pdf_sha256")
    signed, sections = meta.get("signed_off"), meta.get("verification_sections")
    if (not _approved_text(signed)
            or not isinstance(sections, list) or not sections
            or not all(_approved_text(v) for v in sections)):
        raise ExportRejected(f"{path.name} 缺少签署记录或核对章节")
    approved = data.get("fields")
    if not isinstance(approved, dict) or not approved:
        raise ExportRejected(f"{path.name} 没有已核对字段")
    # 万华的首签明确只覆盖三张主表。三个附注字段的准入依据在 §D.19。
    if (meta["stock_code"], meta["fiscal_year"]) == ("600309", 2019):
        if "D.18" not in sections:
            raise ExportRejected(f"{path.name} 缺少主表核对章节 D.18")
        if any(str(k).startswith("notes.") for k in approved) and (
            "D.19" not in sections or not _approved_text(meta.get("signed_off_d19"))
        ):
            raise ExportRejected(f"{path.name} 的附注缺少 D.19 补核记录")
    for key, value in approved.items():
        if not isinstance(key, str) or not re.fullmatch(r"[a-z_]\w*\.[a-z_]\w*", key, re.ASCII):
            raise ExportRejected(f"{path.name} 中字段名无效：{key!r}")
        try:
            if key in ("notes.restatement_flag", "notes.consolidation_scope_change"):
                if type(value) is not bool:
                    raise ExportRejected("标记值须为布尔值")
            elif key == "notes.business_combination_type":
                choices = {item.name for item in COMBINATION_ITEMS}
                if (not isinstance(value, list) or not all(isinstance(v, str) and v in choices for v in value)
                        or len(value) != len(set(value))):
                    raise ExportRejected("企业合并类型须为无重复的已登记类型列表")
            elif not isinstance(value, str) or _comparable(value)[0] != "num":
                # 未加引号的 010、1:02、20_0 都会在 YAML 解码时变成另一种整数。
                raise ExportRejected("已核金额请用引号保留十进制原文")
        except ExportRejected as exc:
            raise ExportRejected(f"{path.name} 的 {key}：{exc}") from exc
    return data


def _comparable(value) -> tuple:
    """把「清单里写的」与「抽取器给的」化到同一种可比形式。

    ⚠️ **数值一律走 `Decimal` 比大小，不比字符串**：`"48697611501.20"` 与
    `"48697611501.2"` 是同一个数，而字符串不相等。核对记录里两种写法都出现过
    （`COMPUTED-VALUES.md` §5.1 的 AKShare 列就有省略末位零的）。
    布尔与集合按字面比 —— 它们本来就没有格式歧义。
    """
    if isinstance(value, bool):
        return "bool", value
    if isinstance(value, (list, tuple)):
        if not all(isinstance(v, str) and v.strip() for v in value):
            raise ExportRejected("集合项必须为非空文本")
        return "set", tuple(sorted(value))
    # YAML 浮点数在解码时就可能丢失末位，无法回推签署的原文。
    if not isinstance(value, (str, int, Decimal)) or not re.fullmatch(
        r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", str(value)
    ):
        raise ExportRejected("须为十进制数值（小数用引号包住）、布尔值或集合")
    # 直接比较 Decimal。normalize() 会按当前精度舍入两个不同的大数。
    try:
        number = Decimal(str(value))
    except InvalidOperation as exc:
        raise ExportRejected("十进制数值无效") from exc
    ctx = getcontext()
    if not number.is_finite() or not ctx.Emin <= number.adjusted() <= ctx.Emax:
        raise ExportRejected("十进制数值超出范围")
    return "num", number


def _yaml_scalar(value) -> str:
    """写成 YAML 字面量。

    🔴 **数值必须加引号。** 不加引号 `yaml.safe_load` 会读成 float，
    14 位以上有效数字被悄悄改掉 —— 而这里每一个数都是 14 位以上。
    """
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_yaml_scalar(str(v)) for v in value) + "]"
    # JSON 默认保留部分 YAML 会拒绝或折叠成空格的分隔符。
    return re.sub(
        r"[\x7f-\x9f\u2028\u2029]", lambda m: f"\\u{ord(m[0]):04x}",
        json.dumps(str(value), ensure_ascii=False),
    )


def export_one(
    stock_code: str,
    year: int,
    pdf_path: Path | str | None = None,
    verified_dir: Path | None = None,
    plan=None,
) -> dict:
    """跑一次抽取，按准入清单过滤，返回**要写进文件的那份字典**（不落盘）。

    落盘与渲染分开，是为了让测试能在不写文件的情况下检查过滤逻辑。
    """
    directory = VERIFIED_DIR if verified_dir is None else Path(verified_dir)
    vpath = directory / _identity(stock_code, year)
    if not vpath.is_file():
        raise ExportRejected(
            "没有 " + str(stock_code) + "/" + str(year) + " 的人工核对清单（" + str(vpath) + "）。"
            "**先核对，再导出** —— 没核对过的公司不许进产品，见 N-61。"
        )
    verified = load_verified(vpath)
    meta = verified["meta"]
    allow = verified["fields"]

    pdf = Path(pdf_path) if pdf_path is not None else REPO_ROOT / str(meta.get("source_pdf") or "")
    if not pdf.is_file():
        raise ExportRejected("找不到年报 PDF：" + str(pdf) + "（PDF 不进版本控制，得自己先取回来）")
    digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
    expected_digest = meta["source_pdf_sha256"]
    if digest != expected_digest:
        raise ExportRejected(
            "PDF 不是核对时的那一份：清单记 " + str(expected_digest)[:12]
            + "…，手上这份是 " + digest[:12] + "…。**核对结论只对那一份 PDF 成立。**"
        )

    batch = extract_batch(
        str(stock_code),
        int(year),
        pdf_path=pdf,
        plan=DEFAULT_EXTRACTION_PLAN if plan is None else plan,
    )
    if isinstance(batch, Refusal):
        raise ExportRejected("抽取拒答 [" + batch.code.name + "]：" + str(batch.detail))

    identity = make_batch_id(stock_code, year, digest)
    if (batch.entity, batch.period, batch.pdf_sha256, batch.batch_id) != (stock_code, year, digest, identity):
        raise ExportRejected("抽取批次与核对清单中的公司、年度或 PDF 不一致")
    got = {}
    for record in batch.records:
        key = record.field_id
        if key in got:
            raise ExportRejected(f"同一批次中 {key} 有多条记录，无法确认取数出处")
        if record.batch_id != identity or record.pdf_sha256 != digest:
            raise ExportRejected(f"{key} 的批次标识或 PDF 与清单不一致")
        got[key] = record
    missing = sorted(set(allow) - set(got))
    if missing:
        # 抽取器记了「为什么没抽到」就一并说出来（`D-049`）。准入规则本身不变：照旧整份拒绝。
        why = {u.field_id: u.reason for u in batch.unavailable}
        raise ExportRejected(
            "清单里有、这次没抽到：" + "、".join(missing)
            + "。**这是回归，不是覆盖面变化** —— 先查抽取器，别改清单。"
            + "".join("\n  " + f + "：" + why[f] for f in missing if f in why)
        )

    mismatched = []
    for field_id, expected in sorted(allow.items()):
        record = got[field_id]
        actual = record.value
        if (record.status is not ExtractionStatus.SUCCESS
                or record.basis_confirmation is not BasisConfirmation.CONFIRMED
                or record.retrieval is not RetrievalOutcome.GOT_VALUE
                or record.source_freshness not in (SourceFreshness.REUSED_CACHED, SourceFreshness.FETCHED_THIS_RUN)
                or record.cell_state not in (CellState.VALUE_PRESENT, CellState.EMPTY_CELL)
                or (record.cell_state is CellState.EMPTY_CELL and _comparable(actual) != ("num", 0))):
            raise ExportRejected(f"{field_id} 缺少完整且已确认的取数记录")
        if _comparable(expected) != _comparable(actual):
            mismatched.append(field_id + "：清单 " + repr(expected) + " ≠ 抽取器 " + repr(actual))
    if mismatched:
        raise ExportRejected(
            "取值对不上，整份不导出：\n  " + "\n  ".join(mismatched)
            + "\n**要么抽取器变了，要么清单抄错了 —— 两种都不该继续往下走。**"
        )

    # 🔴 **本机绝对路径不进产物。** 走本地 PDF 复跑时 `source_url` 是
    # `file://C:/Users/.../` —— 那会把操作者的目录结构写进一个要提交的文件里
    # （而这个仓库按 `D-005` 到 Phase 4 才决定要不要公开）。
    # 出处以 **PDF 的 SHA-256** 为准，它比一个本机路径可核验得多。
    url = next((r.source_url for r in batch.records if r.source_url), None)
    if url and not re.fullmatch(
        r"https://static\.cninfo\.com\.cn/finalpage/\d{4}-\d{2}-\d{2}/\d+\.[Pp][Dd][Ff]",
        url, flags=re.ASCII,
    ):
        url = None

    dropped = sorted(set(got) - set(allow))
    row = {"stock_code": str(stock_code), "fiscal_year": int(year)}
    provenance = {}
    for field_id in sorted(allow):
        record = got[field_id]
        row[field_id] = record.value
        provenance[field_id] = {
            "page": record.page,
            "column_header": record.column_header,
            "cell_state": None if record.cell_state is None else record.cell_state.name,
            "mapping_version": record.mapping_version,
        }
    return {
        "meta": dict(meta),
        "source_pdf_sha256": digest,
        "batch_id": batch.batch_id,
        "source_url": url,
        "dropped": dropped,
        "row": row,
        "provenance": provenance,
    }


def render_yaml(payload: dict) -> str:
    """渲染成服务能直接读的那份 YAML。**手写渲染，不用 `yaml.dump`。**

    理由不是洁癖：`yaml.dump` 会把 `Decimal` 变成 `!!python/object` 或字符串，
    也不保证数值不被写成不带引号的 float。这里每一个数都必须**加引号**落盘。
    """
    meta = payload["meta"]
    L = [
        "# **真实年报抽取结果。由 `python -m extractor export` 生成，不要手改。**",
        "#",
        "# 手改这份文件等于绕过准入清单 —— 它存在的全部意义就是「只有核对过的数才到得了这里」。",
        "# 要加字段：先在 `data/verified/` 里核对并签署，再重跑导出。",
        "#",
        "# `kind: real` 是给渲染层看的：证据链里这一行会印年报出处与 PDF 哈希，",
        "# 而不是「合成夹具（虚构公司与数值）」那一句。**两者绝不能互相冒充。**",
        "",
        "meta:",
        "  fixture_id: " + _yaml_scalar("annual-report-" + str(meta.get("stock_code")) + "-" + str(meta.get("fiscal_year"))),
        "  kind: real",
        "  short_name: " + _yaml_scalar(meta.get("short_name")),
        "  full_name: " + _yaml_scalar(meta.get("full_name")),
        "  fiscal_year: " + str(meta.get("fiscal_year")),
        "  stock_code: " + _yaml_scalar(meta.get("stock_code")),
        "  source_pdf_sha256: " + _yaml_scalar(payload["source_pdf_sha256"]),
        "  source_url: " + _yaml_scalar(payload.get("source_url")),
        "  batch_id: " + _yaml_scalar(payload.get("batch_id")),
        "  signed_off: " + _yaml_scalar(meta.get("signed_off")),
        "  verification_sections: ["
        + ", ".join(_yaml_scalar(s) for s in (meta.get("verification_sections") or []))
        + "]",
    ]
    dropped = payload.get("dropped") or []
    L.append("  # 抽到了但**没经过人工核对**，因此没进这份文件。少答一道题，好过输出没人验过的数。")
    L.append("  dropped: [" + ", ".join(_yaml_scalar(d) for d in dropped) + "]")
    L.append("")
    L.append("rows:")
    row = payload["row"]
    L.append("  - stock_code: " + _yaml_scalar(row["stock_code"]))
    L.append("    fiscal_year: " + str(row["fiscal_year"]))
    for field_id in sorted(k for k in row if k not in ("stock_code", "fiscal_year")):
        L.append("    " + field_id + ": " + _yaml_scalar(row[field_id]))
    L.append("")
    L.append("# 每个字段是从哪一页哪一列来的。**证据链是第一类产物，不是日志**（`D-003`）——")
    L.append("# 把页码留在一个跑完就丢的进程内存里，等于没有。")
    L.append("provenance:")
    for field_id, p in sorted(payload["provenance"].items()):
        L.append(
            "  " + field_id + ": {page: " + str(p["page"])
            + ", column_header: " + _yaml_scalar(p["column_header"])
            + ", cell_state: " + _yaml_scalar(p["cell_state"])
            + ", mapping_version: " + str(p["mapping_version"]) + "}"
        )
    return chr(10).join(L) + chr(10)


def export_directory(out_dir: Path | None = None) -> Path:
    directory = EXTRACTED_DIR if out_dir is None else Path(out_dir)
    # 准入清单与产物同名，误用 --out 会覆盖签署记录。目录别名也要拦截。
    if directory.resolve() == VERIFIED_DIR.resolve():
        raise ExportRejected("导出目录与核对清单目录相同，请另选目录。")
    return directory


def write_export(payload: dict, out_dir: Path | None = None) -> Path:
    """落盘。**强制 LF** —— `.gitattributes` 靠它保住跨平台稳定的哈希（`D-012`）。"""
    directory = export_directory(out_dir)
    directory.mkdir(parents=True, exist_ok=True)
    meta = payload["meta"]
    path = directory / _identity(meta["stock_code"], meta["fiscal_year"])
    content = render_yaml(payload).encode("utf-8")
    # 只发布写完并已关闭的文件。临时文件不能以 .yaml 结尾，以免被覆盖清单读到。
    with TemporaryDirectory(dir=directory) as staging:
        tmp = Path(staging) / "export"
        tmp.write_bytes(content)
        if path.exists():
            tmp.chmod(path.stat().st_mode & 0o777)
        tmp.replace(path)
    return path
