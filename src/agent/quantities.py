"""声明的单位与倍率。问答、金额遮罩、跨行断句与比较使用同一套单位。"""

import re
from dataclasses import dataclass
from decimal import Decimal

#: 数前的正负号。**判断「数前有没有符号」的地方都用这一份**（`N-103`）：
#: 原先各处各写一份 `-−－负+`，「﹣」「＋」「﹢」这些复制粘贴来的字形没收进去，
#: 符号就被丢掉，「﹣50.6%」被当成 50.6% 判成一致；而判「变动」的那一处同样不认，
#: 「变动﹣91.96%」也被当成水平值去比。破折号、±、会计括号不在这里 —— 它们让正负
#: 不明，见下面的 `UNCLEAR_SIGNS`。`-` 必须排第一，放进字符类才是字面量。
SIGNS = "-−－﹣负+＋﹢"
#: 紧挨在数前、或在「百分之」这类比例词前时让正负不明的字符：再来一个正负号（双重符号，
#: 「负-50.6%」）、各种破折号（「–50.6%」可能是负号，也可能是破折号）、± / ∓、会计括号的
#: 左半边（「(50.6%)」在报表里常表示负数）。`verify._UNCLEAR_SIGN` 管裸数，`ratio_prefix`
#: 管比例词，两处共用这一份（`N-104`）。仍以 `-` 开头，放进字符类才是字面量。
UNCLEAR_SIGNS = SIGNS + "‐‑‒–—―﹘±∓(（"

AMOUNT_METRICS = frozenset({
    "free_cash_flow", "net_working_capital", "net_profit_attributable_excl_nonrecurring",
})

AMOUNT = {
    "元": Decimal(1), "千元": Decimal(1000), "万元": Decimal(10000),
    "万": Decimal(10000), "百万元": Decimal(1_000_000),
    "亿": Decimal(100_000_000), "亿元": Decimal(100_000_000),
}
for _unit, _scale in tuple(AMOUNT.items()):
    AMOUNT[_unit + "人民币"] = AMOUNT["人民币" + _unit] = _scale
AMOUNT["人民币"] = Decimal(1)
RATIOS = {
    "%": Decimal("0.01"), "％": Decimal("0.01"), "‰": Decimal("0.001"),
    "‱": Decimal("0.0001"), "成": Decimal("0.1"), "倍": Decimal(1),
}
SCALE = {
    **AMOUNT, **RATIOS,
    None: Decimal(1), "天": Decimal(1), "次": Decimal(1),
    "个百分点": Decimal("0.01"), "百分点": Decimal("0.01"),
}
# 只用于拒绝未经换算的数，不据此选汇率或改算指标。
_CURRENCIES = (
    "美元", "美金", "港元", "港币", "欧元", "日元", "日圆", "英镑", "韩元", "澳元", "加元",
    "新加坡元", "新台币", "台币", "瑞士法郎", "卢布", "印度卢比", "泰铢",
    "USD", "HKD", "EUR", "JPY", "GBP", "KRW", "AUD", "CAD", "SGD", "TWD", "CHF", "RUB",
    "INR", "THB", "US$", "HK$", "A$", "C$", "$", "＄", "€", "£", "￡", "₩", "₽", "₹",
)


# PDF 文本层可能在同一币种内插入空白。英文代码需完整，如 USDA 不是 USD。
def _spaced(name: str) -> str:
    def letter(c):
        return f"[{c}{chr(ord(c) + 0xfee0)}]" if "A" <= c <= "Z" else re.escape(c)
    tail = r"(?![a-zａ-ｚ])(?:\s*[$＄])?" if name.isalpha() and name.isascii() else ""
    return r"\s*".join(map(letter, name)) + tail


_FX = "(?:" + "|".join(map(_spaced, _CURRENCIES)) + ")"
_MULTIPLE = r"(?:百万|[千万亿])?"
_FX_UNIT = r"(?:(?:百万|[千万亿])\s*)?" + _FX
_OTHER = [
    "股", "万股", "亿股", "基点", "bps", "bp", "pct", "元/股", "吨", "万吨", "人", "万人",
    "折", "成半", "成多", "个点",
]
_UNITS = sorted([u for u in SCALE if u] + _OTHER, key=len, reverse=True)
# 「600309 万华化学」与「600519 股票」中的数字仍为代码。
UNIT_END = r"(?=[^一-鿿]|以[上下内外]|左右|上下|附近|不等|之间|整|$)"


