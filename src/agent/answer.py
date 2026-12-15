"""答案组装：把计算结果与证据链拼成一个**可复核**的答案（`02-01` T3）。

## 两件产物，不是一件

1. **结构化答案对象** —— `AC-05` 的字段齐全率数的是它。
2. **人读渲染** —— `AC-06` 的复核者限时 5 分钟仅凭证据链判对错，**他读的就是这个**。
   `D-032`：`explain` 的表达契约上升为答案契约，口径一节**内嵌**
   `render_explanation` 的正文，不另写一份口径讲法。

⚠️ **「复用」指的是契约不是函数**：`render_explanation(defn)` 只吃定义、不吃计算结果。
所以答案特有的部分按同一套规矩**新写**，而附录**只有一个、在最末尾** ——
定义那份的附录内容并进来，不另起一段。

## 为什么不复用 `extractor.pipeline.evidence_completeness` 本身

那个函数按 `REQUIRED_EVIDENCE_KEYS` 数，而那套键是**PDF 抽取路径**的
（`page` / `anchor_page` / `pdf_sha256` / `column_header` …）。
frozen-01 走的是合成夹具，**没有 PDF、没有页码**。
给它们填一个数就是**伪造证据** —— 比缺证据严重得多。

⇒ 本模块用 frozen-01 题面自己声明的那套键，但**「齐全」的口径逐字沿用**：
键不存在、`null`、空串、占位值、恒零**一律不计入齐全**（`AC-05` 2026-08-22 写死）。
占位值词表**直接 import 同一个对象**，不抄一份 —— 有测试锁住它是同一个对象。

## 数据源适配器

`extractor.formula.evaluate_formula` 是全仓唯一的算术求值器（`D-017`），**不另写一个**。
它只通过 `by_field(path)` 取数、只读记录的 `retrieval` / `cell_state` / `value`
三个属性 ⇒ 夹具用一个同形的轻量记录接上去。
⚠️ 适配器**不冒充 `ExtractionRecord`**：它没有 `page` / `pdf_sha256`，
因为夹具确实没有这些东西。
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from copy import copy, deepcopy
from dataclasses import dataclass, field, replace
from decimal import Decimal, DecimalException, Underflow, getcontext, localcontext
from pathlib import Path
from typing import Any

from extractor.formula import evaluate_formula, field_refs, parse_formula
from extractor.notes import RESTATEMENT_HEADERS
from extractor.pipeline import PLACEHOLDER_TEXTS
from extractor.record import CellState, RetrievalOutcome
from semantic_layer import dsl
from semantic_layer._yaml import load_yaml
from semantic_layer.definition import MetricDefinition
from semantic_layer.explain import (
    appendix_blocks,
    render_appendix,
    render_explanation,
    rule,
    short_field_names,
    wrap,
)
from semantic_layer.resolve import (
    Refusal,
    RefusalCode,
    Registry,
    active_flags,
    comparison_scoped_flags,
    evaluate_refusal,
)

from .gate import GateRequest, execute, pre_execute
from .intent import Intent, _mentions, parse_intent
from .qualifiers import source_name_conflict
from .periods import CLOSING_DATE, YEAR_SPAN, column_is_partial

__all__ = [
    "REQUIRED_ANSWER_EVIDENCE",
    "FixtureSource",
    "Answer",
    "answer_question",
    "evidence_gaps",
    "evidence_stage",
    "render_answer",
    "required_answer_evidence",
]

#: 答案层证据链的必填键。**取自 frozen-01 题面自己声明的 `required_evidence`**，
#: 不是本模块发明的 —— 那三个键在 20 份题面里逐题写着。
REQUIRED_ANSWER_EVIDENCE: tuple = (
    "data_source",
    "metric_definition_version",
    "execution_hash",
)


def _sha256_text(text: str) -> str:
    # `surrogatepass`：题面里可能带孤立代理（`json.loads` 对它的转义写法不报错），
    # 默认的 `encode("utf-8")` 会抛 `UnicodeEncodeError` ⇒ 一路穿出去就是 5xx。
    # 对合法文本它与默认行为**逐字节相同**，所以不动任何既有哈希。
    # ⚠️ 这是同一个洞的第 3、4 处：`api._token_ok` 2026-09-08 补过头部那侧，
    #    2026-09-10 补 body 的长度检查，而真正崩的是这里 —— 测试逼出来的。
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


@dataclass(frozen=True)
class _FixtureCell:
    """夹具里的一个格子。**只有 `_operand` 真正会读的那三个属性。**

    刻意不长成 `ExtractionRecord`：那份记录带 `page` / `pdf_sha256`，
    而夹具没有 PDF。**给它们编一个值就是伪造证据。**
    """

    retrieval: RetrievalOutcome
    cell_state: CellState
    value: Any


def _as_number(value):
    """真实年报数据行里，**数字是带引号的字符串**，这里把它变回数。

    ## 为什么文件里要加引号

    `272699660092.25` 不加引号，`yaml.safe_load` 读成 float，
    14 位以上有效数字被悄悄改掉。而这两家公司的每一个数都是 14 位以上。
    ⇒ 文件里用文本保精度，**读进来的时候转成 `Decimal`**，不经过 float。

    ## 为什么非转不可（2026-09-06 实跑撞出来的）

    `evaluate_refusal(defn, source.row)` 拿的是**原始行**，不走 `by_field`。
    口径里的拒答条件会拿字段值跟数字比大小，字符串比不了 ——
    第一次拿真实数据问「600519 2023 年的资产负债率」当场
    `TypeError: '<=' not supported between instances of 'str' and 'int'`。

    解析带引号的数字与认定真实出处分开。合成夹具已有的数字原样保留（`D-012`）。
    """
    if not isinstance(value, str):
        return value
    try:
        return Decimal(value)
    except Exception:
        # 真的是文本（比如企业合并类型那种枚举），原样交出去。
        return value


def _plain_full_name(value):
    """`full_name` 去掉结尾那个说明性括注，用于登记成可解析的名字。

    合成夹具里写的是「华鑫科技股份有限公司**（虚构）**」——
    那个括注是**给读文件的人看的标注**，不是公司名的一部分，
    用户不会把它打进提问里。真实抽取结果没有括注，原样通过。

    ⚠️ **只剥结尾的整对全角括号，不动别处**。公司名里本来就可能有括号
    （「（中国）」这类），剥掉会造出一个不存在的名字。
    """
    text = str(value or "").strip()
    if text.endswith("）") and "（" in text:
        text = text[: text.rindex("（")].strip()
    return text or None


def _valid_number(value) -> bool:
    """保留来源类型。布尔值不能冒充金额，超出十进制上下文的指数不能参与求值。"""
    if isinstance(value, Decimal):
        ctx = getcontext()
        return value.is_finite() and ctx.Emin <= value.adjusted() <= ctx.Emax
    return type(value) is int or (type(value) is float and math.isfinite(value))


def _row_key(row):
    """拒绝布尔值、浮点数等可被 int() 强转到别的年度的键。"""
    if not isinstance(row, dict):
        return None
    code, year = str(row.get("stock_code")), str(row.get("fiscal_year"))
    if re.fullmatch("[0-9]{6}", code) and re.fullmatch("[0-9]{4}", year):
        return code, int(year)
    return None


def _matches_location(field_name: str, where: dict, row: dict, year: int) -> bool:
    """年报页码之外，校验列头中明确标出的年度与已声明的单元格状态。"""
    page, column = where.get("page"), where.get("column_header")
    if type(page) is not int or page <= 0:
        return False
    if "cell_state" in where:
        state = where["cell_state"]
        if state == CellState.EMPTY_CELL.name:
            # 导出时空格按零列示。整行不存在、未核实和非零金额都不能使用这一状态。
            value = _as_number(row.get(field_name))
            if not _valid_number(value) or value != 0:
                return False
        elif state != CellState.VALUE_PRESENT.name or row.get(field_name) is None:
            return False
    # 与抽取器的 NOTE_CHECKBOX、COLUMN_HEADER_PRESENCE 分别对应。
    # 附注中的金额仍需定位到列，只有实际勾选项没有列头。
    if field_name in {"notes.consolidation_scope_change", "notes.business_combination_type"}:
        return "column_header" in where and column is None
    if not isinstance(column, str) or not column.strip():
        return False
    if field_name == "notes.restatement_flag":
        return "".join(column.split()) in RESTATEMENT_HEADERS

    # 同比增长率的上期比较金额来自当年报表列示的上年列。
    prior = field_name.endswith("_prior_as_presented")
    expected = year - 1 if prior else year
    # 同时看原文和合并空格的列头。保留「2023 3Q」的数字边界，也能核对「20 22年度」。
    header = "".join(column.split())
    years = {
        int(y) for text in (column, header)
        for y in re.findall(r"(?<!\d)(\d{4})(?!\d)", text) if 1900 <= int(y) <= 2099
    }
    if years and years != {expected}:
        return False
    if any(word in header for word in (("本期", "本年") if prior else ("上期", "上年"))):
        return False
    if field_name.startswith("bs."):
        if "期初" in header or "年初" in header:
            return False
        rest = CLOSING_DATE.sub("", header)
    else:
        rest = YEAR_SPAN.sub("", header)
    # 列头独立于金额。完整年度或期末日期去除后，残余的数字日期（含 09.30）不应取用。
    return (
        not column_is_partial(rest)
        and not re.search(r"\d[./．／－-]\d", rest)
        and not re.search(r"\d\s+\d\s*[HhQqＨｈＱｑ]", column)
    )


class FixtureSource:
    """只读文件快照。选行不重读、重算哈希或重解 YAML。"""

    def __init__(self, path, stock_code=None, fiscal_year=None, *, allow_real=True):
        self.path = Path(path)
        self._raw = self.path.read_bytes()
        self.sha256 = hashlib.sha256(self._raw).hexdigest()
        data = load_yaml(self._raw.decode("utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("meta", {}), dict):
            raise ValueError("数据源和 meta 须为映射")
        meta = data.get("meta", {})
        self.fixture_id = str(meta.get("fixture_id") or self.path.stem)
        # 先索引所有可定位的行。即使值相同，也不能为同一个主体和年度挑出处。
        rows = data.get("rows", [])
        if not isinstance(rows, list):
            raise ValueError("数据源 rows 须为列表")
        self._rows = {}
        conflicts = set()
        for row in rows:
            key = _row_key(row)
            if key is None:
                continue
            code, year = key
            if (key in self._rows
                    or str(meta.get("stock_code", code)) != code
                    or str(meta.get("fiscal_year", year)) != str(year)):
                conflicts.add(key)
            self._rows[key] = row
        self.conflicts = frozenset(conflicts)
        self.row_keys = tuple(self._rows)

        # 目录只能降低可信度。格式检查不替代导出时对照年报原件的哈希校验。
        digest = meta.get("source_pdf_sha256")
        self.is_real = (
            allow_real and not conflicts and meta.get("kind") == "real"
            and isinstance(digest, str) and re.fullmatch("[a-fA-F0-9]{64}", digest) is not None
        )
        self.source_pdf_sha256 = digest if self.is_real else None
        self.short_name = str(meta.get("short_name") or "") if self.is_real else None
        # 简称 → 六位代码。**这是给解析用的，与 `coverage` 的显示决定刻意不同**：
        # `coverage.py` 不显示合成公司的简称（免得有人去搜一家不存在的公司），
        # 但用户自己打出「华鑫科技」时，认出来、并在页面上明确标成合成夹具，
        # 比回一句「题面里没有主体」有用得多 —— 后者正是 `h2-02` 里
        # `H2-03` 判 FAIL 的原因（`N-65`）。
        #
        # 🔴 **能解析的简称 = 我们真的有数据的公司。** 表从数据文件本身来，
        # 不另立一张公司名录 —— 另立一张，它迟早会包含我们答不了的公司，
        # 而那时拒答理由会从「没有这家公司的数据」退化成「认不出主体」。
        #: 简称 → `"real"` / `"synthetic"`。**`G4` 要用它把虚构公司标出来。**
        #:
        #: 🔴 2026-09-10 线上实测发现的一处自相矛盾：`coverage.py:106` 刻意
        #: **不显示**合成公司的简称（「免得有人去搜一家不存在的公司」），
        #: 而 `G4` 那一节把它们全列了出来，两处对同一件事的处置相反。
        #: 解法不是把 `G4` 也改成藏起来 —— 藏起来那句「认不出这家公司」
        #: 就重新变得不可证伪，`G4` 的全部作用就没了。
        #: **列出来，但标明哪几个是虚构的**：两个目的同时满足，
        #: 且与 `coverage` 的 `notice` 字段是同一条 `D-010` 纪律。
        names = {}
        ambiguous = set()
        entities = data.get("entities", [])
        entries = list(entities) if isinstance(entities, list) else []
        if not self.conflicts:
            entries.append(meta)
        for ent in entries:
            # ⚠️ 不假设它是 mapping。数据文件写歪一行（`- 华鑫科技` 而不是
            #    `- {short_name: …}`），旧写法在 `ent.get` 上抛 `AttributeError`，
            #    而这个构造发生在**每次请求**的路径上 ⇒ 一路穿出去就是 5xx。
            #    本仓的纪律是「任何输入都不许 5xx」——数据文件也是输入。
            if not isinstance(ent, dict):
                continue
            码 = ent.get("stock_code")
            # 🔴 **简称与全称都登记**（2026-09-10，独立复核抓到的 P1）。
            #    只登简称时，用户打这家公司**自己的注册全称**会被右边界拒掉：
            #    「贵州茅台酒股份有限公司」里多出来的是「酒股份有限公司」，
            #    而 `贵州茅台` 是登记的简称 ⇒ 右边界判成「另一家更长名字的公司」。
            #    **它不是另一家，全称就写在同一份数据文件的 `full_name` 里。**
            #    登记之后由 `_match_entities` 既有的「取更长的那个命中」自动压过简称，
            #    不需要新逻辑。
            for 名 in (ent.get("short_name"), _plain_full_name(ent.get("full_name"))):
                if not 名 or not re.fullmatch("[0-9]{6}", str(码)):
                    continue
                if str(名) in names and names[str(名)] != str(码):
                    ambiguous.add(str(名))
                names[str(名)] = str(码)
        self.ambiguous_names = frozenset(ambiguous)
        self._names = {name: code for name, code in names.items() if name not in ambiguous}

        # 单文件只有一行才能把页码映射到字段。布尔值不能当作页码 1。
        self._provenance = {}
        locations = data.get("provenance")
        if self.is_real and len(rows) == len(self._rows) == 1 and isinstance(locations, dict):
            _, year = self.row_keys[0]
            for field_name, where in locations.items():
                if not isinstance(field_name, str) or not isinstance(where, dict):
                    continue
                if _matches_location(field_name, where, rows[0], year):
                    self._provenance[field_name] = {
                        k: where[k] for k in ("page", "column_header", "cell_state") if k in where
                    }
        self._select(stock_code, fiscal_year)

    def _select(self, stock_code, fiscal_year):
        self.stock_code = None if stock_code is None else str(stock_code)
        self.fiscal_year = None if fiscal_year is None else int(fiscal_year)
        key = self.stock_code, self.fiscal_year
        self.conflict = key in self.conflicts
        self.found = key in self._rows and not self.conflict
        self.entity_names = dict(self._names)
        self.entity_natures = dict.fromkeys(self._names, "real" if self.is_real else "synthetic")
        self.provenance = deepcopy(self._provenance) if self.found else {}
        self.row = deepcopy(self._rows[key]) if self.found else {}
        for name, value in self.row.items():
            if isinstance(name, str) and "." in name:
                self.row[name] = _as_number(value)

    def at(self, stock_code, fiscal_year) -> "FixtureSource":
        """只共享私有快照。对外的行、名称表和页码均为独立副本。"""
        selected = copy(self)
        selected._select(stock_code, fiscal_year)
        return selected

    @property
    def batch_id(self) -> str:
        """出处标识。**说清它是合成夹具** —— 把合成数据说成真实数据比数据本身更严重。

        真实年报走另一条字面：`annual-report:` 开头，并把**年报 PDF 的指纹**摆出来。
        复核者拿这一行能做的事是「去巨潮下同一份年报，算 SHA-256，对得上」——
        那是这条证据链里唯一一处能脱离本仓库独立验证的锚点。
        """
        if self.conflict:
            return f"数据源冲突：{self.fixture_id}@{self.sha256[:12]}，{self.stock_code}/{self.fiscal_year}"
        if self.is_real:
            # 🔴 **这一行没取到时，绝不能报出这份文件的公司名与 PDF 指纹。**
            #
            # 2026-09-06 浏览器实跑撞到的真事：问「000651 2023 年的资产负债率」，
            # 证据页印出「万华化学 000651 · 2023 年年度报告（年报 PDF SHA-256
            # 87411c60…）」—— 公司名和指纹来自**这份文件**，代码与年份来自**提问**，
            # 拼在一起成了一条**伪造的出处**：我们没有这家公司，页面却给了它一份年报。
            #
            # 这比答错一个数严重得多 —— 它把「可独立核验的锚点」这个卖点变成了假的。
            if self.stock_code is not None and not self.found:
                return (
                    "annual-report:"
                    + self.fixture_id
                    + " 里没有 "
                    + self.stock_code
                    + "/"
                    + str(self.fiscal_year)
                    + " 这一行"
                )
            # 人读的那一半写在前面：**复核者要先知道这是哪一家哪一年的年报**，
            # 再看指纹。倒过来的话前 40 个字全是十六进制。
            if self.stock_code is None:
                # 还没走到「取哪一行」这一步，说清是哪一份文件就够了，不编一个行号。
                head = "annual-report:" + self.fixture_id
            else:
                who = (self.short_name + " ") if self.short_name else ""
                head = (
                    "annual-report:" + who + self.stock_code
                    + " · " + str(self.fiscal_year) + " 年年度报告"
                )
            return (
                head
                + "（年报 PDF SHA-256 " + str(self.source_pdf_sha256)[:16] + "…"
                + "；抽取结果文件 SHA-256 " + self.sha256[:16] + "…）"
            )
        head = "fixture:" + self.fixture_id + "@" + self.sha256[:12]
        if self.stock_code is None:
            # 还没走到「取哪一行」这一步。**说清是哪一份夹具就够了**，不编一个行号。
            return head
        return head + "#" + self.stock_code + "/" + str(self.fiscal_year)

    def by_field(self, path: str):
        """`evaluate_formula` 的取数入口。不在夹具里就返回 `None`（上游给 `UNAVAILABLE`）。"""
        if path not in self.row:
            return None
        raw = self.row[path]
        if raw is None:
            return _FixtureCell(RetrievalOutcome.GOT_VALUE, CellState.EMPTY_CELL, None)
        try:
            return _FixtureCell(
                RetrievalOutcome.GOT_VALUE, CellState.VALUE_PRESENT, Decimal(str(raw))
            )
        except Exception:
            # 非数值（如 `notes.business_combination_type: 无`）照原样交出去，
            # `_operand` 会判它「不是十进制数，不参与算术」—— 那是对的。
            return _FixtureCell(RetrievalOutcome.GOT_VALUE, CellState.VALUE_PRESENT, raw)


def evidence_stage(answer) -> str:
    """这条答案该按哪一档必填键来数。

    🔴 **判据是「有没有解析出指标」，不是 `gate` 的取值。**
    2026-09-04 独立复核发现：`gate="not_reached"` 此前被同时用于两件事 ——
    「指标没解析出来」与「指标解析出来了但数据源没这一行」。
    收窄只对第一件成立；第二件里 `metric_definition_version` 是**合法已知**的，
    反方向检查却会报「这一步不该有版本」⇒ 一个完全正确的 `UNAVAILABLE` 拒答
    会让 `AC-05` 这条**保证类**门变红。
    """
    return "no_metric" if getattr(answer, "metric_id", None) is None else "full"


def required_answer_evidence(stage: str) -> tuple:
    """这条答案按它**走到了哪一步**该有哪些键。

    照搬 `extractor.pipeline.required_evidence_keys` 的做法（`KIND-WIRING` §3.3）：
    `NOTE_CHECKBOX` 上 `unit` / `currency` 不适用，于是不按行值类的键表去数 ——
    否则每条 note 平白记三处缺口，`AC-05` 这条**保证类**标准会变成
    一个正确的实现永远达不到的标准。

    这里同理：题面连指标都没解析出来时（`stage="not_reached"`），
    **`metric_definition_version` 不适用** —— 没有指标，哪来的版本。

    ⚠️ **这不是「拒答就少查几项」的豁免**：那个键换成了**另一个方向**的检查 ——
    `evidence_gaps` 要求它此时必须是 `None`，填了值反而报缺口。
    检查没有变松，只是换了方向。
    """
    if stage == "no_metric":
        return tuple(k for k in REQUIRED_ANSWER_EVIDENCE if k != "metric_definition_version")
    return REQUIRED_ANSWER_EVIDENCE


def evidence_gaps(payload: dict, keys: tuple = REQUIRED_ANSWER_EVIDENCE) -> list:
    """`AC-05` 的口径：**「齐全」= 字段有真值，不是「键存在」。**

    空串、`null`、占位值（`unknown` / `n/a` / `待定` …）、恒零一律不计入齐全。
    占位值词表**直接用 `extractor.pipeline.PLACEHOLDER_TEXTS` 这个对象**，不抄一份。
    """
    gaps = []
    if "metric_definition_version" not in keys and payload.get("metric_definition_version") is not None:
        # 反方向：这一步不该有版本，有了说明它是从别处抄来的
        gaps.append("metric_definition_version：这一步不该有版本，却填了值")
    for key in keys:
        if key not in payload:
            gaps.append(key + "：键不存在")
            continue
        value = payload[key]
        if value is None:
            gaps.append(key + "：键在但取值是 null")
        elif isinstance(value, str):
            if not value.strip():
                gaps.append(key + "：空字符串")
            elif value.strip().casefold() in PLACEHOLDER_TEXTS:
                gaps.append(key + "：占位值 —— 键在、非空，但一个字的信息也没有")
        elif isinstance(value, (int, float)) and not isinstance(value, bool) and value == 0:
            gaps.append(key + "：恒零")
    return gaps


@dataclass(frozen=True)
class Answer:
    """一次问答的完整产物。**拒答与作答是同一套字段。**

    ## `inputs` 与 `registry_snapshot` 是 `D-038` 加的，不是装饰

    2026-09-06 的 H2 第一轮判定**不成立**：一致率 13.3%、无法判断 86.7%、判「对」0 题。
    13 道「无法判断」的理由全部同形 —— **页面说了系统做了什么，没说它拿什么做的**。
    复核者的原话把判据说死了：**「执行哈希能标识一次执行，不能代替计算输入。」**

    - `inputs`：这次执行**真正读到的字段取值**。算数时是公式的输入（`G1`）；
      因为某条拒答条件成立而拒答时，是**那一条**引用的字段的取值（`G2`）。
      ⚠️ `G1` 的数据此前**早就算出来了** —— `execution_hash` 里就有 ——
      但只进了哈希、从未渲染。**「算进哈希」与「给人看」是两件事。**
    - `registry_snapshot`：说「没有这个指标」时，当时语义层里到底有哪些
      指标与别名（`G3`）。没有它，`METRIC_NOT_DEFINED` 是一句不可证伪的断言。
    """

    question: str
    question_sha256: str
    metric_id: Any = None
    metric_version: Any = None
    entity: Any = None
    period: Any = None
    value: Any = None
    refusal: Any = None
    flags: list = field(default_factory=list)
    deferred_flags: list = field(default_factory=list)
    evidence: dict = field(default_factory=dict)
    gate: str = "not_reached"
    #: `D-038 G1` / `G2`：字段路径 → 这次真正读到的取值（字符串化，`None` 表示缺失）
    inputs: dict = field(default_factory=dict)
    #: 字段路径 → 年报页码、列头和原件已记录的单元格状态。
    #: 只有真实年报有；合成夹具没有 PDF，这里是空的（见 `FixtureSource.provenance`）。
    provenance: dict = field(default_factory=dict)
    #: `D-038 G3`：`{"metric_count", "names", "sha256"}`，只在「说没有这个指标」时带
    registry_snapshot: Any = None
    #: `G4`（2026-09-09，`D-038` 同一条原理的第四处）：
    #: `{"entity_count", "names", "sha256"}`，只在「说认不出这家公司」时带。
    entity_snapshot: Any = None
    #: 已触发标记 → 条件字段 → 取值与出处。独立于公式输入，不能参与数值复算。
    flag_inputs: dict = field(default_factory=dict)

    @property
    def refused(self) -> bool:
        return self.refusal is not None

    def to_dict(self) -> dict:
        return {
            "question": self.question,
            "question_sha256": self.question_sha256,
            "metric_id": self.metric_id,
            "metric_version": self.metric_version,
            "entity": self.entity,
            "period": self.period,
            "value": None if self.value is None else str(self.value),
            "refused": self.refused,
            "refusal": dict(self.refusal, detail=refusal_reason(self)) if self.refusal else None,
            "flags": list(self.flags),
            "flag_inputs": {
                name: {path: dict(item) for path, item in fields.items()}
                for name, fields in self.flag_inputs.items()
            },
            "deferred_flags": list(self.deferred_flags),
            "evidence": dict(self.evidence),
            "gate": self.gate,
            "inputs": dict(self.inputs),
            "provenance": {k: dict(v) for k, v in self.provenance.items()},
            "registry_snapshot": (
                dict(self.registry_snapshot) if self.registry_snapshot else None
            ),
            "entity_snapshot": (
                dict(self.entity_snapshot) if self.entity_snapshot else None
            ),
        }


def entity_snapshot(entity_names, entity_natures=None) -> dict:
    """当时**认得出哪些公司**（`G4`）。

    与 `registry_snapshot` 同一条原理，作用在主体这一维：
    没有它，「题面里没有认得出的公司」是一句**不可证伪**的断言 ——
    读者知道系统拒了，但不知道它到底认得出哪几家，因而没法判断拒得对不对。

    🔴 **这一处是 frozen-02 照出来的**（2026-09-09）：
    `scripts/check_h2_selfcontained.py` 在新题包上报 `H2-05 incomplete` 有缺口，
    而 frozen-01 里**没有**任何一道前缀歧义题，所以这一类页面此前从未被检到。

    `sha256` 哈希的是排好序的名字表：证明「这一页列的就是当时那份表」，
    **不**证明那份表是对的 —— 与 `registry_snapshot` 的限制完全相同。
    """
    表 = entity_names or {}
    names = sorted(str(n) for n in 表)
    nat = entity_natures or {}
    # 🔴 **认不出来源时按合成算**，与 `FixtureSource.is_real` 同一个方向：
    # 把真的标成虚构只是保守，把虚构的标成真的是 `D-010` 的红线。
    natures = {n: ("real" if nat.get(n) == "real" else "synthetic") for n in names}
    # 🔴 **家数按股票代码去重，不按名字条数。**
    #    2026-09-10 登记全称之后，一家公司在名单里占两行（简称 + 全称），
    #    页面当场印出「当时能认出 8 家公司」而实际只有 4 家 —— 一个假数字。
    #    测试没照出来，因为它们查的是「名字在不在表里」，不查这个计数。
    codes = {str(表[n]) for n in names if 表.get(n)}
    合成代码 = {str(表[n]) for n in names if 表.get(n) and natures[n] == "synthetic"}
    return {
        "entity_count": len(codes),
        "name_count": len(names),
        "names": names,
        "natures": natures,
        "synthetic_count": len(合成代码),
        # 哈希只吃名字表，**不吃 natures** —— 它是同一份表的标注，
        # 不是表本身；混进去会让「这一页列的就是当时那份表」这句话失去指称。
        "sha256": _sha256_text(json.dumps(names, ensure_ascii=False)),
    }


def registry_snapshot(registry: Registry) -> dict:
    """当时语义层里有哪些指标与别名（`D-038 G3`）。

    没有它，`METRIC_NOT_DEFINED` 是一句**不可证伪**的断言 ——
    H2 第一轮 15 题里有 6 题栽在这上面（复核者：「无法独立证明它是正确判定」）。

    `sha256` 哈希的是那份**排好序的名字表**，所以两次快照能直接比对；
    它证明的是「这一页列出的就是当时那份表」，**不**证明那份表是对的。
    """
    names = sorted(str(a) for a in registry.by_alias)
    return {
        "metric_count": len(registry.definitions),
        "names": names,
        "sha256": _sha256_text(json.dumps(names, ensure_ascii=False)),
    }


def _condition_inputs(defn: MetricDefinition, refusal, row: dict) -> dict:
    """触发了拒答的**那一条**条件引用了哪些字段、它们当时是什么值（`D-038 G2`）。

    判据是 `Refusal.condition_index` —— 定义作者写的第几条，`evaluate_refusal`
    逐条按序求值时记下来的，**不靠拿 `detail` 的措辞去反查**。

    拿不到条件（`condition_index` 为空，或越界）就返回空 ——
    **不猜是哪一条**：猜错会让读者去核一条根本没触发的条件。
    """
    index = getattr(refusal, "condition_index", None)
    if index is None or not (0 <= index < len(defn.undefined_conditions)):
        return {}
    expr = defn.undefined_conditions[index].expr
    if not expr:
        return {}
    try:
        tree = dsl.parse_condition(expr).tree
    except Exception:
        return {}
    paths = sorted({n.path for n in _walk_tree(tree) if isinstance(n, dsl.FieldRef)})
    return {p: _shown(row.get(p)) for p in paths}


def _walk_tree(node):
    """遍历已解析的条件，定位字段引用和比较节点。"""
    yield node
    for attr in ("operand", "left", "right"):
        child = getattr(node, attr, None)
        if child is not None and not isinstance(child, (str, int, float, bool)):
            yield from _walk_tree(child)


def _boolean_fields(defn: MetricDefinition, trees) -> set[str]:
    """按登记枚举及条件中实际比较的布尔字面量判定，兼容未列举真假的标记字段。"""
    paths = {
        field.id for field in defn.source_fields
        if field.enum_values and all(type(v) is bool for v in field.enum_values)
    }
    for tree in trees:
        for node in _walk_tree(tree):
            if not isinstance(node, dsl.Compare):
                continue
            for ref, lit in ((node.left, node.right), (node.right, node.left)):
                if isinstance(ref, dsl.FieldRef) and isinstance(lit, dsl.Literal) and type(lit.value) is bool:
                    paths.add(ref.path)
    return paths


def _shown(value) -> str:
    """把一个取值渲染成**复核者能对着年报核**的样子。

    🔴 三种「没有」必须分开写死，不许都显示成空白：
    `None`（这一行根本没取到）/ `0`（取到了，就是零）/ 空串。
    H2 第一轮 H2-06 与 H2-12 栽的正是这里 ——
    「只知道它触发了，不知道触发得对」。
    """
    if value is None:
        return "（缺失：数据源里没有这一行）"
    if isinstance(value, bool):
        return "是" if value else "否"
    text = str(value)
    return text if text.strip() else "（空值）"


def _refused(intent_or_q, digest, refusal, evidence: dict, gate: str,
             inputs=None, snapshot=None, entities=None) -> Answer:
    """拒答也留**同一套**字段。少记字段是最容易犯的，而拒答最需要能复核。

    ⚠️ **拒答也有 `execution_hash`。** 拒答是**正常业务结果**不是降级（`D-003`），
    因此它同样要可复现：哈希的是「做出这个判断时手里有什么」——
    题面、指标（可能没有）、拒答码、数据源。
    frozen-01 的题面自己也是这么要求的：C2 那几道拒答题的
    `required_evidence` 里逐题写着 `execution_hash`。
    """
    it = intent_or_q if isinstance(intent_or_q, Intent) else None
    evidence = dict(evidence)
    evidence["execution_hash"] = _sha256_text(
        json.dumps(
            {
                "question_sha256": it.question_sha256 if it else digest,
                "metric_id": refusal.metric_id or (it.metric_id if it else None),
                "refusal_code": refusal.code.name,
                "data_source": evidence.get("data_source"),
            },
            ensure_ascii=False, sort_keys=True,
        )
    )
    return Answer(
        question=it.question if it else str(intent_or_q),
        question_sha256=it.question_sha256 if it else digest,
        metric_id=refusal.metric_id or (it.metric_id if it else None),
        metric_version=evidence.get("metric_definition_version"),
        entity=it.entity if it else None,
        period=it.period if it else None,
        refusal=refusal.to_dict(),
        evidence=evidence,
        gate=gate,
        inputs=dict(inputs or {}),
        registry_snapshot=snapshot,
        entity_snapshot=entities,
    )


def _formula_field_refs(defn: MetricDefinition) -> tuple:
    if not defn.formula:
        return ()
    return field_refs(parse_formula(str(defn.formula)))


def answer_question(
    question: str,
    registry: Registry,
    source=None,
    ask_model=None,
    expected_version=None,
) -> Answer:
    """题面 → `Answer`。**每一步的失败都落成拒答，不抛异常**（`D-022`）。

    ⚠️ 计算只可能发生在 `gate.execute()` 里 —— 那是全仓唯一的执行入口。

    `expected_version` 是调用方**声明它要哪一版口径**；`None` = 不声明、不比对。
    声明了而定义已经不是那一版 ⇒ 拒答，不拿另一版的口径作答。
    ⚠️ **评测运行器刻意不传它**：`expected.metric_version` 是题面的标准答案，
    喂回输入就是 `target_name` 那个错误（`N-57` 记着这道门今天没有生产触发点）。
    """
    digest = _sha256_text(" ".join(str(question).split()))
    base = {
        "data_source": source.batch_id if source else None,
        "metric_definition_version": None,
        "execution_hash": None,
        # `N-64`：指标名是**查表查到的**还是**模型归一出来的**。
        # 解析没走到就留 `None` —— 「没走到」与「查表查到的」不是一回事。
        "metric_resolved_by": None,
        "matched_alias": None,
        # `N-65`：主体是题面里直接给的六位代码，还是拿简称查表查到的。
        # 与 `metric_resolved_by` 同一个理由：多走了一步，就得说出来。
        "entity_resolved_by": None,
    }

    # 简称表从**数据源自己**来。`getattr` 是因为调用方可以不给 source
    # （离线解析），那时简称解析整条不生效，拒答措辞也跟着退回旧的那一句。
    intent = parse_intent(
        question,
        registry,
        ask_model=ask_model,
        entity_names=getattr(source, "entity_names", None),
    )
    if isinstance(intent, Refusal):
        # `D-038 G3`：说「**没有这个指标**」的时候，必须一并交出当时那份指标清单 ——
        # 否则这是一句不可证伪的断言。H2 第一轮 6 道题栽在这里（`VERIFICATION.md` §F）。
        #
        # ⚠️ **只挂在 `METRIC_NOT_DEFINED` 上，不挂在 `INTENT_INCOMPLETE` 上。**
        #    后者说的是「题面缺主体/期间」，那时 94 行指标清单与结论无关，
        #    摆出来只会让复核者在 5 分钟里翻一页跟他要判的事没关系的东西。
        #    **证据要相关，不是要多**（`AC-05` 的已知盲区正是「抓不到证据不相关」）。
        snapshot = (
            registry_snapshot(registry)
            if intent.code is RefusalCode.METRIC_NOT_DEFINED
            else None
        )
        # `G4`（2026-09-09）：同一条原理作用在**主体**这一维。
        # 判据是 `Refusal.source`（`L-9` 的责任方标识），**不是拒答措辞** ——
        # 按措辞匹配正是 `EVAL_CASES` §5.3 / `L-50` 点名禁的那种判据，
        # `N-65` 改一次措辞就会让它静默失效。
        # 同样遵守「证据要相关，不是要多」：只有**简称表这一环拒的**才挂，
        # 「题面里没有期间」那类不挂。
        ents = (
            entity_snapshot(
                getattr(source, "entity_names", None),
                getattr(source, "entity_natures", None),
            )
            if intent.source == "intent:entity_table"
            else None
        )
        return _refused(
            question, digest, intent, dict(base), "not_reached",
            snapshot=snapshot, entities=ents,
        )

    # `D-003`：「这个指标名是查表查到的还是模型给的」是复核者要问的第一个问题 ——
    # `Intent` 的抬头原文就是这么写的。这条信息在 `Intent` 里躺了很久没被带进 `Answer`；
    # `N-64` 把模型接进服务之后，不带出来就等于让**唯一的非确定性组件隐身参与作答**。
    base["metric_resolved_by"] = intent.resolved_by.get("metric")
    base["matched_alias"] = intent.matched_alias
    base["entity_resolved_by"] = intent.resolved_by.get("entity")

    # 意图解析成功之后才知道取哪一行。**夹具文件只读一次**（`source.at`），
    # 所以在此之前 `data_source` 已经能说清「是哪一份夹具」—— 不留空。
    # 即使传来的是已选行的副本，也重新从快照定位，避免把其他公司或改过的数带进来。
    if source is not None and (source.stock_code is None or isinstance(source, FixtureSource)):
        names = getattr(source, "entity_names", {})
        source = source.at(intent.entity, intent.period)
        base["data_source"] = source.batch_id
        # 合表只负责找代码。文件甲登记的名字不能借文件乙同码的行核查。
        if isinstance(source, FixtureSource) and source.found and any(
            source.entity_names.get(name) != intent.entity for _, name in _mentions(intent.question, names)
        ):
            base["data_source"] = f"名称与取数来源冲突：{source.fixture_id}@{source.sha256[:12]}"
            return _refused(
                intent, digest,
                Refusal(RefusalCode.UNAVAILABLE, "公司名与所选数据源的主体标注冲突，无法核对。",
                        metric_id=intent.metric_id, source="answer:数据源冲突"),
                dict(base), "not_reached",
            )
        if isinstance(source, FixtureSource) and source.found and source.is_real:
            unknown = source_name_conflict(
                intent.question, intent.entity, source.entity_names, intent.matched_alias, registry,
            )
            if unknown:
                return _refused(
                    intent, digest,
                    Refusal(
                        RefusalCode.UNAVAILABLE,
                        f"所选年报不能确认「{unknown}」与 {intent.entity} 是同一主体。请核对公司和代码。",
                        metric_id=intent.metric_id, source="answer:主体标注",
                    ),
                    dict(base), "not_reached",
                )

    # 🔴 **走 `registry.resolve()`，不是 `definitions.get()`。**
    # 只有 `resolve()` 会跑 `validate_definition`（9 条 Requirement）并在不合规时
    # 返回 `DEFINITION_NONCONFORMANT`；`definitions.get()` 拿到的是**未经校验**的定义。
    # 2026-09-04 独立复核实测：清空 `common_pitfalls`（⇒ `R8.TOO_FEW_PITFALLS`）之后，
    # `resolve()` 判「不许被消费」，而这里照样算出了 0.3。
    # ⚠️ 仓库级 CI（`semantic_layer validate`）挡不住这件事 ——
    # 它管的是 `metrics/` 里的定义，管不到运行时拿到的那一份。
    defn = registry.resolve(intent.metric_id)
    if isinstance(defn, Refusal):
        return _refused(intent, digest, defn, dict(base), "not_reached")
    base["metric_definition_version"] = defn.version

    if getattr(source, "conflict", False):
        return _refused(
            intent, digest,
            Refusal(
                RefusalCode.UNAVAILABLE,
                f"{intent.entity} 的 {intent.period} 年数据有重复记录或与来源标注冲突，无法确认唯一出处。",
                metric_id=defn.metric_id, source="answer:数据源冲突",
            ),
            dict(base), "not_reached",
        )

    if source is None or not source.found:
        return _refused(
            intent, digest,
            Refusal(
                RefusalCode.UNAVAILABLE,
                "数据源里没有 " + str(intent.entity) + " 的 " + str(intent.period) + " 年数据",
                metric_id=defn.metric_id,
                source="answer:数据源",
            ),
            dict(base), "not_reached",
        )

    # 只有已定位且来源唯一的真实行才对应这份年报。保留原有 data_source
    # 与执行哈希的输入格式，另给核验者完整文件指纹，避免只能核对短前缀。
    if isinstance(source, FixtureSource) and source.is_real:
        base["source_pdf_sha256"] = source.source_pdf_sha256
        base["extraction_sha256"] = source.sha256

    # ── 闸门：每一棵会被求值的树都过一遍 ──────────────────────────
    # 拒答条件走 `dsl` 树；**公式里的字段引用也包成 `dsl.FieldRef` 一并过闸** ——
    # 否则「授权命名空间」与「字段已声明」这两道就只管条件不管公式，那是个洞。
    trees = [dsl.parse_condition(c.expr).tree for c in defn.undefined_conditions if c.expr]
    formula_fields = _formula_field_refs(defn)
    trees += [dsl.FieldRef(p) for p in formula_fields]
    # 🔴 **可比性标记的 trigger 也要过闸。** `active_flags()` 会 `dsl.evaluate`
    # 每一条 trigger —— 漏掉它们，闸门声称的「单调前置」在这条分支上不成立。
    # 2026-09-04 独立复核实测：同一个未声明字段，单独送闸门被拒，
    # 写进 flag trigger 就被读出来了，标记还会进人读渲染的「可比性标记」一节。
    flag_trees = [(f.name, dsl.parse_condition(f.trigger).tree) for f in defn.flags if f.trigger]
    trees += [tree for _, tree in flag_trees]

    # 🔴 **一个 `GateRequest`，装这一次会被求值的全部树。**
    #    2026-09-05 独立复核发现：此前这里逐棵送闸门，而下面送进 `execute()` 的是
    #    `trees[0]`，`run` 求的却是公式那棵 —— 闸门守的和被执行的不是同一个东西，
    #    留痕里的 `referenced_fields` 也只记了第一棵树的字段。
    #    合成一个请求之后，`execute()` 里那次无条件的 `pre_execute` 校的正是这一套。
    req = GateRequest(
        defn=defn, expected_version=expected_version, trees=tuple(trees),
        entity=intent.entity, period=intent.period, question_sha256=digest,
    )
    # ⚠️ 这一次显式过闸**不是多余的**：它必须排在 `evaluate_refusal` 之前。
    #    引用了未授权字段的条件，连「求值一下看看」都不许发生。
    blocked = pre_execute(req)
    if blocked is not None:
        return _refused(intent, digest, blocked, dict(base), "refused")

    # 字符串 "true" 不等于布尔真值，数字 1 又会与 True 比较相等。
    # 按登记的字段类型核验，避免错误地增删可比性标记。
    for field_id in sorted(_boolean_fields(defn, trees)):
        value = source.row.get(field_id)
        if value is not None and type(value) is not bool:
            return _refused(
                intent, digest,
                Refusal(RefusalCode.UNAVAILABLE, f"数据源字段 {field_id} 应为布尔值，无法确认标记。",
                        metric_id=defn.metric_id, source="answer:字段值"),
                dict(base), "passed",
            )

    # 在拒答条件拿字段与数值比较前，排除损坏的财务数字。缺失仍交给定义处理。
    for path in formula_fields:
        value = source.row.get(path)
        if value is not None and not _valid_number(value):
            return _refused(
                intent, digest,
                Refusal(RefusalCode.UNAVAILABLE, f"数据源字段 {path} 不是有效的财务数字。",
                        metric_id=defn.metric_id, source="answer:字段值"),
                dict(base), "passed",
            )

    # ── 口径层：这份定义自己声明的拒答条件 ────────────────────────
    hit = evaluate_refusal(defn, source.row)
    if isinstance(hit, Refusal):
        # `D-038 G2`：把**触发了的那一条**引用的字段连同取值一起交出去。
        # 只报「触发了」而不报「凭什么触发」，复核者只能确认它触发过，
        # 确认不了它**触发得对** —— H2 第一轮 H2-06 / H2-12 就是这么卡住的。
        return _refused(
            intent, digest, hit, dict(base), "passed",
            inputs=_condition_inputs(defn, hit, source.row),
        )

    if getattr(source, "is_real", False) and any(
        path not in source.provenance for path in formula_fields
    ):
        return _refused(
            intent, digest,
            Refusal(RefusalCode.UNAVAILABLE, "取数字段缺少有效的年报页码或列头，或列示期间、单元格状态与取值冲突，无法独立复核。",
                    metric_id=defn.metric_id, source="answer:取数出处"),
            dict(base), "passed",
        )

    # ── 计算：唯一入口，无条件先过闸门 ────────────────────────────
    tree = parse_formula(str(defn.formula))
    # **同一个 `req`** —— `execute()` 会再无条件过一遍闸门，校的就是上面那一套树。
    try:
        with localcontext() as ctx:
            ctx.traps[Underflow] = True
            record = execute(req, run=lambda _req: evaluate_formula(tree, source))
    except DecimalException:
        return _refused(
            intent, digest,
            Refusal(RefusalCode.UNEVALUABLE_CONDITION, "输入数值超出可计算范围，无法核对。",
                    metric_id=defn.metric_id, source="answer:字段值"),
            dict(base), "passed",
        )
    value = record.result
    if isinstance(value, Refusal):
        return _refused(intent, digest, value, dict(base), "passed")

    flags = active_flags(defn, source.row)
    if isinstance(flags, Refusal):
        missing = {}
        # 抽取器保留原始 DSL 诊断。真实年报的读者需要知道尚未核验的是哪项披露。
        if flags.missing_field and getattr(source, "is_real", False):
            label = short_field_names(defn).get(flags.missing_field)
            if label:
                missing[flags.missing_field] = _shown(None)
                flags = replace(
                    flags, detail=f"本系统尚未核验「{label}」，无法判断可比性标记，因此不提供计算结果。"
                )
        return _refused(intent, digest, flags, dict(base), "passed", inputs=missing)

    # `D-038 G1`：公式真正读到的那几个数。
    # 🔴 **这份东西此前就在这里**，但只被喂进了下面那个哈希，从未渲染出来。
    #    H2 第一轮 5 道计算题**全部**判「无法判断」，理由逐字是：
    #    「执行哈希能标识一次执行，不能代替计算输入」。
    #    ⇒ 现在它是 `Answer` 的字段，`render_answer` 会把它印在正文里。
    inputs = {p: _shown(source.row.get(p)) for p in sorted(formula_fields)}
    # 这几个数在年报第几页、哪一列。**不进下面那个哈希** —— 出处不改变算出来的数，
    # 而执行哈希的定义（`D-038`）是「这一次拿什么算出了什么」。
    出处 = getattr(source, "provenance", None) or {}
    provenance = {p: dict(出处[p]) for p in inputs if p in 出处}
    flag_inputs = {}
    for name, trigger in flag_trees:
        if name not in flags:
            continue
        paths = sorted({node.path for node in _walk_tree(trigger) if isinstance(node, dsl.FieldRef)})
        for path in paths:
            if getattr(source, "is_real", False) and path not in 出处:
                return _refused(
                    intent, digest,
                    Refusal(RefusalCode.UNAVAILABLE, f"无法核实可比性标记所用字段 {path} 的年报出处。",
                            metric_id=defn.metric_id, source="answer:标记出处"),
                    dict(base), "passed",
                )
            flag_inputs.setdefault(name, {})[path] = {
                "value": _shown(source.row.get(path)), **出处.get(path, {}),
            }

    evidence = dict(base)
    evidence["execution_hash"] = _sha256_text(
        json.dumps(
            {
                "metric_id": defn.metric_id,
                "metric_version": defn.version,
                "formula": " ".join(str(defn.formula).split()),
                "data_source": source.batch_id,
                "inputs": {p: str(source.row.get(p)) for p in sorted(formula_fields)},
                "value": str(value),
            },
            ensure_ascii=False, sort_keys=True,
        )
    )
    return Answer(
        question=intent.question,
        question_sha256=intent.question_sha256,
        metric_id=defn.metric_id,
        metric_version=defn.version,
        entity=intent.entity,
        period=intent.period,
        value=value,
        flags=sorted(flags),
        flag_inputs=flag_inputs,
        deferred_flags=sorted(comparison_scoped_flags(defn)),
        evidence=evidence,
        gate="passed",
        inputs=inputs,
        provenance=provenance,
    )


# --------------------------------------------------------------------------
# 人读渲染（`D-032`）
# --------------------------------------------------------------------------
#
# `AC-06` 的复核者限时 5 分钟仅凭证据链判对错 —— **他读的就是下面这个函数的输出**。
#
# 契约与 `explain` 同一套（`D-032` 及其 2026-09-04 收紧条）：
#   · 小标题用**问句**，不用字段名
#   · 中文说法在正文，**系统实际执行的那一版在末尾附录**
#   · 正文里不出现字段标识符、哈希这类东西
#   · **附录只有一个，在最末尾** —— 定义那份的附录内容并进来，不另起一段
#
# ⚠️ 排版件（`wrap` / `rule` / `render_appendix`）**从 `explain` import**，不重写。
#    两处渲染长得一样，是因为它们走同一段代码；各写一份必然漂移。

_A_ASKED = "问的是什么"
_A_ANSWER = "答案"
_A_REFUSED = "为什么不给答案"
_A_WHERE = "这个数是从哪儿来的"
#: 拒答页用另一个抬头。`h2-02` 盲审：「拒答页也顶着『这个数是从哪儿来的』，
#: 可这几页根本没有数」—— 抬头承诺了一个页面里不存在的东西。
_A_WHERE_REFUSED = "查的是哪份数据"
_A_BASIS = "用的是哪个口径"
#: `D-038 G1` —— 算数时读到的那几个数
_A_INPUTS = "这个数是拿哪几个数算出来的"
#: `D-038 G2` —— 拒答条件成立时，凭什么说它成立
_A_WHY_HIT = "凭什么说满足了这一条"
_A_FLAG_MISSING = "判断可比性还缺哪项数据"
#: `D-038 G3` —— 说「没有这个指标」时，当时有哪些
_A_REGISTRY = "我们当时有哪些指标"
#: `G4` —— 说「认不出这家公司」时，当时认得出哪些
_A_ENTITIES = "我们当时认得出哪些公司"
#: 只在**模型真的介入过**的那一页出现。见 `render_answer` 里那段注释。
_A_BY_MODEL = "这次的指标名是模型归一出来的"


def _input_lines(defn, inputs: dict, provenance: dict | None = None) -> list:
    """`字段 → 取值` 渲染成给财务读者看的一行行。

    中文名来自 `source_fields[].line_item`（定义自己写的），
    **换不动就原样留着 id，不编** —— 与 `explain._prose` 同一条规矩。

    ⚠️ 取名走 `explain.short_field_names`，**不在这里另写一份**：
    2026-09-09 之前这里有一份自己的截断逻辑，于是同比类指标的这一节
    印出两行同名不同值（`· 营业收入 0` / `· 营业收入 1500000000`），
    而本节的全部作用就是让人能重算一遍 —— 对不上字段就等于没有这一节。

    `provenance` 在场时，每一行后面带上「年报第几页、哪一列」：
    重算之前，复核者先得能在原件里**找到**这个数。
    """
    names = short_field_names(defn)
    out: list = []
    for path in sorted(inputs):
        label = names.get(path, path)
        out.extend(wrap("· " + label + "　" + str(inputs[path]), indent="    "))
        where = (provenance or {}).get(path)
        if where:
            出处 = "年报第 " + str(where["page"]) + " 页"
            if path == "notes.restatement_flag":
                出处 += "，查找「" + str(where["column_header"]) + "」列"
            elif path in {"notes.consolidation_scope_change", "notes.business_combination_type"}:
                # ScopeChangeReading.page 是章节内容的起点，各子项勾选框可能跨页。
                出处 += "起，见「合并范围的变更」，请一并检查后续页的勾选项。"
            elif where.get("column_header"):
                出处 += "「" + str(where["column_header"]) + "」列"
            out.extend(wrap(出处, indent="        "))
            if where.get("cell_state") == CellState.EMPTY_CELL.name:
                out.extend(wrap("年报列有该行，金额栏为空，本次按 0 计算。", indent="        "))
    return out


def refusal_reason(answer: Answer) -> str:
    """真实年报只导出逐项核过的字段，不能把导出缺失归因于公司。"""
    refusal = answer.refusal or {}
    if (
        refusal.get("code") == RefusalCode.UNDEFINED_CONDITION_HIT.name
        and str(answer.evidence.get("data_source") or "").startswith("annual-report:")
        and answer.inputs
        and all(v == _shown(None) for v in answer.inputs.values())
    ):
        return "本系统尚未核验所需字段，无法据此计算。缺少核验数据不说明年报里没有披露。"
    return str(refusal.get("detail") or "（没有给出理由）")


def render_answer(answer: Answer, defn=None, flag_descriptions: dict | None = None) -> str:
    """一次问答 → 一页给人读的答案。**内容全部来自 `answer` 与 `defn`，不新增。**"""
    L: list = []
    L.append(_A_ASKED)
    L.extend(wrap(answer.question))
    L.append("")

    if answer.refused:
        L.append(_A_REFUSED)
        L.extend(wrap("· " + refusal_reason(answer)))
        L.append("")
        # `D-038 G2`：拒答条件成立时，把那一条引用的字段连同取值摆出来。
        # 只说「触发了」，读者确认不了「触发得对」。
        if answer.inputs:
            if str(answer.refusal.get("source") or "").startswith("flags."):
                L.append(_A_FLAG_MISSING)
            else:
                L.append(_A_WHY_HIT)
            L.extend(_input_lines(defn, answer.inputs))
            L.append("")
    else:
        L.append(_A_ANSWER)
        L.extend(wrap(str(answer.value)))
        L.append("")
        # `D-038 G1`：算出来的数必须能被人拿这几个输入重算一遍。
        # 🔴 这一节是 H2 第一轮 5 道计算题全判「无法判断」直接换来的。
        if answer.inputs:
            L.append(_A_INPUTS)
            L.extend(_input_lines(defn, answer.inputs, answer.provenance))
            L.append("")

    # 🔴 模型介入过的那一次，**必须写在正文里**，不能只躺在附录。
    # 全系统只有 `intent` 一个位置允许 LLM 介入，而它介没介入是这一页里
    # **唯一的非确定性来源** —— 复核者有权在看见答案的同一屏看见它。
    if answer.evidence.get("metric_resolved_by") == "model":
        L.append(_A_BY_MODEL)
        L.extend(
            wrap(
                "· 题面里的说法不在别名表里，是模型把它归到了「"
                + str(answer.evidence.get("matched_alias"))
                + "」这一条别名上"
            )
        )
        L.extend(
            wrap(
                "· 模型只能从别名表里挑一条现成的，挑不中就拒答 —— "
                "它没有新造口径，没有判断口径对不对，也没有参与计算"
            )
        )
        L.extend(wrap("· 下面「用的是哪个口径」那一节，就是这条别名指向的定义"))
        L.append("")

    # 可比性标记：`D-031` —— 一个没人看得见的标记等于没有标记
    if answer.flags or answer.deferred_flags:
        L.append("可比性标记（不影响算不算得出，影响能不能跨期比）")
        for name in answer.flags:
            L.extend(wrap("· " + str((flag_descriptions or {}).get(name) or name)))
            if fields := answer.flag_inputs.get(name):
                values = {path: item["value"] for path, item in fields.items()}
                locations = {path: item for path, item in fields.items() if "page" in item}
                L.extend(_input_lines(defn, values, locations))
        for name in answer.deferred_flags:
            L.extend(
                wrap("· " + str((flag_descriptions or {}).get(name) or name) + "（要有比较期才判得了）")
            )
        L.append("")

    L.append(_A_WHERE_REFUSED if answer.refused else _A_WHERE)
    src = answer.evidence.get("data_source")
    if src and str(src).startswith("fixture:"):
        # 说清它是**合成夹具** —— 把合成数据说成真实数据，比数据本身更严重（`D-010`）
        L.extend(wrap("· 合成夹具（虚构公司与数值），不是任何真实公司的年报"))
    elif src and str(src).startswith("annual-report:"):
        # 真实年报：**把可独立核验的那个锚点摆出来**。复核者不必信任本仓库 ——
        # 去巨潮下同一份年报算 SHA-256，对得上就说明读的是同一份文件。
        L.extend(wrap("· 巨潮资讯网年报原文（公开数据）"))
        L.extend(wrap("· " + str(src)[len("annual-report:"):]))
        L.extend(
            wrap(
                "· ⚠️ 只导出了「人工逐字段核对过」的字段；没核对过的字段不在这份数据里，"
                "问到它们会得到「没有这个数」而不是一个数"
            )
        )
    elif src:
        L.extend(wrap("· " + str(src)))
    else:
        L.extend(wrap("· （这一步还没走到数据源）"))
    if answer.entity and answer.period:
        if (answer.refusal or {}).get("source") in {"answer:数据源", "answer:数据源冲突"}:
            L.extend(wrap(f"· 查询了 {answer.entity} 的 {answer.period} 年数据，未取得唯一匹配行"))
        else:
            L.extend(wrap("· 取的是 " + str(answer.entity) + " 的 " + str(answer.period) + " 年那一行"))
    # 主体是查表查到的时候要说 —— 读者得能核「它认成的是不是我问的那家」。
    # 题面里直接写了六位代码时不印：那一步没有任何可核的东西。
    ent_by = str(answer.evidence.get("entity_resolved_by") or "")
    if ent_by.startswith("公司简称"):
        L.extend(wrap("· 主体不是题面里直接给的代码，是拿" + ent_by + "查表查到的"))
    if answer.metric_version is not None:
        L.extend(wrap("· 口径定义版本 " + str(answer.metric_version)))
    L.append("")

    if defn is not None:
        L.append(_A_BASIS)
        L.append("")
        # 🔴 口径一节**内嵌 `render_explanation` 的正文，逐字一致**（`D-032`）。
        #    关掉它自带的附录 —— 附录只能有一个，在最末尾。
        L.append(render_explanation(defn, flag_descriptions, with_appendix=False))

    # `D-038 G3`：说「没有这个指标」时，把当时那份清单摆出来。
    # 不摆，`METRIC_NOT_DEFINED` 就是一句不可证伪的断言。
    snap = answer.registry_snapshot
    if snap:
        names = [str(n) for n in (snap.get("names") or [])]
        # 正文只列**中文叫法** —— 复核者要核的是「我说的那个词在不在里面」，
        # 而他脑子里那个词是中文。英文标识符是同一批东西的另一种写法，
        # 放附录（`D-032`：中文在正文，标识符在附录）。
        cjk = [n for n in names if any(ord(c) > 0x2E80 for c in n)]
        L.append(_A_REGISTRY)
        L.extend(
            wrap(
                "· 当时语义层里有 " + str(snap.get("metric_count")) + " 个指标定义，"
                "连同别名共 " + str(len(names)) + " 个可用的叫法，其中中文说法 "
                + str(len(cjk)) + " 个，全列在下面 ——"
                "可以直接核「你问的那个到底在不在里面」。"
                "英文标识符那一份在末尾附录。",
                indent="    ",
            )
        )
        for name in cjk:
            L.extend(wrap("· " + name, indent="      "))
        L.append("")

    ents = answer.entity_snapshot
    if ents:
        # `G4`：说「认不出这家公司」时，把当时认得出的那几家摆出来。
        # 没有这一节，那句话读者无法证伪 —— 与 `G3` 是同一条理由。
        L.append(_A_ENTITIES)
        L.extend(
            wrap(
                "· 当时能认出 " + str(ents.get("entity_count")) + " 家公司，"
                # 一家公司可能有多种叫法（简称与全称都登记），**两个数分开报** ——
                # 只报名字条数会让页面声称公司比实际多一倍。
                + (
                    "共 " + str(ents.get("name_count")) + " 种叫法，"
                    if ents.get("name_count") != ents.get("entity_count")
                    else ""
                )
                + "全列在下面 —— 可以直接核「我问的那家在不在里面」。"
                "不在里面时，给六位股票代码同样能问。"
                # ⚠️ 纯文本页面，**不要用 `**` 加重**：这一页别处都经 `_plain`
                #    剥掉了标记，这里留着会原样印出来。
                + (
                    "其中 " + str(ents.get("synthetic_count")) + " 家是虚构公司"
                    "（合成夹具，不是任何真实公司的年报），逐个标在名字后面。"
                    if ents.get("synthetic_count")
                    else ""
                ),
                indent="    ",
            )
        )
        natures = ents.get("natures") or {}
        for name in [str(n) for n in (ents.get("names") or [])]:
            # 🔴 虚构公司必须当场标出来。`coverage` 那一侧的做法是**整个不显示**
            # （免得有人去搜一家不存在的公司），但这一节藏不得 ——
            # 藏了「认不出这家公司」就重新变成不可证伪的断言。
            # ⇒ 列出来 + 标明，两个目的同时满足（`D-010` 同一条纪律）。
            尾 = "" if natures.get(name) == "real" else "　（虚构公司，合成夹具）"
            L.extend(wrap("· " + name + 尾, indent="      "))
        L.append("")

    blocks: list = []
    if defn is not None:
        blocks.extend(appendix_blocks(defn, flag_descriptions))
    if answer.inputs:
        # 正文给的是中文行项目名，附录给字段标识符 —— 同一条 `D-032` 规矩。
        blocks.append(
            ("这次读到的字段取值", [(k, str(v)) for k, v in sorted(answer.inputs.items())])
        )
    if snap:
        # 附录只补**正文没有的那一半**（英文标识符），不把中文再印一遍。
        #
        # ⚠️ 原来这里印的是**完整**清单。`h2-02` 的盲审三个人**全都**提到了它：
        #    「为了说明『你问的不在库里』，它把同一份清单印了两遍……几百行下来
        #    真正的信息只有一句『没有这个指标』」「翻起来很累」「一页翻下去几乎全是重复」。
        #    ⇒ 一份没人愿意读完的证据，与没有证据的差别在缩小。
        #
        # 🔴 **指纹仍然覆盖完整清单**，所以它要靠「正文的中文 + 附录的英文」
        #    两半合起来才复算得出 —— 这一点必须写在页面上，否则读者会以为
        #    附录这一段自己就能对上指纹。
        names = [str(n) for n in (snap.get("names") or [])]
        非中文 = [n for n in names if not any(ord(c) > 0x2E80 for c in n)]
        pairs = [
            ("这份清单的指纹", str(snap.get("sha256"))),
            ("指纹覆盖的范围", "正文列的中文说法 + 下面这些标识符，共 " + str(len(names)) + " 个"),
        ]
        pairs += [("英文标识符", n) for n in 非中文]
        blocks.append(("指标清单快照（中文那半在正文里，不重复印）", pairs))
    blocks.append(("这次执行", _execution_pairs(answer)))
    L.extend(render_appendix(blocks))
    return "\n".join(L)


def _execution_pairs(answer: Answer) -> list:
    """附录里属于**这一次执行**的成对内容：左边中文说法，右边核对用的原值。"""
    ev = answer.evidence
    pairs = [
        ("这次提问的指纹", str(answer.question_sha256)),
        ("数据源", str(ev.get("data_source"))),
        ("口径定义版本", str(ev.get("metric_definition_version"))),
        ("这次执行的指纹", str(ev.get("execution_hash"))),
        # **每一页都印**，不只印模型介入的那些页 —— 否则「这一页没有这行」
        # 就成了唯一的信号，而缺一行是最容易被读漏的那种信号。
        ("指标名怎么定下来的", str(ev.get("metric_resolved_by"))),
        ("命中的别名", str(ev.get("matched_alias"))),
        ("主体怎么定下来的", str(ev.get("entity_resolved_by"))),
    ]
    if ev.get("source_pdf_sha256") and ev.get("extraction_sha256"):
        pairs.extend([
            ("年报 PDF 完整指纹（SHA-256）", ev["source_pdf_sha256"]),
            ("抽取结果文件完整指纹（SHA-256）", ev["extraction_sha256"]),
        ])
    if answer.refused and answer.refusal:
        pairs.append(("拒答理由码", str(answer.refusal.get("code"))))
        if source := answer.refusal.get("source"):
            pairs.append(("拒答依据标识", str(source)))
    if answer.value is not None:
        pairs.append(("算出来的数", str(answer.value)))
    return pairs
