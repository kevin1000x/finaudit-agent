"""声明的单位与倍率。问答、金额遮罩、跨行断句与比较使用同一套单位。"""

import re
from decimal import Decimal

AMOUNT = {
    "元": Decimal(1), "千元": Decimal(1000), "万元": Decimal(10000),
    "万": Decimal(10000), "百万元": Decimal(1_000_000),
    "亿": Decimal(100_000_000), "亿元": Decimal(100_000_000),
}
SCALE = {
    **AMOUNT,
    None: Decimal(1), "天": Decimal(1), "次": Decimal(1), "倍": Decimal(1),
    "%": Decimal("0.01"), "％": Decimal("0.01"), "‰": Decimal("0.001"),
    "个百分点": Decimal("0.01"), "百分点": Decimal("0.01"),
}
# 也识别常见但无法换算的单位，避免把「万美元」读成「万」去比人民币。
_UNITS = sorted(
    [u for u in SCALE if u] +
    ["股", "万股", "亿股", "美元", "万美元", "亿美元", "港元", "万港元", "亿港元",
     "欧元", "日元", "基点", "bps", "bp", "元/股", "吨", "万吨", "人", "万人"],
    key=len, reverse=True,
)

# 「600309 万华化学」和「600519 股票」中的数字仍为股票代码。
_BOUNDARIES = {"万": r"万(?=[^一-鿿]|以[上下内外]|$)", "亿": r"亿(?=[^一-鿿]|以[上下内外]|$)",
               "股": r"股(?!票)"}
UNIT_PATTERN = "(?:" + "|".join(_BOUNDARIES.get(u, re.escape(u)) for u in _UNITS) + ")"
