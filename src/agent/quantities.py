"""声明的单位与倍率。问答、金额遮罩、跨行断句与比较使用同一套单位。"""

import re
from decimal import Decimal

AMOUNT = {
    "元": Decimal(1), "千元": Decimal(1000), "万元": Decimal(10000),
    "万": Decimal(10000), "百万元": Decimal(1_000_000),
    "亿": Decimal(100_000_000), "亿元": Decimal(100_000_000),
}
AMOUNT.update({prefix + "人民币": scale for prefix, scale in AMOUNT.items()})
AMOUNT["人民币"] = Decimal(1)
SCALE = {
    **AMOUNT,
    None: Decimal(1), "天": Decimal(1), "次": Decimal(1), "倍": Decimal(1),
    "%": Decimal("0.01"), "％": Decimal("0.01"), "‰": Decimal("0.001"),
    "个百分点": Decimal("0.01"), "百分点": Decimal("0.01"),
}
# 也识别常见但无法换算的单位，避免把「万美元」读成「万」去比人民币。
_CURRENCIES = ("美元", "美金", "港元", "港币", "欧元", "日元", "英镑", "USD", "HKD", "EUR")
_VALID_UNITS = [u for u in SCALE if u]
_FOREIGN = [prefix + currency for currency in _CURRENCIES for prefix in ("", "万", "亿", "百万")]
_OTHER = ["股", "万股", "亿股", "基点", "bps", "bp", "元/股", "吨", "万吨", "人", "万人"]
_UNITS = sorted(_VALID_UNITS + _FOREIGN + _OTHER, key=len, reverse=True)
# 「600309 万华化学」与「600519 股票」中的数字仍为代码。
UNIT_END = r"(?=[^一-鿿]|以[上下内外]|左右|上下|附近|不等|之间|整|$)"

# 只有六位代码后和新行开头的单字才可能是公司名首字。行内数值后的
# 「元」「万」等即使后面接着一句中文也要保留。完整币种优先于前缀。
def _pattern(*, heading: bool) -> str:
    alternatives = []
    for unit in _UNITS:
        token = re.escape(unit)
        if unit[0] in "万亿" and unit[1:] in (*_CURRENCIES, "人民币", "元"):
            token = unit[0] + r"\s*" + token[1:]
        if heading and unit in {"亿", "万", "股", "天", "人", "元", "次", "倍"}:
            token += UNIT_END
        alternatives.append(token)
    return "(?:" + "|".join(alternatives) + ")"


UNIT_PATTERN = _pattern(heading=False)
HEADING_UNIT = _pattern(heading=True)
# 避免把公司新行吸进上一条数字。此处只连接已经开始的币种后半段。
SPLIT_CURRENCY = re.compile(
    r"(\d *[万亿])\n(?=(?:" + "|".join([*_CURRENCIES, "人民币"]) + r"|元" + UNIT_END + "))",
    re.IGNORECASE,
)