# 只有六位代码后和新行开头的单字才可能是公司名首字。行内数值后的
# 「元」「万」等即使后面接着一句中文也要保留。完整币种优先于前缀。
def _pattern(*, heading: bool) -> str:
    alternatives = [_FX_UNIT + (UNIT_END if heading else "")]
    for unit in _UNITS:
        token = re.escape(unit)
        if unit in AMOUNT:
            token = r"\s*".join(unit).replace(r"人\s*民\s*币", r"(?:人\s*民\s*币|CNY|RMB)")
        elif unit in {"pct", "bp", "bps"}:
            token = _spaced(unit.upper())
        elif unit in {"个百分点", "百分点", "基点", "个点", "成半", "成多"}:
            token = r"\s*".join(unit)
        if unit in {"成", "折"} or (heading and unit in {"亿", "万", "股", "天", "人", "元", "次", "倍"}):
            token += UNIT_END
        alternatives.append(token)
    return "(?:" + "|".join(alternatives) + ")"


UNIT_PATTERN = _pattern(heading=False)
HEADING_UNIT = _pattern(heading=True)

_CURRENCY = re.compile(r"(?<![a-zａ-ｚ])" + _FX, re.IGNORECASE)
_YUAN = r"(?:人民币|(?<![a-z])(?:CNY|RMB)(?![a-z])|[￥¥])"
_PREFIX = re.compile(rf"(?<![a-zａ-ｚ])(?:{_FX}|{_YUAN})\s*$", re.IGNORECASE)
_LABEL = r"(?:(?:金额|货币)?单位|币种|币别|货币)[:：为=]?"
_PRICING = r"(?:计价|计|折算|结算)"
_CURRENCY_NOTE = rf"[（(](?:{_LABEL}|折合|折算为|以|按)?({_FX_UNIT}){_PRICING}?[）)]"
# 字段标题、数字前后及括号内的币种才是限定。「美元汇率波动」不是单位标题。
_TAG = re.compile(
    rf"{_LABEL}({_FX_UNIT})|{_CURRENCY_NOTE}|(?:以|按)({_FX})(?={_PRICING})|^({_FX_UNIT})$",
    re.IGNORECASE,
)
_AMOUNT = re.compile(
    # 「亿元 美元汇率稳定」里的第二个币种修饰汇率。「亿元 美元计价」仍有币种冲突。
    rf"\d{_MULTIPLE}({_FX})|\d{_MULTIPLE}元({_FX})(?!汇率)"
    rf"|(?<![a-zａ-ｚ])({_FX})(?=(?:为|是|约为?|:|：|=)?[{SIGNS}]?[\d.．])",
    re.IGNORECASE,
)
_RMB = re.compile(
    rf"(?:{_LABEL}|\d{_MULTIPLE}元?){_YUAN}|[（(]{_YUAN}[）)]|^{_YUAN}元?$"
    rf"|{_YUAN}(?=[{SIGNS}]?\d)|(?:以|按){_YUAN}(?=计|结算)", re.IGNORECASE,
)


def currency_prefix(text: str, at: int) -> bool:
    """'USD 600309' 的六位数也不能作为下一条声明的股票代码。"""
    return bool(_PREFIX.search(text[max(0, at - 20):at]))


# 数字后紧跟的单位由 UNIT_PATTERN 识别。这里另查列标题与括号内标明的单位。
# 对金额保留原来的末位精度，不能将币种旁的「亿元」略读成「元」。
_YUAN_SCALE = "(?:" + "|".join(sorted((u for u in AMOUNT if u != "人民币"), key=len, reverse=True)) + ")"
_SCALE_ONLY = re.compile(rf"[（(]?(?:{_LABEL}|以)?({_YUAN_SCALE})计?(?:[（(]人民币[）)])?[）)]?")
# 表头常把「单位：万元 币种：人民币」并排印出。去掉空白后，下一列标签也是单位的右边界。
_HEADER_VALUE = rf"(?:{_YUAN_SCALE}|{_FX_UNIT}|{_YUAN})"
_HEADING = re.compile(
    rf"[（(]?(?:{_LABEL}{_HEADER_VALUE}[，,；;]?)?(?:{_LABEL})?{_HEADER_VALUE}[）)]?", re.IGNORECASE,
)
_SCALE_LABEL = re.compile(
    rf"(?:{_LABEL}|[（(](?:{_LABEL}|以)?)({_YUAN_SCALE})(?=计?(?:[（）()，,；;\d]|{_LABEL}|$))"
)
_AMOUNT_IN_PARENS = re.compile(rf"\s*[（(](?:{_LABEL})?{_YUAN_SCALE}[）)]")
_COMPOUND = re.compile(
    r"(?:百万元?|[千万亿]?元|[万亿])(?:人民币)?(?:[/／]|每)[\u4e00-\u9fffA-Za-z]"
    r"|(?:[万亿][万亿]|[十千][万亿]|百亿)元?"
)


def normalize_unit(text: str) -> str:
    return re.sub(r"RMB|CNY", "人民币", "".join(text.split()), flags=re.IGNORECASE)


