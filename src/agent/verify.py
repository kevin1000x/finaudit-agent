"""一段财报分析结论 → 一份逐条判定的核查报告（`D-041`）。

🔴 **这一层不算数，也不判口径。** 算数在 `gate.execute()`，口径在 `metrics/`。
本模块只做三件事：**把一段话切成声明、把每条声明交给 `answer_question`、
把回来的东西判成五态之一**。它一个新指标都不产生，一个数都不算。

## 为什么是这个形态

核查是问答的**超集**：要核「净利率 50.6%」，系统必须先把净利率算出来
⇒ 问答能力就在核查里面，区别只在用户带没带那个数。所以**没有模式开关**，
`read_input()` 自己判，判据是 `D-041` 写死的那一条：

> 题面里有没有一个**没被 `_PERIOD` 或 `_ENTITY` 消耗掉的数值**。

## 五态是封闭集

`Verdict` 只有五个成员，**不许出现第六种**（`D-041` §3）。
`NOT_COVERED` 与 `NOT_CHECKABLE` 是**成功的判定**，不是失败 ——
「核不了」是正当输出，这正是深度换广度在新形态下反过来成为优势的地方。

## 判错了不藏

报告第一行写「我把这段话读成什么」，与证据页印 `metric_resolved_by` /
`matched_alias` 是同一个做法（`D-032`）。**读者要能一眼看出它理解错了**，
而不是拿到一个莫名其妙的结果。承接上下文（主体/期间承自前一句）同样印出来。

## `D-010` 的边界就是这个模块的签名

`read_input()` 只吃**一个 `str`**。不接受文件、不接受结构化载荷、不落盘。
用户粘进来的数字是**被判定的对象**，任何时候都不当事实用 ——
`answer_question` 拿到的永远只有「主体 / 期间 / 指标」，那个数只进比较，不进取数。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation, localcontext
from enum import Enum

from semantic_layer.explain import wrap

from .answer import Answer, answer_question, refusal_reason, render_answer
from .periods import mask_annual_dates
from .qualifiers import (
    PERIOD_WORDS, annotation_parts, heading_basis, is_basis_note, is_display_note, period_marker, separate_scope, source_name_conflict,
)
from .quantities import (
    AMOUNT, AMOUNT_METRICS, HEADING_UNIT, RATIOS, SCALE, SIGNS, UNCLEAR_SIGNS, UNIT_PATTERN,
    ColumnLabels, UnitHeading, amount_labels, comparison_text, compound_amount, compound_ratio, foreign_currency,
    join_currency_lines, normalize_unit, ratio_labels, ratio_prefix,
)
from .intent import (
    _AMBIGUOUS_PREFIX,
    _AMBIGUOUS_SUFFIX,
    _BOUNDARY_CHARS,
    _ENTITY,
    _PERIOD,
    _is_ideograph,
    _match_alias,
    _match_entities,
    _mentions,
    quantity_tail,
    entity_codes,
    explicit_entities,
    sub_annual_period,
)

__all__ = [
    "Verdict",
    "ReadAs",
    "Claim",
    "StatedValue",
    "VerifyReport",
    "numbers_in",
    "read_input",
    "split_segments",
    "stated_value",
    "render_report",
]


class Verdict(Enum):
    """一条声明的判定。**封闭集，五个，不许加第六个**（`D-041` §3）。

    加第六个之前先读 `D-041`：那条决策把「五态是封闭集」写进了决策本身，
    而不是写成一句注释 —— 因为「再加一态」永远看起来很划算。
    """

    CONSISTENT = "可核，且与本系统算出的数一致"
    INCONSISTENT = "可核，但与本系统算出的数不一致"
    AMBIGUOUS_BASIS = "口径未声明 —— 本系统按某一个口径解释了它，换一个口径是另一个数"
    # ⚠️ 措辞刻意宽。独立复核（2026-09-11）指出：`INTENT_INCOMPLETE`
    #    （多主体 / 多期间 / 认不出公司）也落在这一格，于是报告会对一条
    #    **在覆盖面里**的声明印「不在覆盖范围内」—— 那句话是假的，
    #    而覆盖面窄正是这个产品对外的核心说法。
    #    不加第六态（`D-041` §3 写死），改成两者都容得下，由 `reason` 承担区分。
    NOT_COVERED = "核不了：数据或指标不在覆盖范围内，或这句话我没解析出主体与期间"
    NOT_CHECKABLE = "不是可核声明"


class ReadAs(Enum):
    """系统把整段输入读成了什么。**印在报告第一行**（`D-041` §2）。"""

    QUESTION = "一个提问"
    STATEMENT = "待核声明"


#: 断句。**顿号不切** —— 「营业收入、净利润都增长了」是一条声明的两个主语，
#: 切开会造出两条谁都不完整的碎片。
#: ⚠️ 这张表列的是**标点**，不是词。本仓的纪律是不靠编词表做语义判断
#: （见 `intent.py` 抬头），标点不在那条禁令里：它是书写约定，不是语义猜测。
#:
#: 🔴 **夹在两个数字之间的半角逗号是千分位，不是断句**（`N-89`，2026-10-31）。
#: 原来的 `[…，,]+` 把 `1,764.7491 亿元` 切成两段，于是：
#:
#: | 切出来的 | 判定 |
#: |---|---|
#: | `600519 2023 年营运资金 1` | 拿 `1` 去核营运资金 ⇒ **理直气壮的「不一致」** |
#: | `764.7491 亿元` | 没有指标名 ⇒ 核不了 |
#:
#: 用户写的那句话是对的，报告说它不一致 —— 正是本仓反复点名的那种
#: 「看起来完全正常的错判定」。`_NUMBER` 为千分位专门写了一条
#: 「逗号分组要在小数点之前一并吃掉」，而**那条在生产路径上从来没被走到过**：
#: 切分排在它前面，带千分位的数活不到那一步。注释与事实对不上。
#:
#: ⇒ 判据仍然只看标点：半角逗号**两侧都是数字**时不是断句符。
#: 全角「，」仅在下方的严格三位分组中转成半角，其余位置照常断句。
#: ⚠️ 顺带把另一处同形的坑也堵了：`分别是 1,2` 原先会被切成两段、
#: 两个数各自被判一次 —— 而 `numbers_in()` 抬头写死了「一句话里剩下两个数时
#: 不挑一个」。不切之后它们落在同一段，由 `extra` 兜成 `NOT_COVERED`。
_SPLIT = re.compile(r"[（(）)]|(?:[。；;！？?\n，]|!(?!\s*=)|(?<!\d),|,(?!\d))+")

# PDF 会在千分位两侧插入空格或换行。只连接数字，不吞下一家公司的代码或年份。
# 不规则分组留给 _NUMBER 拆成多个数，避免只拿逗号前的部分参与比较。
_SPACED_COMMA = re.compile(
    r"(?<!\d{4})(?<=\d)[ \n]*，[ \n]*(?=\d{3}(?!\d))"
    r"|"
    r"(?<!\d{6})(?<=\d)[ \n]*,[ \n]*(?!(?:19|20)\d{2}\s*年|\d{6}(?!\d))(?=\d)"
)

#: 数值。**逗号分组**（`1,477`）要在小数点之前一并吃掉，
#: 否则 `1,477.5` 会被切成 `1` 与 `477.5` 两个数 —— 两个都是假的。
_NUMBER = re.compile(
    r"(?<![\d.．])((?:[" + SIGNS + r"]\s*)?(?:(?:\d{1,3}(?:,\d{3})+(?!\d)|\d+)(?:[.．]\d+)?|[.．]\d+))"
    r"\s*(" + UNIT_PATTERN + ")?", re.IGNORECASE,
)
# 只在 Decimal 入参里换字形，证据里的原文不变。
_NUMERIC_TRANSLATION = str.maketrans({
    "−": "-", "－": "-", "﹣": "-", "负": "-", "＋": "+", "﹢": "+", "．": ".",
    ",": "", " ": "", "\t": "", "\n": "", "\r": "",
})
#: 🔴 **正负不明，不猜**（`N-103`）。数紧跟在 `UNCLEAR_SIGNS` 里的字符之后时不取它：
#: 已经吃进一个符号、前面还有一个（「负-50.6%」）；破折号（「–50.6%」可能是
#: 负号，也可能是破折号）；± / ∓；会计括号（「(50.6%)」在报表里常表示负数）。
#: 原先这些字符被跳过，数按正数去比 ——「归母净利率 –50.6%」判成「一致」，
#: 正是本仓反复点名的那种看起来完全正常的错判定。写在「百分之」这类比例词前的，
#: 由 `ratio_prefix` 用同一份字符判（`N-104`），见 `_as_stated`。
_UNCLEAR_SIGN = re.compile(r"[" + UNCLEAR_SIGNS + r"]\s*$")
# 「等值」与 `_NON_EQUALITY` 的拒判同一类说法（`test_claim_safety` 钉着括号这一格）。
_UNCLEAR_SIGN_REASON = (
    "数值前的符号或括号使正负不明确，这不是一个能直接比较的等值声明。"
    "请确认后用一个 + 或 - 标明正负，再核查。"
)
# 仅作拒判。当前五态中的一致与不一致比较的是单个等值声明。
_NON_EQUALITY = re.compile(
    r"[<>＜＞≥≤≠≧≦]|!\s*=|超过|超出|高于|低于|多于|少于|大于|小于|至少|至多|"
    r"不及|不足|不到|不满|不超|不等于|不为|不是|并非|未达|以上|以下|以内|以外|"
    r"高出|低过|[较比](?:同行业?|行业|同业|预算|预期)(?:平均)?(?:水平|值)?[高低多少]|"
    r"[上下]限|[%％‰]多|(?:超|破|不止|最[多少]|接近|逼近)(?=[" + SIGNS + r"]?[\d.．])|"
    r"突破|逾|[（(]\s*[" + SIGNS + r"]?\s*[\d.．]|[\d%％‰元万亿天]\s*(?:至|到|[~～])"
)


def _compatible_unit(metric_id: str, unit: str | None) -> bool:
    if unit is None:
        return True
    if metric_id in AMOUNT_METRICS:
        return unit in AMOUNT
    if metric_id.endswith("_turnover_days"):
        return unit == "天"
    if unit == "次":
        return metric_id == "total_asset_turnover"
    return unit in RATIOS


#: 🔴 **这两个单位说的是「差」，不是「水平」。**
#: 「同比提升 1.2 个百分点」断言的是两年净利率之**差**，而本系统这一层
#: 只算得出**某一年的水平值** —— 拿 0.012 去跟某一年的净利率比，
#: 是一个看起来完全正常的错判定。⇒ 一律 `NOT_COVERED`，并说清为什么。
_DELTA_UNITS = frozenset({"个百分点", "百分点"})

#: 表示「这是一个变动」的说法。**单位挡不住这一类**：
#: 「资产负债率同比下降 3.5%」写的是 `%`，而它说的仍然是一个**差**，
#: 拿 0.035 去跟 0.1798 比会判出一个理直气壮的「不一致」——
#: 而用户那句话可能完全正确。2026-09-11 实测出来的。
#:
#: ⚠️ **这确实是一张词表，而本仓的纪律是「不靠编词表做语义判断」**
#: （`intent.py` 抬头）。为什么这里不违反那一条：
#:
#: | | 那条禁令针对的 | 这一张 |
#: |---|---|---|
#: | 用途 | 判**这个说法是哪个指标** | 判**这句话该不该拒** |
#: | 命中的后果 | 产出一个**答案** | 产出一次**拒答** |
#: | 漏判的后果 | 答错 | 退回原路径，仍要过其余各道 |
#:
#: **它只会让系统少答，不会让系统多答。** 同一条不对称在 `intent.py` 的
#: `_BOUNDARY_CHARS` 上已经用过一次：那也是一张人列的字表，也只用于拒答方向。
#:
#: 🔴 **例外见 `_says_change()`**：词命中在**指标名自己里面**时不算 ——
#: 「营业收入同比增长率 18%」里的「同比」「增长」是那个指标的名字，不是一个变动修饰。
_DELTA_WORDS = (
    "同比",
    "环比",
    "增长",
    "下降",
    "提升",
    "提高",
    "上升",
    "回落",
    "增加",
    "减少",
    "改善",
    "恶化",
    "下滑",
    "下跌",
    "上涨",
    "降至",
    "增至",
)

# 「合并范围变动后」没有在声明变动数。「变动」等仅在直接修饰数值时生效。
# 这些词不加入 _DELTA_WORDS，后者还用于判断能否沿用前一句主体。
_CHANGE_AT_VALUE = re.compile(
    r"(?<![无未])(?:变[动化](?:幅度|率|额|量)?|[涨跌增降]幅|增速|回升|[上下][行调]|"
    r"收窄|扩大|缩小|增减|增厚|扩张|[涨跌升降增减])"
    r"(?=(?:[（(]?[%％‰])?[）)]?(?:为|是|达|了|[:：=])?(?:约为?)?[" + SIGNS + r"]?[\d.．])"
)


@dataclass(frozen=True)
class StatedValue:
    """用户在这句话里写下的那个数。**它是被判定的对象，永远不是取数输入。**"""

    text: str
    unit: str | None
    value: Decimal
    #: 半个末位。「50.6%」说的是 50.55%–50.65%，**声明的精度自己定义了容差**，
    #: 不由本模块拍一个 `1e-6`。拍一个数会让「写两位小数」与「写六位小数」
    #: 承担同样的举证责任，那不对。
    tolerance: Decimal

    @property
    def is_delta(self) -> bool:
        return self.unit in _DELTA_UNITS


@dataclass(frozen=True)
class Claim:
    """一条声明，以及它的判定。"""

    text: str
    verdict: Verdict
    #: 交给 `answer_question` 的那句话。与 `text` 不同时说明**承接了上下文**，
    #: 而那件事必须印出来（`D-041` §2）。
    asked: str | None = None
    stated: StatedValue | None = None
    answer: Answer | None = None
    #: 一句给人读的理由。**不是把 `verdict` 翻译一遍**，是这一条**为什么**是这个判定。
    reason: str = ""
    #: 承接来的上下文（主体 / 期间）。`None` 表示这一条自己就写全了。
    inherited: str | None = None

    def to_dict(self) -> dict:
        return {
            "text": self.text,
            "verdict": self.verdict.name,
            "verdict_meaning": self.verdict.value,
            "asked": self.asked,
            "stated_value": None if self.stated is None else str(self.stated.value),
            "stated_text": None if self.stated is None else self.stated.text,
            "stated_tolerance": None if self.stated is None else str(self.stated.tolerance),
            "reason": self.reason,
            "inherited": self.inherited,
            "answer": None if self.answer is None else self.answer.to_dict(),
        }


@dataclass(frozen=True)
class VerifyReport:
    """一次核查的完整产物。"""

    text: str
    read_as: ReadAs
    claims: list = field(default_factory=list)
    #: `read_as is QUESTION` 时，这就是今天那条问答路径的产物，一字未改。
    answer: Answer | None = None

    def to_dict(self) -> dict:
        return {
            "text": self.text,
            "read_as": self.read_as.name,
            "claims": [c.to_dict() for c in self.claims],
            "counts": self.counts(),
            "answer": None if self.answer is None else self.answer.to_dict(),
        }

    def counts(self) -> dict:
        """五态各几条。**五个键恒在**，为零也写出来 ——
        缺键与零在读的人眼里不是一回事。"""
        got = {v.name: 0 for v in Verdict}
        for c in self.claims:
            got[c.verdict.name] += 1
        return got


def _mask(text: str, registry=None) -> str:
    """只遮掉意图解析认定的代码与年份，等宽替换以保留原文位置。"""
    # 不使用空格，符号和单位的可选间距不能跨越代码或年份。
    chars = list(mask_annual_dates(text))
    for match in entity_codes(text, registry):
        chars[match.start():match.end()] = "▧" * len(match.group())
    return _PERIOD.sub(lambda m: "▧" * len(m.group()), "".join(chars))


def numbers_in(text: str, registry=None) -> list:
    """这句话里**所有**用户写下的数（先遮掉主体与期间）。

    🔴 **不是只找第一个。** 一句话里剩下两个数时，「要核的是哪一个」没有答案：

        「600519 2023 年流动比率在 4.5~5.0 之间。」

    只取第一个会拿 4.5 去比，而真值 4.6239 **落在这个区间里** ——
    用户那句话是对的，系统却理直气壮地判「不一致」。
    2026-09-11 实测出来的，是本仓最典型的那种「看起来完全正常的错判定」。

    ⇒ 交出**全部**，由 `_judge()` 在多于一个时拒答。
    """
    masked = _mask(text, registry)
    return [m for m in _NUMBER.finditer(masked)]


def _as_stated(m, *, unit_override=None, prefix_sign="", original=None):
    if _UNCLEAR_SIGN.search(m.string, 0, m.start()):
        return None
    # 比例词前正负不明的同样不取（`N-104`）：「–百分之50.6」「（百分之50.6）」，
    # 以及比例词前后各有一个符号的「负百分之-50.6」。
    prefix = ratio_prefix(m.string, m.start())
    if prefix and (prefix.unclear or (prefix.sign and m.group(1)[0] in SIGNS)):
        return None
    raw = m.group(1)
    unit = unit_override or (normalize_unit(m.group(2)) if m.group(2) else None)
    try:
        base = Decimal((prefix_sign + raw).translate(_NUMERIC_TRANSLATION))
    except InvalidOperation:  # pragma: no cover - 正则已经保证它是个数
        return None
    # 不支持的单位在判定之前拒绝，不将未换算的数拿去比较。
    scale = SCALE.get(unit, Decimal(1))
    # 末位所在的十进制位：`Decimal("50.6").as_tuple().exponent` 是 -1。
    ulp = Decimal(10) ** base.as_tuple().exponent
    # Decimal 的默认 28 位精度可能把末位差异抹去。倍率都是 10 的整数次幂。
    with localcontext() as ctx:
        ctx.prec = max(ctx.prec, len(raw) + 10)
        return StatedValue(
            text=original or m.group(0).strip(),
            unit=unit,
            value=base * scale,
            tolerance=ulp * scale / 2,
        )


def _apply_units(stated, number, seg, qualified, heading: UnitHeading, metric_id: str):
    """单位只影响声明及其容差。交给取数层的指标、字段和年度均已确定。"""
    monetary = metric_id in AMOUNT_METRICS
    labels = amount_labels(seg)
    ratios = ratio_labels(seg)
    inherited = ()
    if monetary:
        labels += heading.units
        denomination = heading.currency or ("人民币" if heading.yuan and not heading.units else None)
        inherited = tuple(u for u in (denomination, *heading.units) if u)
    elif _compatible_unit(metric_id, "%"):
        ratios += heading.ratios
        inherited = heading.ratios

    if compound_ratio(seg) or (monetary and (heading.unsupported_amount or compound_amount(seg))):
        return stated, True, inherited
    if heading.unsupported_ratio and _compatible_unit(metric_id, "%"):
        return stated, True, inherited

    prefix = ratio_prefix(qualified, number.start())
    if prefix:
        # 「百分之91.96%」重复声明倍率。「负百分之-91.96」这类正负不明的，`_as_stated` 已挡在前面（`N-104`）。
        if prefix.conflict or stated.unit:
            return stated, True, inherited
        ratios += (prefix.symbol,)

    if labels and ratios:
        return stated, True, inherited
    if labels:
        units = labels + ((stated.unit,) if stated.unit not in (None, "人民币") else ())
        conflict = not monetary or len({AMOUNT.get(unit) for unit in units}) != 1
        if not conflict and stated.unit in (None, "人民币"):
            stated = _as_stated(number, unit_override=labels[0])
        return stated, conflict, inherited
    if ratios:
        units = ratios + ((stated.unit,) if stated.unit else ())
        conflict = (
            not _compatible_unit(metric_id, "%") or any(unit not in RATIOS for unit in units)
            or len({RATIOS[unit] for unit in units}) != 1
        )
        if not conflict and stated.unit is None:
            stated = _as_stated(
                number, unit_override=ratios[0], prefix_sign=prefix.sign if prefix else "",
                original=qualified[prefix.start:number.end()].strip() if prefix else None,
            )
        return stated, conflict, inherited
    return stated, False, inherited


def stated_value(text: str):
    """这句话里**第一个**用户写下的数，没有或正负不明就返回 `None`。

    只用来回答「这句话里有没有一个待核的数」（`D-041` §1 的读法判据）。
    **要判定一条声明时不要用它**，用 `numbers_in()` —— 见那个函数的抬头，
    只看第一个数会在区间断言上判出一个理直气壮的错结论。
    """
    got = numbers_in(text)
    return _as_stated(got[0]) if got else None


def _says_change(seg: str, alias) -> str | None:
    """这句话是不是在说一个**变动**而不是一个水平值。返回命中的那个词。

    判据不是「句子里有没有那个词」，是**那个词在不在指标名之外** ——
    「营业收入同比增长率 18%」里的「同比」「增长」是那个指标自己的名字，
    把它读成变动就把一个本来能核的声明拒掉了。
    ⇒ 先把命中的别名从句子里挖掉，再看剩下的部分。
    """
    剩下 = comparison_text(seg)
    if alias:
        剩下 = 剩下.replace("".join(str(alias).split()), "")
    for 词 in _DELTA_WORDS:
        if 词 in 剩下:
            return 词
    match = _CHANGE_AT_VALUE.search(剩下)
    return match.group() if match else None


# PDF 换行可能恰好落在数与单位、范围或比较限定词之间。
_CONTINUATION = re.compile(
    r"(?<=\d)\n(?=" + HEADING_UNIT + r")"
    r"|(?<=[\d%％‰‱成元万亿天倍次币])\n(?=[~～至到]\s*(?:[百千万]分之)?[" + SIGNS + r"\d.])"
    r"|(?<=[~～至到])\n(?=(?:[百千万]分之)?[" + SIGNS + r"\d.])",
    re.IGNORECASE,
)
# 断行可在连接词任意一侧。下一行以代码或年份开头时，短横线可能是列表符号。
_WRAPPED_RANGE = re.compile(
    r"(?<=[\d%％‰‱成元万亿天倍次币])\s*(?:以\s*(?=[上下内外])|"
    r"(?:[-－−–—]{1,2}|[和与])\s*(?=(?:[百千万]分之)?(?:[" + SIGNS + r"] ?)?"
    r"(?!(?:19|20|１９|２０)\d{2} ?(?:年|[QＱ] ?[1-4１-４]|[HＨ] ?[12１２]|"
    r"(?:[-－./．／] ?\d{1,2} ?){2}(?!\d)))"
    # 600309.SH 是代码。点后接数字才是小数，明示单位的六位数或八位数仍作区间端点。
    r"(?!(?:\d{6}|(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01]))"
    r"(?!\d|[.．]\d|\s*" + HEADING_UNIT + r"))[\d.．]))",
    re.IGNORECASE,
)


def _normalize_lines(text: str) -> str:
    # 复制多段文档时各段可能各带一个 BOM。视作空白，不能把两侧数字拼成一个数。
    text = text.replace("\ufeff", " ")
    return "\n".join(" ".join(line.split()) for line in text.splitlines() if line.strip())


def split_segments(text: str) -> list:
    """一段话 → 若干条候选声明。**只按标点切，不按语义切。**

    按语义切要么靠模型（那就把口径权威交给了模型），要么靠词表
    （那是 `intent.py` 抬头点名的错方向）。⇒ 只切标点，切多了由
    `NOT_CHECKABLE` 兜住 —— 多出一条「不是可核声明」是**正当输出**，
    不是缺陷。
    """
    text = join_currency_lines(_normalize_lines(text))
    text = _SPACED_COMMA.sub(",", text)
    text = _CONTINUATION.sub(" ", text)
    text = _WRAPPED_RANGE.sub(lambda m: m[0].replace("\n", " "), text)
    # 括号中的逗号或换行不能拆掉声明的口径说明。按深度处理嵌套，保留原文。
    segments = []
    start = depth = 0
    for mark in _SPLIT.finditer(text):
        if mark.group() in "（(":
            depth += 1
        elif mark.group() in "）)":
            depth = max(0, depth - 1)
        elif not depth:
            if segment := text[start:mark.start()].strip():
                segments.append(segment)
            start = mark.end()
    if tail := text[start:].strip():
        segments.append(tail)
    return segments


#: 一次请求最多核几条。**这不是礼貌边界，是一道真的闸门。**
#:
#: 独立复核（2026-09-11）实测：8000 字节的输入切出 **533 段**，
#: 每一段带数的都要**完整走一遍取数 + 求值**，接上模型时还是 533 次模型调用 ——
#: 而 `service/model.py` 的超时是 8 秒，533 × 8s ≈ 71 分钟，
#: 卡在**一条同步请求**上，而 `serve()` 是单线程的。
#:
#: `model.py` 抬头拒用 `eval/llm_client.py` 的理由逐字是
#: 「放到一条同步请求路径上，意味着一次请求最长可以卡五分钟」——
#: 扇出把那件事放大了两个量级，所以这里必须有一个数。
#:
#: 超出的段落判 `NOT_COVERED` 并**说清楚是被这条闸门拦的**，不静默截断。
MAX_CHECKABLE_CLAIMS = 24

#: 「这一句里认出的东西不止一个，或者它踩了边界」。**不是 `None`** ——
#: 「没写」与「写了但我不敢认」是两件事：前者可以承接上一句，后者必须停下来。
AMBIGUOUS = object()


@dataclass(frozen=True)
class _Blocked:
    """上下文的这一维**被挡住了**：最近一次写下它的那一句，写的东西我认不出或认不准。

    🔴 **不是 `None`。** `None` 是「前面谁都没写过」；挡住是「前面写过，我不敢认」——
    后面的句子很可能接着在说它，所以**也不能越过它去承接更早的那个**。
    """

    why: str


# 标题限定被一条声明消耗、却没能确认时挡住后句承接的两种说法。问了被拒与没去问共用。
_SCOPE_UNCONFIRMED = "前面的口径限定尚未确认，请同时写明主体和期间"
_PERIOD_QUALIFIED = "前文期间限定不能直接按本年或期末取数"


#: 指标名前面出现时，**单独成不了一个主体**的词：指代、连接、同一期间的限定。
#:
#: ⚠️ 又是一张人列的词表，而且方向与 `_DELTA_WORDS` 相反 —— 它**放行承接**，
#: 是让系统多答的那一侧。所以收词的门槛只有一条：**它自己不可能是一家公司**。
#: 它只回答「指标名前面剩下的字是不是全是这些」：名字里含着它们时
#: （「宁德时代公司」），挖掉之后剩下的「宁德时代」照样挡住承接。
#: 收少了的代价是误拒（「核不了」，理由里写着为什么），不是误答。
#: 「母公司」刻意挡住：挖掉「公司」还剩「母」—— 母公司口径本来就不是定义里的合并口径。
_SUBJECTLESS_WORDS = tuple(
    sorted(
        (
            "本公司", "该公司", "公司",
            "其中", "同时", "此外", "另外", "以及", "并且", "而且", "但是", "不过",
            "而", "且", "但",
            "报告期内", "报告期", "本年度", "本年", "当年", "本期", "当期",
            "期内", "期末", "全年",
            "整体", "合并",
        ),
        key=len,
        reverse=True,
    )
)


def _subject_written(seg: str, registry) -> str | None:
    """指标前或指标后的括注是否写了无法识别的主体。是就返回那截原文。

    只在 `_entity_in()` 一个主体都没认出来时调用。锚点按序取：认出的指标名、
    近似命中的那个说法。没有指标时检查整段，以免未知的独立公司标题沿用前一主体。

    🔴 判据是「剩下的字」，不是「像不像公司名」：后者要编一张公司名词表，
    而覆盖面之外的公司正是这张表永远收不全的那些。

    季度或月份也可能带有新主体。只去掉期间，以免把「第四季度」当成公司。
    """
    if period := sub_annual_period(seg):
        seg = seg.replace(period, " ")
    alias, near = _match_alias(registry, seg)
    说法 = alias or (near[0] if near else None)
    锚 = seg.find(说法) if 说法 else len(seg)
    if 锚 > 0 and (unknown := _unrecognized_subject(seg[:锚])):
        return unknown
    # 同业对照常把主体写在指标名或数值后。逐段检查括注，包括嵌套内容，
    # 不能因为其中一项是已知的单位、分母或年度而放行整段。
    # 指标本身也可能在括号内，例如「（毛利率：某公司）」。保留开括号的位置。
    if not 说法:
        return None
    suffix = re.sub(r"[^（）()]", " ", seg[:锚]) + seg[锚 + len(说法):]
    for note in annotation_parts(suffix):
        part = "".join(note.split())
        if not part or is_basis_note(part, registry):
            continue
        if unknown := _unrecognized_subject(part):
            return unknown
    return None


def _unrecognized_subject(text: str) -> str | None:
    head = _ENTITY.sub(" ", _PERIOD.sub(" ", text))
    原文 = " ".join(head.split())
    if re.search(r"[A-Za-z]\s*公司|公司\s*[A-Za-z]", head):
        return 原文
    # 先去掉完整的「上个报告期」，避免只去掉「报告期」后将「上个」误作新主体。
    if relative := period_marker(head):
        head = re.sub(r"\s*".join(relative), " ", head)
    for 词 in PERIOD_WORDS + _SUBJECTLESS_WORDS + _DELTA_WORDS:
        head = head.replace(词, " ")
    剩下 = "".join(
        ch
        if (_is_ideograph(ch) and ch not in _BOUNDARY_CHARS)
        or (ch.isascii() and ch.isalpha()) or "Ａ" <= ch <= "Ｚ" or "ａ" <= ch <= "ｚ"
        else " "
        for ch in head
    )
    # 单个拉丁字母不算（「Q4」挖掉之后剩的「Q」）；两个以上可能是英文简称。
    if not any(not (片.isascii() and len(片) < 2) for 片 in 剩下.split()):
        return None
    return 原文


def _period_in(seg: str):
    """这一句自己写了哪一年。没写 `None`；写了不止一年 `AMBIGUOUS`。

    多个年份**不挑一个**。`intent.py` 对同一件事的原话是
    「本路径一次只答一个期间的一个数，不替你挑一个」——
    在这里挑一个的后果更隐蔽：报告会拿另一年的数去否定一条关于这一年的声明。
    """
    years = {int(y) for y in _PERIOD.findall(seg)}
    if not years:
        return None
    return years.pop() if len(years) == 1 else AMBIGUOUS


def _entity_in(seg: str, source, registry):
    """这一句自己写了哪个主体。没写 `None`；认不准 `AMBIGUOUS`。

    🔴 **公司名不在这里自己认，整条委托给 `intent._match_entities`。**

    独立复核（2026-09-11）实测：本函数原来用的是一行裸子串匹配，
    于是 `intent.py` 为公司名边界付过代价才立起来的两道防线被整个绕过 ——
    **而下面那一层的回归全是绿的，因为新层从旁边绕过去了**：

    | 输入 | 绕过之前（`intent`） | 绕过之后（本层曾经的行为） |
    |---|---|---|
    | 「南华鑫科技 2023 年…，资产负债率 0.55」 | 拒答：前面还连着别的字 | ✅ **一致**，主体认成 900001 |
    | 「华鑫科技集团有限公司…」 | 拒答：后面还连着别的字 | ✅ **一致**，主体认成 900001 |

    这正是 `intent.py` 抬头逐字写的「一个看起来完全正常的错误答案」，第三次。
    ⇒ **判据只能有一处实现。** 顺序也照搬：先六位代码，后公司简称。
    """
    # 与 `_mask` 同一条判据：后面紧跟金额单位的六位数是金额，不是代码。
    codes = explicit_entities(seg, getattr(source, "entity_names", None), registry)
    if len(codes) > 1:
        return AMBIGUOUS
    if codes:
        return codes[0]

    表 = getattr(source, "entity_names", None) or {}
    if not hasattr(表, "items") or not 表:
        return None
    命中 = _match_entities(seg, 表, registry)
    # 左边界 / 右边界踩线：`_match_entities` 返回的是哨兵，不是列表。
    if 命中 is _AMBIGUOUS_PREFIX or 命中 is _AMBIGUOUS_SUFFIX:
        return AMBIGUOUS
    got = sorted({str(表[n]) for n in 命中 if 表.get(n)})
    if not got:
        return None
    return got[0] if len(got) == 1 else AMBIGUOUS


def _compare(stated: StatedValue, actual: Decimal) -> tuple[bool, str]:
    """以声明精度的半个末位为界，先用原值判断，再按声明单位显示。"""
    if not actual.is_finite():
        raise InvalidOperation
    scale = SCALE[stated.unit]
    unit = stated.unit or ""
    with localcontext() as ctx:
        ctx.prec = max(ctx.prec, len(stated.text) + 12, len(actual.as_tuple().digits) + 12)
        low = (stated.value - stated.tolerance) / scale
        high = (stated.value + stated.tolerance) / scale
        ref = actual / scale
        ok = low <= ref <= high
        # 简写不能让边界外的数看似在区间内。若四舍五入会改变判定，显示完整值。
        shown = round(ref, 6)
        if (low <= shown <= high) != ok:
            shown = ref
        prefix = "约为" if shown != ref else "为"
        value = format(shown.normalize(), "f") + unit
        interval = f"[{low:f}{unit}, {high:f}{unit}]"
        return ok, f"{prefix} {value}，按声明精度允许的区间为 {interval}"


def _several_numbers(extra: list) -> tuple:
    """一句里剩下不止一个数时的拒答。`_judge()` 与正负不明的那一支共用。"""
    别的 = "、".join(m.group(0).strip() for m in extra)
    return (
        Verdict.NOT_COVERED,
        "这句话里不止一个数（还有 " + 别的 + "），"
        "我判不出要核的是哪一个 —— 区间（「在 4.5~5.0 之间」）与"
        "并列（「分别是 a 和 b」）都长这样。挑一个来核会得出一个"
        "看起来正常的错判定，所以不挑。一句一个数再试一次。",
    )


def _judge(
    answer: Answer,
    stated: StatedValue,
    registry,
    seg: str,
    extra: list,
    heading_currency: str | None = None,
    unit_conflict: bool = False,
) -> tuple:
    """`(判定, 理由)`。**这是全模块唯一决定五态的地方。**

    `extra` 是这句话里**除 `stated` 之外**还剩的数；非空即拒答。
    """
    if 词 := sub_annual_period(seg):
        return (
            Verdict.NOT_COVERED,
            "「" + 词 + "」指向比年度更细的期间。本系统只能核查年度值。",
        )
    if extra:
        return _several_numbers(extra)
    if "分别" in seg and "," in stated.text:
        return Verdict.NOT_COVERED, "无法区分并列数值与千分位分组，请将每个金额写为单独的声明。"
    if _NON_EQUALITY.search(comparison_text(_mask(seg))):
        return (
            Verdict.NOT_COVERED,
            "这里只核查单个等值声明。请确认比较关系或括号内金额的正负号，写成明确的数值。",
        )

    if stated.is_delta:
        # 见 `_DELTA_UNITS` 的注释：「差」与「水平」不是一回事。
        return (
            Verdict.NOT_COVERED,
            "「" + stated.text + "」说的是一个变动幅度，而本系统这一层"
            "只算得出某一年的水平值。拿它跟一个水平值比会得出一个"
            "看起来正常的错判定，所以不比。",
        )
    if answer.refused:
        return Verdict.NOT_COVERED, refusal_reason(answer)

    unit_warning = ""
    currency = foreign_currency(seg)
    if answer.metric_id in AMOUNT_METRICS:
        currency = currency or heading_currency
    if currency:
        unit_warning = f"声明中的单位「{currency}」涉及外币，无法与人民币直接换算，未作数值比较。"
    elif unit_conflict:
        unit_warning = "声明单位与指标或其他单位标注冲突，未作数值比较。"
    elif not _compatible_unit(answer.metric_id or "", stated.unit):
        unit_warning = f"声明中的单位「{stated.unit}」与指标不匹配或无法换算，未作数值比较。"

    defn = registry.definitions.get(answer.metric_id) if answer.metric_id else None
    display = getattr(defn, "display_name", None)
    alias = answer.evidence.get("matched_alias")

    # 单位挡不住「同比下降 3.5%」这一类：写的是 `%`，说的是**差**。
    # 判据见 `_says_change()` —— 词必须落在指标名之外。
    变动词 = _says_change(seg, alias)
    if 变动词:
        return (
            Verdict.NOT_COVERED,
            "这句话里的「" + 变动词 + "」说明 " + stated.text + " 是一个**变动**，"
            "不是某一年的水平值，而本系统这一层只算得出水平值。"
            "拿它跟 " + str(answer.value) + " 比会判出一个理直气壮的「不一致」，"
            "而你那句话可能完全正确 —— 所以不比。",
        )

    # 🔴 模型做过一次归一 ⇒ **无条件**算口径未声明。
    #    独立复核（2026-09-11）指出：不这样的话，同一句用户文本会因为
    #    模型这次返回「归母净利率」还是「净利率」而落到不同的五态 ——
    #    **判定由一个非确定性组件决定**，而用户一个字都没改。
    #    模型的归一本身就是一次替用户做的口径判断，那正是这一格的定义。
    if answer.evidence.get("metric_resolved_by") == "model":
        return (
            Verdict.AMBIGUOUS_BASIS,
            "你写的说法不在别名表里，是**模型**把它归到了「" + str(alias) + "」这一条上。"
            "那一步是替你做的一次口径判断 —— 本系统按「" + str(display) + "」算出 "
            + str(answer.value) + "。换一条别名就是另一个口径、另一个数，"
            "所以这里不写「一致」。" + unit_warning,
        )
    if unit_warning:
        return Verdict.NOT_COVERED, unit_warning

    try:
        ok, detail = _compare(stated, Decimal(str(answer.value)))
    except (InvalidOperation, ValueError, TypeError):
        return Verdict.NOT_COVERED, "没有有效的有限数值可供核查。"

    对上没 = "对得上" if ok else "对不上"
    本系统 = "「" + str(display) + "」" + detail

    # 🔴 **口径未声明优先于一致 / 不一致。判据有两条，并联。**
    #
    #    ① **用户写的那个名字不是这个指标的正式名。**
    #       「净利率」的正式名是「归母净利率」，而那份定义自己写着：
    #       「上面别名里的『净利率』与『销售净利率』都不带口径限定，
    #         而本定义把它们解释为归母口径。这是一次口径判断，不是同义词收录。」
    #       ⇒ 那次判断是**系统替用户做的**，必须让用户看见。
    #
    #    ② **连正式名都定不下口径** —— 那份定义自己在
    #       `metrics/_basis_choice.yaml` 里说了这件事（`N-84` / `D-045`）。
    #
    #    🔴 **②  是补上来的，而它补的是漏标的那一侧。** 独立复核（2026-09-11）
    #    把 20 份定义的 `display_name` 逐个喂进 ① 核过 —— **20/20 都不触发**。
    #    ⇒ ① 实际测的是「用户打的字跟正式名不一样」，**不是**「这里发生过一次
    #    口径判断」。它测出来的方向还是反的：`销售毛利率` 被标、更不具体的
    #    `毛利率` 不标；而 `自由现金流`（定义自己写着「常见变体至少有四种，
    #    结果差异可达数倍」）与 `速动比率`、`总资产收益率` 的正式名**一律沉默**。
    #    原先这里的注释写着这条判据「刻意宽…宁可多标」——**实测下来它不是宽，
    #    是标在了没歧义的那一侧、在有歧义的那一侧沉默**，所以那句话已经删掉：
    #    留着一句与事实不符的自我描述，比没有注释更坏。
    #
    #    ⚠️ **明确不做的**：不编一张「哪些字算口径限定词」的词表去精确判断 ①。
    #    那正是 `intent.py` 抬头点名的错方向，本仓已经为它返工过两次。
    #    **② 不是词表**：它是每份定义**自己的散文**里那句「与另一个口径不可比」，
    #    引用逐字可核（`basis_choice.verify_quotes`），编不出引用的不许标。
    别名不带口径 = bool(display and alias and str(alias) != str(display))
    选择表 = getattr(registry, "basis_choice", None)
    正式名也定不下 = bool(
        选择表 is not None
        and answer.metric_id
        and 选择表.is_a_choice(answer.metric_id)
    )
    if 别名不带口径 or 正式名也定不下:
        理由 = ""
        if 正式名也定不下:
            引用 = 选择表.quote_for(answer.metric_id)
            理由 += (
                "「" + str(display) + "」这个名字本身定不下口径 ——"
                "这份定义自己写着「" + " ".join(str(引用 or "").split()) + "」。"
            )
        if 别名不带口径:
            理由 += (
                "我在这句话里认出的指标名是「" + str(alias) + "」，而它不带口径限定。"
            )
        return (
            Verdict.AMBIGUOUS_BASIS,
            理由 + 本系统 + "，与这句话里的 " + stated.text + " " + 对上没 + "；"
            "但换一个口径就是另一个数，而这句话没说是哪一个。",
        )

    if ok:
        return Verdict.CONSISTENT, 本系统 + "，与这句话里的 " + stated.text + " 一致。"
    return (
        Verdict.INCONSISTENT,
        本系统 + "，而这句话说的是 " + stated.text + "。两者对不上。",
    )


_COLUMN_CODE = re.compile(
    r"(?:(?:证券|股票)?代码\s*[:：]?\s*)?(?<!\d)(?:(?:SH|SZ|BJ)\.?)?\d{6}(?:\.(?:SH|SZ|BJ))?(?!\d)", re.I,
)
_COLUMN_YEAR = re.compile(_PERIOD.pattern + r"(?:度(?:报告)?)?")
_COLUMN_SCOPE = re.compile(
    r"^(?:[（(]([^（）()]+)[）)]|([^（）()]+?))(?=\s*(?:[（(]|(?:金额|比例|货币)?单位|币[别种]))"
)


def _column_labels(seg: str, source) -> ColumnLabels:
    """只移除表头中的主体和年度，再要求剩下的整段是单位。

    在确认没有待核数值后调用。这里只找标签，主体的匹配与边界检查仍用原文。
    「贵州茅台2023年（%）」可以沿用，「贵州茅台2023年毛利率（%）」不能约束下一指标。
    """
    label = _COLUMN_YEAR.sub(" ", mask_annual_dates(seg).replace("▧", " "))
    label = _COLUMN_CODE.sub(" ", label)
    for name in dict.fromkeys(n for _, n in _mentions(seg, getattr(source, "entity_names", None) or {})):
        label = label.replace(name, " ")
    label = re.sub(r"[（(][）)]", "", "".join(label.split()))
    if left := _COLUMN_SCOPE.match(label):
        if is_display_note(left[1] or left[2]):
            label = label[left.end():]
    # 括注共用一对括号时，「亿元、美元」要分别检查。不能让闭括号掩盖币种。
    parts = [p for p in re.split(r"[（）()、/／或，,；;]", label) if p and not is_display_note(p)]
    return ColumnLabels.parse(label, parts)


def read_input(text: str, registry, source=None, ask_model=None) -> VerifyReport:
    """一段话 → 一份核查报告，或者（没有待核数值时）今天那条问答路径。

    🔴 **签名只吃一个 `str`**（`D-010` 边界补充）。不收文件、不收结构化载荷。

    `registry` / `source` / `ask_model` 与 `answer_question` 同义，原样透传 ——
    本模块**不自己 import 任何 LLM 客户端**，那条边界在这里与 `intent.py` 一样成立。
    """
    normalized = _normalize_lines(str(text))
    segments = split_segments(normalized)

    # `D-041` §1 的判据：整段里有没有一个没被主体 / 期间消耗掉的数值。
    # 同一请求内的重复列头仅解析一次。只缓存无待核数值的短语，不跨请求留原文。
    columns = {}

    def column_for(segment: str) -> ColumnLabels:
        if segment not in columns:
            columns[segment] = _column_labels(segment, source)
        return columns[segment]

    seen_labels = {}
    for seg in segments:
        if numbers_in(seg, registry) or (seen_labels and quantity_tail(seg, registry) in seen_labels):
            break
        column_for(seg).note_units(seen_labels)
    else:
        return VerifyReport(
            text=normalized,
            read_as=ReadAs.QUESTION,
            answer=answer_question(
                normalized, registry, source=source, ask_model=ask_model
            ),
        )

    claims: list = []
    #: 最近一次写下的 `(主体, 期间)`，供后面几句承接。**逐维、以最近的为准** ——
    #: 报告印的是「承自前一句」，承接的就得是前一句立下的那个，不是第一句的。
    #: 写下的东西认不出或认不准时是 `_Blocked`，见那个类。
    ctx_entity = None
    ctx_names = ()
    ctx_period = None
    # 独立标题的限定也约束下一条写全公司和年份的声明。公司和年份始终单独判断。
    口径限定 = []
    期间限定 = []
    heading = UnitHeading()
    # 仅用于数字遮罩。不完整表头里的单位也足以说明紧随的六位数不能用作公司代码。
    hints = {}
    #: 已经打出去几次问。见 `MAX_CHECKABLE_CLAIMS` 的注释。
    问过 = 0

    for seg in segments:
        # 只有登记指标后的六位整数需要把标题带回题面，保证断句与问答按同一规则识别代码。
        unit_prefix = ""
        kind = quantity_tail(seg, registry) if hints else None
        if kind == "amount" and kind in hints:
            unit_prefix = f"（金额单位：{hints[kind]}）"
        elif kind == "ratio" and kind in hints:
            unit_prefix = f"（比例单位：{hints[kind]}）"
        qualified = unit_prefix + seg
        找到 = numbers_in(qualified, registry)
        stated = _as_stated(找到[0]) if 找到 else None
        extra = 找到[1:]

        # 🔴 **先认这一句自己写了什么，再决定要不要承接。**
        #    两件事分开认：一句话可以写了公司没写年份（「万华化学的资产负债率 62%」），
        #    那时该承接的只有年份，**主体绝不能承接** —— 否则报告会拿茅台的数
        #    去否定一条关于万华化学的声明，还印一句「承自前一句」当作交代。
        own_e = _entity_in(qualified, source, registry)
        own_p = _period_in(seg)
        # 🔴 **认不出的主体也是主体**（2026-11-01 实测）。「宁德时代 2023 年毛利率
        #    91.96%」跟在一句茅台后面时曾判 ✅ 一致 —— `own_e` 是 `None`，
        #    于是承接了茅台。认不出 ≠ 没写。
        生主体 = _subject_written(seg, registry) if own_e is None else None
        相对 = period_marker(seg)
        范围 = separate_scope(seg)
        # 标题行看的是「这一句没有数」，不是「没取到数」：正负不明的那一句是声明，不是标题。
        分母 = heading_basis(seg, registry) if not 找到 else None
        if 分母 and 分母 != "分母" and "".join(seg.split()) in (分母, f"（{分母}）", f"({分母})"):
            # 纯限定短语不构成新主体。有任何额外文字时保留主体边界检查。
            生主体 = None

        column = column_for(seg) if not 找到 else None
        if column is not None:
            column.note_units(hints)
            if column.complete:
                生主体 = None

        if 范围:
            下一主体 = _Blocked(
                "前文有「" + 范围 + "」限定，请在同一句写明主体、指标和口径"
            )
        elif own_e is AMBIGUOUS:
            下一主体 = _Blocked(
                "前面最近一次写主体的那句话里不止一家公司，或者公司名踩了边界，"
                "我认不准是哪一家"
            )
        elif own_e is not None:
            下一主体 = own_e
            # 不能只保存代码。下一句可能切换年度，届时同码记录来自另一份文件。
            names = getattr(source, "entity_names", None) or {}
            ctx_names = tuple(dict.fromkeys(name for _, name in _mentions(seg, names)))
            if "（" in seg or "(" in seg:
                # 标题、缺年度等情形都可能在选取年报前结束。这里先检查公司与代码，
                # 即使年份只在下一行出现，也不能把标题中的代码直接传给下一行。
                natures = getattr(source, "entity_natures", None) or {}
                known = {name for name, code in names.items() if code == own_e and natures.get(name) == "real"}
                if known:
                    alias, _ = _match_alias(registry, seg)
                    if unknown := source_name_conflict(seg, own_e, known.union(ctx_names), alias, registry):
                        下一主体 = _Blocked(f"前文的「{unknown}」与登记主体无法核对，请重新写明公司")
        elif 生主体:
            下一主体 = _Blocked(
                "前面最近一次写主体的那句话写的是「" + 生主体 + "」，"
                "我分不清它是不是另一家公司，这一句很可能接着在说它"
            )
        else:
            下一主体 = ctx_entity
        非年度 = sub_annual_period(seg)
        if 非年度:
            下一期间 = _Blocked("前一句的「" + 非年度 + "」是比年度更细的期间")
        elif own_p is AMBIGUOUS:
            下一期间 = _Blocked("前面最近一次写期间的那句话写了不止一个年份，我不挑一个")
        elif 相对:
            下一期间 = _Blocked("前文的「" + 相对 + "」不能直接按本年或期末取数")
        elif own_p is not None:
            下一期间 = own_p
        else:
            下一期间 = ctx_period

        if column is not None:
            # 指标括注只描述该指标。未认全的表头若带明确倍率，不能直接回退到裸值比较。
            if isinstance(下一主体, _Blocked) or isinstance(下一期间, _Blocked):
                column = ColumnLabels()
            elif not column.complete and (column.units or column.ratios) and _match_alias(registry, seg)[0]:
                column = ColumnLabels()
        heading.advance(seg, own_e, own_p, column=column)
        heading.bind(下一主体, 下一期间)
        if stated is None and 找到:
            # 有数，但正负不明（`N-103`）：不猜数，也不当成没写数 —— 那会把一条声明
            # 降成「不是可核声明」。这一句写下的主体与期间照样立下，供后句承接。
            # 它没去问，标题限定成立与否不知道 ⇒ 与问了被拒同样处理，并且消耗掉。
            if 口径限定:
                下一主体 = 下一期间 = _Blocked(_SCOPE_UNCONFIRMED)
            elif 期间限定:
                下一期间 = _Blocked(_PERIOD_QUALIFIED)
            口径限定.clear()
            期间限定.clear()
            ctx_entity, ctx_period = 下一主体, 下一期间
            verdict, reason = (
                _several_numbers(extra) if extra else (Verdict.NOT_COVERED, _UNCLEAR_SIGN_REASON)
            )
            claims.append(Claim(text=seg, verdict=verdict, reason=reason))
            continue
        if stated is None:
            口径限定.extend(word for word in (范围, 分母) if word)
            期间限定.extend(word for word in (相对, 非年度) if word)
            # 这一句不可核，但主体与期间可能就写在它里面，留给后面用。
            ctx_entity, ctx_period = 下一主体, 下一期间
            claims.append(
                Claim(
                    text=seg,
                    verdict=Verdict.NOT_CHECKABLE,
                    reason="这句话里没有一个可以拿去核的数。",
                )
            )
            continue

        if 问过 >= MAX_CHECKABLE_CLAIMS:
            claims.append(
                Claim(
                    text=seg,
                    verdict=Verdict.NOT_COVERED,
                    stated=stated,
                    reason=(
                        "这一段里可核的声明超过 " + str(MAX_CHECKABLE_CLAIMS)
                        + " 条，后面的没有核。每一条都要完整走一遍取数与求值，"
                        "一次请求把它们全做完会把服务卡住。分几段贴进来。"
                    ),
                )
            )
            continue

        # 承接：**逐维承接，且只承接这一句自己没写的那一维**。
        # `AMBIGUOUS`（写了但认不准 —— 多家公司、多个年份、公司名边界踩线）
        # 一律**不承接**：那时停下来比猜一个更安全，`intent.py` 的原话是「不猜」。
        # 没承接的那一维要说清为什么没承 —— 读者看到的是一条「核不了」，
        # 而前一句明明写着主体。
        承 = []
        没承 = []
        前缀 = ""
        if own_e is None and ctx_entity is not None:
            if 生主体:
                没承.append(
                    "没有沿用前一句的主体：这句话还写了「" + 生主体
                    + "」，我分不清它是不是另一家公司 —— 是的话，"
                    "沿用前一句的主体就是拿那家公司的数去核它。"
                )
            elif isinstance(ctx_entity, _Blocked):
                没承.append("没有沿用更前面的主体：" + ctx_entity.why + "。")
            else:
                前缀 += ctx_entity + " "
                承.append("主体 " + ctx_entity)
                if ctx_names and isinstance(下一期间, int):
                    # 仅比对来源登记的名称。同码异名时把原名交还问答层核对，
                    # 不能靠省略名称把前文的来源冲突变成一次成功的取数。
                    selected = source.at(ctx_entity, 下一期间)
                    if selected.found and any(
                        selected.entity_names.get(name) != ctx_entity for name in ctx_names
                    ):
                        前缀 += " ".join(ctx_names) + " "
                        承.append("名称「" + "、".join(ctx_names) + "」")
        if own_p is None and not 非年度 and ctx_period is not None:
            if 相对:
                没承.append(
                    "没有沿用前一句的期间：这句话写的是「" + 相对
                    + "」，那是另一个期间，我不替你换算成哪一年。"
                )
            elif isinstance(ctx_period, _Blocked):
                没承.append("没有沿用更前面的期间：" + ctx_period.why + "。")
            else:
                前缀 += str(ctx_period) + "年 "
                承.append("期间 " + str(ctx_period) + " 年")
        for 限定 in dict.fromkeys(口径限定 + 期间限定):
            前缀 += "（" + 限定 + "）"
            承.append("前文限定「" + 限定 + "」")
        # 标题可能已因换主体或年度失效。尤其当金额恰好等于新公司的代码时，
        # 不得在去掉旧单位后又拿该数字作无单位的等值比较。
        applicable = (
            (*heading.units, heading.currency, "人民币" if heading.yuan else None)
            if kind == "amount" else heading.ratios
        )
        dropped_unit = bool(unit_prefix and hints[kind] not in applicable)
        asked = 前缀 + qualified
        answer = answer_question(asked, registry, source=source, ask_model=ask_model)
        stated, unit_conflict, inherited_units = _apply_units(
            stated, 找到[0], seg, qualified, heading, answer.metric_id or "",
        )
        unit_conflict = unit_conflict or dropped_unit
        if dropped_unit:
            没承.append(f"表头已失效或范围未确认，未沿用「{hints[kind]}」换算。")
        承.extend("前文限定「" + unit + "」" for unit in inherited_units)
        inherited = "、".join(承) + " 承自前一句" if 承 else None
        if unit_prefix and hints[kind] not in inherited_units:
            # 即使缺主体、未选中指标，问答题面也加了单位前缀。逐条证据要求说明每处改写。
            note = f"前文的「{hints[kind]}」仅用于区分六位数与股票代码，未沿用该单位换算"
            inherited = f"{inherited}。{note}" if inherited else note
        问过 += 1

        if answer.refused and answer.refusal.get("source") == "answer:主体标注":
            下一主体 = _Blocked("前一句的公司标注与登记主体无法核对，请重新写明公司")
        elif answer.refused and 口径限定:
            下一主体 = 下一期间 = _Blocked(_SCOPE_UNCONFIRMED)
        elif 期间限定:
            # 一年中的季度只影响期间，下一句写明年度仍可以沿用同一家公司。
            下一期间 = _Blocked(_PERIOD_QUALIFIED)
        口径限定.clear()
        期间限定.clear()
        ctx_entity, ctx_period = 下一主体, 下一期间

        verdict, reason = _judge(answer, stated, registry, seg, extra, heading.currency, unit_conflict)
        reason = "".join(没承) + reason
        claims.append(
            Claim(
                text=seg,
                verdict=verdict,
                asked=asked,
                stated=stated,
                answer=answer,
                reason=reason,
                inherited=inherited,
            )
        )

    return VerifyReport(text=normalized, read_as=ReadAs.STATEMENT, claims=claims)


#: 判定 → 行首那个记号。
#:
#: 🔴 **`NOT_COVERED` 不用 ❌。** `REPLAN-20260911.md` §2.1 的样例里用的是 ❌，
#: 而同一份文件又写着「『核不了』是正当输出，不是失败」—— **两句话对不上**。
#: 把它漆成一个红叉，等于把一个**刻意选的取舍**（覆盖面窄，换来每个数都有人签字）
#: 卖成一个缺陷。前端 `VerdictList.tsx` 的 chip 色调同理（neutral，不是 warn）。
#: ❌ 只留给 `INCONSISTENT` —— 那才是这一页真正要抬出来的发现。
_MARK = {
    Verdict.CONSISTENT: "✅",
    Verdict.INCONSISTENT: "❌",
    Verdict.AMBIGUOUS_BASIS: "⚠️",
    Verdict.NOT_COVERED: "—",
    Verdict.NOT_CHECKABLE: "·",
}


def render_report(
    report: VerifyReport, registry=None, flag_descriptions=None,
    *, evidence_out: list[str | None] | None = None,
) -> str:
    """一份核查报告 → 一页给人读的文本。**内容全部来自 `report`，不新增。**

    本地工作台可传入空的 evidence_out，按声明顺序取得同一次渲染的原文。
    没有证据页的声明占一个 None，防止后续条目与原文错位。
    每条可核声明后面挂的是 `render_answer()` 的**逐字输出**（`D-032`）：
    核查报告不另写一版证据页 —— 另写一版就是两套表达契约，而 `D-032` 只定义了一套。
    """
    L: list = []

    # 🔴 第一行：我把这段话读成什么。判错了不藏（`D-041` §2）。
    L.append("我把这段话读成：" + report.read_as.value)
    L.append("")

    if report.read_as is ReadAs.QUESTION:
        L.append("—— 这段话里没有待核的数值，所以它是一个提问，走的是问答路径。")
        L.append("")
        defn = None
        if registry is not None and report.answer is not None:
            defn = registry.definitions.get(report.answer.metric_id)
        L.append(render_answer(report.answer, defn, flag_descriptions))
        return "\n".join(L)

    L.append("拆出 " + str(len(report.claims)) + " 条，逐条判定：")
    L.append("")
    for i, c in enumerate(report.claims, 1):
        L.append(_MARK[c.verdict] + " " + str(i) + ". " + c.text)
        L.extend(wrap(c.verdict.value, indent="     "))
        if c.answer and str(c.answer.evidence.get("data_source")).startswith("fixture:"):
            L.extend(wrap("合成样例，使用虚构公司与数值。", indent="     "))
        if c.inherited:
            L.extend(wrap("（" + c.inherited + "）", indent="     "))
        if c.reason:
            L.extend(wrap(c.reason, indent="     "))
        L.append("")

    got = report.counts()
    L.append(
        "小计：一致 " + str(got["CONSISTENT"])
        + " ｜ 不一致 " + str(got["INCONSISTENT"])
        + " ｜ 口径未声明 " + str(got["AMBIGUOUS_BASIS"])
        + " ｜ 核不了 " + str(got["NOT_COVERED"])
        + " ｜ 不是可核声明 " + str(got["NOT_CHECKABLE"])
    )
    L.append("")
    L.extend(
        wrap(
            "「核不了」与「不是可核声明」均为正当输出。"
            "数值以证据链中的原值比较。允许区间取声明末位的半个单位，包含两端。"
            "标为合成样例的公司及数值仅用于演示。",
            indent="",
        )
    )
    L.append("")

    # 证据页逐字挂在后面。**不另写一版**（`D-032`）。
    for i, c in enumerate(report.claims, 1):
        if c.answer is None:
            if evidence_out is not None:
                evidence_out.append(None)
            continue
        L.append("=" * 68)
        L.append("第 " + str(i) + " 条的证据链")
        L.append("=" * 68)
        defn = None
        if registry is not None:
            defn = registry.definitions.get(c.answer.metric_id)
        page = render_answer(c.answer, defn, flag_descriptions)
        L.append(page)
        if evidence_out is not None:
            evidence_out.append(page)
        L.append("")

    return "\n".join(L)
