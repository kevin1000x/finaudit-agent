"""自然语言 → `(metric_id, 主体, 期间)`。**到此为止。**

🔴 **这是 LLM 在本系统里的唯一位置**（`02-01` T1，`D-001` / `D-003`）。
越过这条线，证据链就不再可复核 —— 所以模型在这里只做一件事：
**把一个说法归一到一个已经存在的指标名**。它不产生新指标，不判断口径，不算数。

## 三条硬约束

1. **先查别名表，再问模型。** 能确定性解决的不交给模型。
   模型是可选的：`ask_model=None` 时整条路径离线跑完。
2. **模型的答案仍要过别名表。** 模型说了一个表里没有的名字 ⇒ 照样拒答。
   否则等于把口径的权威交给了模型。
3. **解析不出来就拒答并说明缺哪一项，不猜**（`F-2`）。

## 近似命中：本模块最要紧的那段代码

2026-09-04 实测 frozen-01 `Q-C1-003`，题面是「**净**资产收益率」。
别名表里**没有**这一条，只有「资产收益率」（= `return_on_total_assets`，**总**资产收益率）。
裸子串匹配会把 ROE 静默答成 ROA —— **一个看起来完全正常的错误答案**。

判据不靠猜哪些字是修饰语（那是编一张词表），**靠别名表自己**：
若存在另一个别名 `b`，`b` 以命中的别名 `a` 结尾、且指向**不同的指标**，
而题面里 `a` 前面那几个字正好接得上 `b` 多出来的那截 ⇒ **命中的很可能不是 `a`**。
实例：`b` = 加权平均净资产收益率（`roe_weighted_average`），
`a` = 资产收益率（`return_on_total_assets`），题面里 `a` 前面是「净」⇒ 拒答。

⚠️ **它给出的是拒答，不是改判。** 把「净资产收益率」判成 `roe_weighted_average`
是一个**口径判断**（净资产收益率还有全面摊薄口径），不该由匹配算法替人做。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

from semantic_layer.resolve import Refusal, RefusalCode, Registry

from .periods import _PERIOD, sub_annual_period
from .qualifiers import denominator_conflict, is_display_note, period_marker, separate_scope
from .quantities import (
    AMOUNT_METRICS, HEADING_UNIT, SIGNS, amount_labels, currency_heading, currency_prefix, declares_yuan, foreign_currency,
    parenthetical_unit, ratio_heading, ratio_labels, ratio_prefix,
)

__all__ = ["Intent", "parse_intent", "entity_codes", "explicit_entities", "sub_annual_period"]

#: 六位股票代码。四位的年份不会误命中。
_ENTITY = re.compile(r"(?<!\d)(\d{6})(?!\d)")
# 交易所缩写必须是独立代码的一部分，不能把 CASH.600519 中的 SH 当成沪市。
_DOTTED_CODE = re.compile(r"(?<![a-zａ-ｚ\d_])(?:SH|SZ|BJ)\.\d{6}(?![a-zａ-ｚ\d_])", re.I)
# 在问答和声明的数字遮罩中共用。保留匹配的原始位置，避免挖掉数字后偏移。
_QUANTITY = re.compile(r"\s*" + HEADING_UNIT, re.IGNORECASE)


# 符号取 `quantities.SIGNS`（`N-103`）：原先少了「﹣」「＋」「﹢」，单位标题下
# 「营运资金﹣176474」的六位数被当成股票代码遮掉，整段降成提问。
_CONNECTORS = " \t为是约达:：=正" + SIGNS
_VALUE_SUFFIX = re.compile(r"\s*(?:左右|附近|上下|以[上下内外]|吗|整)")
_VALUE_NOTE = re.compile(r"\s*[（(]([^（）()]+)[）)]")
_VALUE_END = re.compile(r"\s*(?:[.．。！？?!]\s*)?$")


def _ends_quantity(text: str, end: int) -> bool:
    """仅越过完整的数值说明。公司括注、交易所后缀或后置年度仍可标明代码。"""
    while True:
        if suffix := _VALUE_SUFFIX.match(text, end):
            end = suffix.end()
        elif note := _VALUE_NOTE.match(text, end):
            parts = re.split(r"[,，、]", "".join(note[1].split()))
            if any(part in {"公司", "本公司", "该公司"} or not (
                is_display_note(part) or currency_heading(part) or ratio_heading(part)
            ) for part in parts):
                return False
            end = note.end()
        else:
            break
    return bool(_VALUE_END.match(text, end))


def _before_number(text: str, registry) -> tuple[str | None, bool]:
    """数值前的登记指标及其直接标注。只跨过量词和连接词，不跳过公司名、代码或期间。"""
    before = text.rstrip(_CONNECTORS).removesuffix("达到").rstrip(_CONNECTORS)
    for alias, key in registry.by_alias.items():
        _, name, gap = before.rpartition(alias)
        if not name:
            continue
        if not gap:
            return key, False
        label = gap.lstrip(_CONNECTORS)
        if label.startswith(("（", "(", "单位", "金额单位", "比例单位", "币种")) and (
            currency_heading(label) or ratio_heading(label)
        ):
            return key, True
    return None, False


def _column_kind(metric: str | None) -> str | None:
    if not metric or metric.endswith("_turnover_days"):
        return None
    return "amount" if metric in AMOUNT_METRICS else "ratio"


def quantity_tail(text: str, registry) -> str | None:
    """仅在登记指标紧跟六位整数时使用列标题消歧，行内已有单位的无需再加。"""
    for tail in _ENTITY.finditer(text):
        if _ends_quantity(text, tail.end()):
            metric, labelled = _before_number(text[:tail.start()], registry)
            if not labelled:
                return _column_kind(metric)
    return None


def entity_codes(text: str, registry=None) -> list[re.Match[str]]:
    """排除金额、百分数及小数的六位数字，保留股票代码及其在原文中的位置。"""
    matches = []
    previous_end = 0
    for match in _ENTITY.finditer(text):
        start, end = match.span()
        # 指标与待核数值之间不允许跨越另一组六位数。逐段找标签，避免反复扫描整行。
        before = text[previous_end:start]
        previous_end = end
        if ratio_prefix(text, start):
            continue
        # 小数、千分位与币种标记。逗号也可能分隔两家公司，不能一律排除。
        if start and text[start - 1] in ".．" and not _DOTTED_CODE.match(text, max(0, start - 3)):
            continue
        if start and currency_prefix(text, start):
            # 问答会把换行折叠为空格。完整表头后紧跟「代码 年度」时，币种不修饰代码。
            if not (currency_heading(text[:start]) and _PERIOD.match(text[end:].lstrip())):
                continue
        if re.search(r"(?<!\d)\d{1,3},$", text[max(0, start - 5):start]):
            continue
        if re.match(r"[.．]\d|,\d{3}(?!\d)", text[end:end + 5]):
            continue
        if _QUANTITY.match(text, end):
            continue
        if start and not before.rstrip().endswith(("代码", "代号")) and parenthetical_unit(text, end):
            if registry is None or _before_number(before, registry)[0]:
                continue
        # 不吞「毛利率（%）600519 2023年」或「…600519与600309」等后置代码。
        if registry is not None and _ends_quantity(text, end):
            key, labelled = _before_number(before, registry)
            kind = _column_kind(key)
            if labelled or (kind == "amount" and (
                amount_labels(text) or declares_yuan(text) or foreign_currency(text, heading=True)
            )) or (kind == "ratio" and ratio_labels(text)):
                continue
        matches.append(match)
    return matches


@dataclass(frozen=True)
class Intent:
    """一次提问被解析成的三元组，外加**它是怎么解析出来的**。

    `resolved_by` 不是调试信息：`D-003` 要求答案能被独立复核，
    而「这个指标名是查表查到的还是模型给的」正是复核者要问的第一个问题。
    """

    metric_id: str
    entity: str
    period: int
    question: str
    question_sha256: str
    resolved_by: dict = field(default_factory=dict)
    matched_alias: str | None = None

    def to_dict(self) -> dict:
        return {
            "metric_id": self.metric_id,
            "entity": self.entity,
            "period": self.period,
            "question_sha256": self.question_sha256,
            "resolved_by": dict(self.resolved_by),
            "matched_alias": self.matched_alias,
        }


def _sha256(text: str) -> str:
    # `surrogatepass`：题面里可能带孤立代理（`json.loads` 对它的转义写法不报错），
    # 默认的 `encode("utf-8")` 会抛 `UnicodeEncodeError` ⇒ 一路穿出去就是 5xx。
    # 对合法文本它与默认行为**逐字节相同**，所以不动任何既有哈希。
    # ⚠️ 这是同一个洞的第 3、4 处：`api._token_ok` 2026-09-08 补过头部那侧，
    #    2026-09-10 补 body 的长度检查，而真正崩的是这里 —— 测试逼出来的。
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def _near_miss(registry: Registry, question: str, alias: str, at: int):
    """命中的 `alias` 是不是另一个指标的名字被截了一段？

    返回 `(题面里那个更长的说法, 我们真正有的那条别名)`；不是就返回 `None`。
    多个候选都成立时取**最长**的那个。
    """
    target = registry.by_alias.get(alias)
    best = None
    for other, other_metric in registry.by_alias.items():
        if other == alias or other_metric == target or not other.endswith(alias):
            continue
        extra = other[: -len(alias)]
        # `extra` 的每一个非空后缀都试：题面里接得上就算命中。取最长的那个。
        for k in range(len(extra), 0, -1):
            tail = extra[-k:]
            if at >= k and question[at - k : at] == tail:
                cand = tail + alias
                # ⚠️ 比的是**候选串本身**的长度。写成 `len(cand[0])` 时
                # 两边恒为 1（那是首字符），比较恒假 ⇒ 取到的是第一个候选，
                # 而「第一个」由 `metrics/` 的加载顺序决定，不是任何人的决定。
                if best is None or len(cand) > len(best[0]):
                    # 一并把**触发碰撞的那条别名**带出去。
                    # 只报 `alias`（题面里那个子串）是没用的：读者要知道的是
                    # 「我们有的是哪一个」，而那是 `other`，不是 `alias`。
                    best = (cand, other)
                break
    return best


def _mentions(text: str, terms) -> list[tuple[int, str]]:
    """逐处保留未被更长术语包含的匹配。同一名字在别处单独出现仍要检查。"""
    hits = []
    for term in terms:
        if not isinstance(term, str) or not term:
            continue
        at = text.find(term)
        while at >= 0:
            end = at + len(term)
            hits.append((at, end, term))
            at = text.find(term, at + 1)
    # 起点相同先取长的。若已有结束位置更靠右的匹配，则当前这次完全落在其内。
    visible = []
    right = 0
    for at, end, term in sorted(hits, key=lambda hit: (hit[0], -hit[1])):
        if end > right:
            visible.append((at, term))
            right = end
    return visible


def explicit_entities(text: str, entity_names, registry=None) -> list[str]:
    """有明示代码时仍检查并列的其他公司。单个附注简称与代码冲突时仍按代码。"""
    codes = {m.group(1) for m in entity_codes(text, registry)}
    if len(codes) != 1 or not hasattr(entity_names, "items"):
        return sorted(codes)
    mentions = _mentions(text, entity_names)
    names = {str(entity_names[n]) for _, n in mentions if entity_names[n]}
    conjunctions = tuple("和与及或、")
    if len(names) > 1 or any(
        text[:at].rstrip().endswith(conjunctions)
        or text[at + len(name):].lstrip().startswith(conjunctions)
        for at, name in mentions
    ):
        codes.update(names)
    return sorted(codes)


def _alias_candidates(registry: Registry, question: str):
    """逐个别名查口径冲突，不能让别处的合法命中掩盖近似匹配。"""
    aliases = []
    for at, alias in _mentions(question, registry.by_alias):
        end = at + len(alias)
        # 英文缩写要有边界，BROAD 中的 ROA 不代表总资产收益率。
        if alias.isascii() and (
            (at and question[at - 1].isascii() and question[at - 1].isalpha())
            or (end < len(question) and question[end].isascii() and question[end].isalpha())
        ):
            continue
        near = _near_miss(registry, question, alias, at)
        if near:
            return [], near
        aliases.append(alias)
    return aliases, None


def _match_alias(registry: Registry, question: str):
    """供核查层定位主体与期间的锚点。是否可以执行由 parse_intent 单独判定。"""
    aliases, near = _alias_candidates(registry, question)
    return max(aliases, key=len, default=None), near


#: `_match_entities` 的第三种返回：命中了，但**左边**还连着别的字。
_AMBIGUOUS_PREFIX = object()
#: 第四种：命中了，但**右边**还连着别的字。
#:
#: 🔴 **两者必须分开**（2026-09-10，独立复核抓到的 P1）。此前右边界复用了
#: 左边界那条文案，页面对一个「华鑫科技公司」的提问说「它**前面**还连着别的字」——
#: 读者照着去看名字前面，什么都找不到。本仓已经为拒答措辞误导返工过两次
#: （`N-65` 的「缺的是代码不是主体」、`h2-02` 盲审两人读错「指标名」）。
_AMBIGUOUS_SUFFIX = object()


def _is_ideograph(ch: str) -> bool:
    """CJK 表意文字。用码位判，不列字表。"""
    return "一" <= ch <= "鿿"


#: 分隔用的虚词。**只放确实不可能是公司名一部分的字**。
#: 这不是「修饰语词表」——它列的是边界标记，不是「哪些字算修饰」，
#: 后者正是本模块抬头点名的错方向（靠编词表猜哪些字是修饰语）。
#:
#: ⚠️ **刻意不收 `近` / `上` / `中` / `大`**：它们在真实公司名里出现得起
#: （近海、上实、中远、大族），收进来会把「另一家更长的公司」放行 ——
#: 那是误答方向，比误拒严重。
_BOUNDARY_CHARS = frozenset(
    "的和与及或在于对从把被为是年月日季度报"
    # 2026-09-10 补：时间与指代虚词。独立复核实测「华鑫科技去年的毛利率」
    # 「华鑫科技这家公司…」这类常见问法被误拒，而它们卡住的就是这几个字。
    "去今明这那该它其呢吗么了过各全历"
)

#: **组织形式后缀**：紧跟在一个已登记名字之后时，几乎一定还是同一家。
#: 「华鑫科技公司」「华鑫科技股份有限公司」与「华鑫科技」是同一个主体。
#:
#: ⚠️ **`集团` / `控股` / `国际` 刻意不在这里**：`X集团有限公司` 与
#: `X股份有限公司` 在中国常常是两个法人（未上市母公司 vs 上市子公司），
#: 那正是这道右边界要拦的东西。
_ORG_SUFFIXES = (
    "股份有限公司",
    "有限责任公司",
    "有限公司",
    "股份",
    "公司",
)


def _right_boundary_ok(q: str, end: int, registry) -> bool:
    """`q[end:]` 是不是一个合法的右边界。

    认不出就返回 `False`（拒答）—— fail-closed 的方向与本模块其余各处一致。
    """
    # 组织形式只消耗一次，之后仍须有合法边界，避免误认「华鑫科技股份控股」。
    for suffix in _ORG_SUFFIXES:
        if q.startswith(suffix, end):
            end += len(suffix)
            break
    if end >= len(q):
        return True
    ch = q[end]
    if not _is_ideograph(ch):
        return True
    if ch in _BOUNDARY_CHARS:
        return True
    if registry is None:
        # 拿不到别名表时**只认前两类**。宁可误拒，不可误答。
        return False
    # 🔴 靠别名表自己，不靠猜：剩下的文本是不是从一个注册别名开头的。
    tail = q[end:]
    return any(tail.startswith(a) for a in registry.by_alias)


def _match_entities(q: str, entity_names, registry=None):
    """题面里认得出哪几家公司。返回命中的名字列表，或 `_AMBIGUOUS_PREFIX`。

    🔴 **左边必须是边界。** 命中的名字紧挨着一个汉字时拒答 ——
    「**南**华鑫科技」里确实含有「华鑫科技」，但那几乎一定是另一家公司。
    2026-09-09 独立复核实测：修这一条之前，「南华鑫科技 2023 年的资产负债率」
    答出了华鑫科技的 0.55，页面上一句异常都没有。

    🔴 **右边也守了**（`N-70`，2026-09-10）。判据**不靠编一张修饰语词表** ——
    那正是本模块抬头警告过的错方向。右边界由**紧跟其后的那串是不是我们认得的东西**
    来确认，认不出就拒答：

    | 紧跟其后的 | 判定 | 例 |
    |---|---|---|
    | 非汉字（数字 / 标点 / 空白 / 句末） | 是边界 | 「贵州茅台2023年…」 |
    | 分隔用的虚词与连词（`_BOUNDARY_CHARS`） | 是边界 | 「贵州茅台**的**资产负债率」 |
    | **一个注册指标别名的开头** | 是边界 | 「华鑫科技**资产负债率**是多少」 |
    | 其余汉字 | **不是边界 ⇒ 拒答** | 「华鑫科技**集团**有限公司」 |

    最后一行就是 `N-70` 记的那个洞：`华鑫科技集团有限公司` 与 `华鑫科技`
    很可能是两家（母公司与上市子公司在中国常常分立），而拿前者的问题
    答出后者的数，又是一个「看起来完全正常的错数」。

    ⚠️ **这条会误拒一些问法**，例如「华鑫科技这家公司的毛利率」——
    `这` 既不是分隔词也不开不出别名。这是**刻意选的方向**：
    误拒还能用六位代码绕过去（拒答理由里就写着怎么绕），
    误答只会让人相信一个错数。两种错不对称，守更危险的那一侧。
    """
    mentions = _mentions(q, entity_names)
    命中 = list(dict.fromkeys(name for _, name in mentions))

    # 🔴 **先判「是不是两家」，再判「是不是只认出一截」。** 顺序反了会误伤：
    # 「华鑫科技**和**长风制造哪个高」里，「长风制造」左边紧挨着「和」——
    # 那是个连词，不是名字的一部分。2026-09-09 首版就是这么写的，
    # 一条已有的测试当场把它抓了出来。
    if len({str(entity_names[n]) for n in 命中 if entity_names[n]}) > 1:
        return 命中

    # 左边界。**分隔虚词不算越界** —— 2026-09-10 补：此前「2023**年**华鑫科技的
    # 毛利率」这类最常见的中文语序被误拒，卡住的就是一个「年」字，
    # 而它本来就在 `_BOUNDARY_CHARS` 里。两侧用同一张表，不再一边严一边松。
    if any(
        at > 0 and _is_ideograph(q[at - 1]) and q[at - 1] not in _BOUNDARY_CHARS
        for at, _ in mentions
    ):
        return _AMBIGUOUS_PREFIX
    # 右边界，判据见 docstring 那张表。
    if any(not _right_boundary_ok(q, at + len(n), registry) for at, n in mentions):
        return _AMBIGUOUS_SUFFIX
    return 命中


def parse_intent(question: str, registry: Registry, ask_model=None, entity_names=None):
    """题面 → `Intent`，或说明缺什么的 `Refusal`。

    `ask_model` 是一个 `(question) -> str` 的可调用对象，**由调用方注入**。
    本模块不 import 任何 LLM 客户端 —— `eval/llm_client.py` 顶部明写它
    「永远不会被系统臂导入」，那条边界在这里照样成立。

    `entity_names` 是 `简称 -> 六位代码` 的表，**同样由调用方注入**，
    来源是那份数据源自己（`FixtureSource.entity_names`）。
    🔴 **这一步不交给模型**：本模块第一条硬约束就是「能确定性解决的不交给模型」，
    而「简称 → 代码」是一次查表。拿模型去做查表，等于把一个确定性映射
    换成一个会错的映射。
    """
    q = " ".join(str(question).split())
    digest = _sha256(q)

    aliases, near = _alias_candidates(registry, q)
    # 分词空格也不能使「净资 产收益率」绕过近似匹配后交给模型定口径。
    # 只用无空格版本检查风险，不据此加一个题面里没有的命中。
    if not near and re.search(r"[一-鿿] [一-鿿]", q):
        _, near = _alias_candidates(registry, q.replace(" ", ""))
    if near:
        asked, have = near
        return Refusal(
            RefusalCode.METRIC_NOT_DEFINED,
            f"题面里的「{asked}」在语义层中没有对应的口径定义。"
            f"我们有的是「{have}」（{registry.by_alias[have]}）—— "
            f"它与「{asked}」不是同一个口径，不替提问者做这个判断。",
        )

    # ROE 的口径有加权平均与全面摊薄之分。裸缩写不能让模型代选，即使
    # 它给出的「加权平均净资产收益率」本身在表内。明确加权的别名仍照常处理。
    for acronym in re.finditer(r"(?<![A-Za-z_])ROE(?![A-Za-z_])", q, re.IGNORECASE):
        if not q[:acronym.start()].rstrip().endswith(("加权", "加权平均")):
            return Refusal(
                RefusalCode.METRIC_NOT_DEFINED,
                "ROE 有多种口径，本系统仅支持「加权平均净资产收益率」。请明确所用口径。",
            )
    if len({registry.by_alias[a] for a in aliases}) > 1:
        return Refusal(
            RefusalCode.INTENT_INCOMPLETE,
            "题面里出现多个指标：" + "、".join(dict.fromkeys(aliases)) + "。请一次问一个指标。",
        )

    if partial := sub_annual_period(q):
        return Refusal(
            RefusalCode.INTENT_INCOMPLETE,
            f"题面里的「{partial}」指向比年度更细的期间。本路径仅支持年度口径。",
        )

    scope_refusal = None
    if scope := separate_scope(q):
        scope_refusal = Refusal(
            RefusalCode.INTENT_INCOMPLETE,
            f"题面含有「{scope}」限定。现有合并报表数据不能用于核对单体或其他主体的口径。",
        )
        if not aliases:  # 不把未知的单体口径交给指标归一模型。
            return scope_refusal
    if other := period_marker(q):
        return Refusal(
            RefusalCode.INTENT_INCOMPLETE,
            f"题面含有「{other}」限定，不能直接取年报本期或期末值。请明确要核对的年度与时点。",
        )

    alias = max(aliases, key=len, default=None)
    source = "alias_table"
    if alias is None and ask_model is not None:
        # 模型只做归一，答案仍要过别名表。
        guess = " ".join(str(ask_model(q)).split())
        if guess and guess in registry.by_alias:
            alias, source = guess, "model"
    if alias is None:
        # ⚠️ **不要把整个问句贴在冒号后面。** `h2-02` 的盲审有两个人读成了
        # 「这一整句话被当成了指标名」，愣了几秒才明白意思。
        # 而问句**已经印在这一页顶上的「问的是什么」里了** —— 在理由里再贴一遍，
        # 除了制造那次误读之外没有任何作用。
        return Refusal(
            RefusalCode.METRIC_NOT_DEFINED,
            "这句话里没有我认得出的指标名。下面列着当时全部可用的叫法，"
            "你要问的那个不在里面。",
        )

    definition = registry.definitions.get(registry.by_alias[alias])
    if definition and (conflict := denominator_conflict(q, definition)):
        return Refusal(RefusalCode.INTENT_INCOMPLETE, conflict)

    entities = explicit_entities(q, entity_names, registry)
    periods = sorted({int(y) for y in _PERIOD.findall(q)})
    entity_source = "六位代码"

    # `N-65`：题面里没有六位代码时，再拿简称查一次表。
    # 顺序是**先代码后简称**，不是偏好问题：代码是唯一标识，简称会重名、会变更。
    if not entities and hasattr(entity_names, "items"):
        # `hasattr(items)` 而不是 `if entity_names`：调用方传了个列表进来时，
        # 旧写法会在 `entity_names[n]` 上抛 TypeError —— 而本模块的纪律是
        # **认不出就拒答**，不是崩。
        命中 = _match_entities(q, entity_names, registry)
        if 命中 is _AMBIGUOUS_SUFFIX:
            # 🔴 与左边界**分开措辞**：多出来的字在名字**后面**。
            # 说反方向的诊断比不给诊断更糟 —— 读者会照着去看名字前面。
            return Refusal(
                RefusalCode.INTENT_INCOMPLETE,
                "题面里那个公司名，我只认出了它的「一部分」 —— 它后面还连着别的字，"
                "很可能是另一家名字更长的公司（比如「…集团有限公司」与「…」"
                "常常是两个法人）。不猜。请给六位股票代码，或者把公司名单独隔开写。",
                source="intent:entity_table",
            )
        if 命中 is _AMBIGUOUS_PREFIX:
            # 🔴 独立复核（2026-09-09）实测出来的一个真危险：
            # 「**南**华鑫科技 2023 年的资产负债率」当时答出 0.55，
            # 认成了「华鑫科技」—— 正是 `intent.py` 抬头写的
            # 「一个看起来完全正常的错误答案」。
            return Refusal(
                RefusalCode.INTENT_INCOMPLETE,
                "题面里那个公司名，我只认出了它的「一部分」 —— 它前面还连着别的字，"
                "很可能是另一家名字更长的公司。不猜。请给六位股票代码，"
                "或者把公司名单独隔开写。",
                # `L-9` 的责任方标识：**是简称表这一环拒的**。
                # 证据页据此挂上「当时认得出哪些公司」那一节 —— 见 answer.py 的 `G4`。
                source="intent:entity_table",
            )
        # 代码取不到值的表项直接丢 —— 否则 `str(None)` 会变成一个
        # 叫「None」的主体，证据页上印「取的是 None 的 2023 年那一行」。
        codes = sorted({str(entity_names[n]) for n in 命中 if entity_names[n]})
        if len(codes) == 1:
            # 取**最长**的那个命中，不取字典里第一个 —— 顺序由合表顺序决定，
            # 不由任何人决定（`_near_miss` 的注释警告过同一个形状）。
            entity_source = "公司简称「" + max(命中, key=len) + "」"
            entities = codes
        elif len(codes) > 1:
            名单 = chr(12289).join(sorted(命中))
            return Refusal(
                RefusalCode.INTENT_INCOMPLETE,
                "题面里出现多家公司：" + 名单 + "。本路径只处理单主体，不替提问者选一家。",
            )

    # 保留简称边界处的原始诊断，如「某某有限公司子公司」不能归到某某。
    if scope_refusal is not None:
        return scope_refusal
    if not entities:
        # ⚠️ 措辞分两种。`h2-02` 的盲审有两个人被旧措辞误导过：
        # 题面里明明写着「华鑫科技」，而系统回「题面里没有主体」——
        # 读者会以为它连问的是哪家都没读出来。**缺的是代码，不是主体。**
        if entity_names:
            return Refusal(
                RefusalCode.INTENT_INCOMPLETE,
                "题面里没有认得出的公司。给一个六位股票代码，"
                "或者一个我们确实有数据的公司简称 —— 两样都没有时不猜。",
                # 同上：责任方是简称表。**这句话没有这一节就不可证伪** ——
                # 读者无从知道「认得出的」到底是哪几家（`G4`）。
                source="intent:entity_table",
            )
        return Refusal(RefusalCode.INTENT_INCOMPLETE, "题面里没有主体（六位股票代码）")
    if len(entities) > 1:
        return Refusal(
            RefusalCode.INTENT_INCOMPLETE,
            f"题面里出现多个主体：{chr(12289).join(entities)}。本路径只处理单主体，不取第一个。",
        )
    if not periods:
        return Refusal(RefusalCode.INTENT_INCOMPLETE, "题面里没有期间（形如「2023 年」）")
    if len(periods) > 1:
        years = chr(12289).join(str(y) for y in periods)
        # ⚠️ 旧措辞是「那是跨期比较，不是本路径的三元组」，而它**对其中一类是错的**
        # （`N-69`）：「2023 年的营业收入**比 2022 年**增长了多少」要的是**一个**
        # 同比数，第二个年份是**比较基准**，不是第二个查询期间 ——
        # 而同比类指标的定义**自己就知道**去取上期（只写一个年份照样算得出）。
        #
        # 这里**不去猜**是哪一类：判据只能是启发式的，而猜错的方向是
        # 「该拒答的时候答了」。⇒ 把两种读法都摆出来，并告诉提问者各自怎么办。
        return Refusal(
            RefusalCode.INTENT_INCOMPLETE,
            "题面里出现多个期间："
            + years
            + "。本路径一次只答一个期间的一个数，不替你挑一个。"
            + "如果你要的是这几年各一个数，那是跨期比较，本路径不做；"
            + "如果你要的是一个同比数，把基准年去掉再问一次 ——"
            + "同比类的指标自己会去取上期。",
        )

    return Intent(
        metric_id=registry.by_alias[alias],
        entity=entities[0],
        period=periods[0],
        question=q,
        question_sha256=digest,
        resolved_by={"metric": source, "entity": entity_source, "period": "题面年份"},
        matched_alias=alias,
    )