def amount_labels(text: str) -> tuple[str, ...]:
    compact = normalize_unit(text)
    if only := _SCALE_ONLY.fullmatch(compact):
        return (only[1],)
    return tuple(dict.fromkeys(m[1] for m in _SCALE_LABEL.finditer(compact)))


# 比例标题与口语前缀分开。标题能作用于同一列，前缀只作用于紧跟的一个数。
_RATE = r"(?:[%％‰‱倍]|百分比|百分数|千分比|万分比|个百分点|百分点|基点|pct|bps?)"
_RATE_HEAD = r"(?:(?:比例)?单位[:：为是=]?)"
_RATE_ONLY = re.compile(rf"[（(]?{_RATE_HEAD}?({_RATE})[）)]?", re.I)
_RATE_IN_PARENS = re.compile(rf"[（(]{_RATE_HEAD}?{_RATE}[）)]", re.I)
_RATE_LABEL = re.compile(rf"(?:[（(]{_RATE_HEAD}?|{_RATE_HEAD})({_RATE})", re.I)
# 比例词前缀只收 `SIGNS` 里的正负号。破折号、±、括号或第二个符号出现在比例词之前时，
# 与出现在裸数之前一样按正负不明拒判（`N-104`，2026-12-17 操作者裁定）。原先「–百分之」
# 按负号读、判「不一致」，而「—百分之」「±百分之」的那个字符被跳过，按正数判成「一致」。
_RATE_PREFIX = re.compile(rf"([{SIGNS}](?:\s*的)?\s*)?([百千万])\s*分\s*之\s*$")
_UNCLEAR_BEFORE_RATE = re.compile(rf"[{UNCLEAR_SIGNS}]的?$")
_RATE_CHANGE = re.compile(rf"[（(]{_RATE_HEAD}?{_RATE}[）)]|[百千万]分之", re.I)
_RATE_CONFLICT = re.compile(
    r"[\d.．](?:[%％‰‱]|成|倍)(?:[%％‰‱元倍]|万元|亿元)"
    r"|(?:[%％‰‱][、/／或]|[、/／或][%％‰‱])"
)
_SYMBOLS = {"百分比": "%", "百分数": "%", "千分比": "‰", "万分比": "‱"}


def parenthetical_unit(text: str, at: int) -> bool:
    after = normalize_unit(text[at:at + 32])
    return bool(_AMOUNT_IN_PARENS.match(after) or _RATE_IN_PARENS.match(after))


def ratio_heading(text: str) -> bool:
    return bool(_RATE_ONLY.fullmatch("".join(text.split())))


def ratio_labels(text: str) -> tuple[str, ...]:
    compact = "".join(text.split())
    only = _RATE_ONLY.fullmatch(compact)
    labels = [only] if only else _RATE_LABEL.finditer(compact)
    return tuple(dict.fromkeys(_SYMBOLS.get(m[1], m[1]) for m in labels))


def comparison_text(text: str) -> str:
    """把「变动百分之…」等还原到现有的变动、阈值检查，只在检查副本中移除单位。"""
    return _RATE_CHANGE.sub("", "".join(text.split()))


def compound_ratio(text: str) -> bool:
    return bool(_RATE_CONFLICT.search("".join(text.split())))


@dataclass(frozen=True)
class RatioPrefix:
    start: int
    symbol: str
    sign: str
    conflict: bool
    #: 比例词（或它前面那个正负号）之前紧挨着 `UNCLEAR_SIGNS` 里的字符：正负不明，不取这个数。
    unclear: bool


def ratio_prefix(text: str, at: int) -> RatioPrefix | None:
    """匹配数值的直接前缀，保留「负百分之」等完整原文的位置。"""
    left = max(0, at - 32)
    before = text[left:at].translate({0x200B: 32, 0x200D: 32, 0x2060: 32})
    match = _RATE_PREFIX.search(before)
    if not match:
        return None
    sign = match[1][0] if match[1] else ""
    symbol = {"百": "%", "千": "‰", "万": "‱"}[match[2]]
    prior = "".join(before[:match.start()].split())
    conflict = bool(re.search(r"(?:[十百千万亿]|分之|%)$", prior))
    unclear = bool(_UNCLEAR_BEFORE_RATE.search(prior))
    return RatioPrefix(left + match.start(), symbol, sign, conflict, unclear)


def compound_amount(text: str) -> bool:
    """未建模的复合倍率或分母，不能用单位前缀核查。"""
    return bool(_COMPOUND.search(normalize_unit(text)))


def currency_heading(text: str) -> bool:
    compact = normalize_unit(text)
    return bool(_HEADING.fullmatch(compact) or _SCALE_ONLY.fullmatch(compact))


def declares_yuan(text: str) -> bool:
    return bool(_RMB.search("".join(text.split())))


