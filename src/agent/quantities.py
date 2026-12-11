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
UNIT_PATTERN = "(?:" + "|".join(
    re.escape(unit) + (UNIT_END if unit in {"亿", "万", "股", "天", "人", "元"} else "")
    for unit in _UNITS
) + ")"
# 跨行或分隔的复合币种单位仍属于前一个数，不可拆成两条声明。
SPLIT_CURRENCY = re.compile(
    r"(?<=\d)(万|亿)\s+(?=(?:" + "|".join([*_CURRENCIES, "元", "人民币"]) + ")" + UNIT_END + ")",
    re.IGNORECASE,
)