def currency_note(text: str) -> bool:
    """完整的计价说明，不能容纳提到外币的其他内容。"""
    return bool(re.fullmatch(_CURRENCY_NOTE, f"（{text}）", re.IGNORECASE))


def foreign_currency(text: str, *, heading: bool = False) -> str | None:
    compact = "".join(text.split())
    match = _TAG.search(compact)
    if not match and not heading:
        match = _AMOUNT.search(compact)
    return match[match.lastindex] if match else None


@dataclass(frozen=True)
class ColumnLabels:
    """表头中的单位。只有整行已识别时才能用于换算，否则只用于区分六位数和代码。"""

    units: tuple[str, ...] = ()
    ratios: tuple[str, ...] = ()
    complete: bool = False
    currency: str | None = None
    yuan: bool = False

    @classmethod
    def parse(cls, text: str, parts: list[str]) -> "ColumnLabels":
        if not parts:
            return cls()
        if not all(ratio_heading(p) or currency_heading(p) for p in parts):
            return cls(
                amount_labels(text), ratio_labels(text), False,
                foreign_currency(text, heading=True), declares_yuan(text),
            )
        units = tuple(dict.fromkeys(u for p in parts for u in amount_labels(p)))
        ratios = tuple(dict.fromkeys(r for p in parts for r in ratio_labels(p)))
        currency = next((fx for p in parts if (fx := foreign_currency(p, heading=True))), None)
        return cls(units, ratios, True, currency, any(declares_yuan(p) for p in parts))

    def note_units(self, hints: dict[str, str]) -> None:
        if self.units:
            hints["amount"] = self.units[0]
        elif self.currency or self.yuan:
            hints["amount"] = self.currency or "人民币"
        if self.ratios:
            hints["ratio"] = self.ratios[0]


@dataclass
class UnitHeading:
    """同一主体、年度的单位标题。金额和比例分别继承，只用于比较。"""

    currency: str | None = None
    yuan: bool = False
    units: tuple[str, ...] = ()
    ratios: tuple[str, ...] = ()
    unsupported_amount: bool = False
    unsupported_ratio: bool = False
    entity: str | None = None
    period: int | None = None

    def advance(self, text, entity, period, *, column: ColumnLabels | None) -> None:
        # 注释或暂时无法识别的主体不表示换公司。
        if (
            (self.entity is not None and isinstance(entity, str) and entity != self.entity)
            or (self.period is not None and isinstance(period, int) and period != self.period)
        ):
            self.currency, self.units, self.ratios = None, (), ()
            self.unsupported_amount = self.unsupported_ratio = False
            self.yuan = False
            self.entity = self.period = None
        if column is None:
            if self.currency and declares_yuan(text):
                self.currency = None
        else:
            if column.complete and column.yuan:
                self.currency = None
                self.yuan = True
            if column.ratios:
                self.ratios = column.ratios
                self.unsupported_ratio = not column.complete
            # 外币或复合单位即使不构成完整表头，也不能作为可换算的人民币金额放行。
            if currency := column.currency or foreign_currency(text, heading=True):
                self.currency = currency
                self.yuan = False
            compound = compound_amount(text)
            if column.units or compound:
                self.units = column.units
                self.unsupported_amount = compound or not column.complete

    def bind(self, entity, period) -> None:
        if self.currency or self.yuan or self.units or self.ratios or self.unsupported_amount:
            if isinstance(entity, str):
                self.entity = entity
            if isinstance(period, int):
                self.period = period


# 只在单位已经开始或有明确币种时拼接，避免把「万华化学」等公司标题吸入前一条。
_SUFFIX_BREAK = re.compile(
    rf"(?<=\d)\n(?=[（(]\s*{_RATE_HEAD}?\s*{_RATE}\s*[）)](?:$|[。；;，]))"
    rf"|(?<=[万亿元])\n(?=(?:{_FX}|人民币|元){UNIT_END})"
    rf"|(?<=[\d万亿元])\n(?={_CURRENCY_NOTE})"
    rf"|(?<=\d)\n(?=[（(](?:{_LABEL})?{_YUAN_SCALE}[）)](?:$|[。；;，]))", re.IGNORECASE,
)
_PREFIX_BREAK = re.compile(
    rf"(?<![a-zａ-ｚ:：])({_FX})\n(?=[{SIGNS}]?(?!\d{{6}}(?!\d)|(?:19|20)\d{{2}}年)\d)", re.IGNORECASE,
)


def join_currency_lines(text: str) -> str:
    if "\n" not in text:
        return text
    text = _CURRENCY.sub(lambda m: m.group().replace("\n", " "), text)
    text = _SUFFIX_BREAK.sub(" ", text)
    return _PREFIX_BREAK.sub(r"\1 ", text)
