"""分辨年报期间、非年度限定和数值区间，保持声明原文与数值位置。"""

from __future__ import annotations

import re

from .quantities import HEADING_UNIT


#: 单独的四位数可能是金额、条号或准则版本。并列年份允许共用末尾的「年」。
_PERIOD = re.compile(
    r"(?<!\d)((?:19|20)\d{2})(?:\s*年|(?=\s*[-–—~至到、和与及或]\s*(?:19|20)\d{2}\s*年))"
)

# 先识别完整年度区间，再检查剩余的季度和月份，避免把 1 至 12 月误判成月报。
_DATE_YEAR = r"(?:\d{4}\s*[年./-]\s*)?"
# 不能从 07/01-12/31 的日号 01 起认出「全年」。
_DATE_START = r"(?<![\d./~～—–至到-])"
YEAR_SPAN = re.compile(
    rf"{_DATE_START}{_DATE_YEAR}0?1(?:[月./-]0?1日?|月)?\s*[-~～—–至到]\s*"
    rf"{_DATE_YEAR}12(?:[月./-]31日?|月)(?!\d)"
)
CLOSING_DATE = re.compile(rf"{_DATE_START}{_DATE_YEAR}12[月./-]31日?(?!\d)")


_MONTH_DAY = r"(?:0?[1-9]|1[0-2])\s*{sep}\s*(?:0?[1-9]|[12][0-9]|3[01])(?!\d)"
_NUMERIC_DATE = _MONTH_DAY.format(sep=r"[-/]")
_DOTTED_DATE = _MONTH_DAY.format(sep=r"\.")
_SUB_ANNUAL = re.compile(
    r"(?:[前第]\s*)?[一二三四1-4]\s*季[度报]?|季度|季报|[上下]?半年|中期(?!间费用)|中报"
    r"|(?:前\s*)?[0-9一二三四五六七八九十]{1,2}\s*个?月|月度|月报|月末|月初"
    r"|(?<![a-z])(?:Q\s*[1-4]|H\s*[12])(?!\d)"
    r"|(?<![a-z\d])(?:[1-4]\s*Q|[12]\s*H)(?=FY|[^a-z]|$)"
    rf"|(?<!\d){_NUMERIC_DATE}"
    rf"|(?<!\d)(?:19|20)\d{{2}}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])(?!\d|(?:\.\d+)?\s*{HEADING_UNIT})"
    # 1.23 也可能是金额或比率。点分日期需要年份、区间或明确的日历提示。
    rf"|(?<!\d)(?:\d{{4}}\.{_DOTTED_DATE}|{_DOTTED_DATE}\s*[-~～—–至到]\s*(?:\d{{4}}\.)?{_DOTTED_DATE})"
    rf"|(?:截至|截止至?)\s*{_DOTTED_DATE}|(?<!\d){_DOTTED_DATE}(?=\s*[日止])"
    rf"|年\s*(?=0){_DOTTED_DATE}(?!\s*{HEADING_UNIT})",
    re.IGNORECASE,
)
_WIDTH = str.maketrans("０１２３４５６７８９ＱｑＨｈ／－．", "0123456789QqHh/-.")


# 只有出现明确计量单位时才能把 4-5 或 4.1至4.7 当作数量区间排除。
_QUANTITY_RANGE = re.compile(
    rf"(?<![\d.])\d+(?:\.\d+)?\s*[-~～—–至到]\s*\d+(?:\.\d+)?\s*{HEADING_UNIT}",
    re.IGNORECASE,
)
_UNIT_SUFFIX = re.compile(r"\s*" + HEADING_UNIT, re.IGNORECASE)


def mask_annual_dates(text: str) -> str:
    """只遮掉与题面明确年份一致的完整公历年度及年末日期，不自行补足年份。"""
    years = set(_PERIOD.findall(text))
    if len(years) != 1:
        return text

    def matched_date(match: re.Match) -> str:
        # 允许日期中的空格，但不能从「07 / 01-12/31」的中间截出一个年度。
        if text[:match.start()].rstrip().endswith(tuple("./~～—–至到-")):
            return match.group()
        written = set(re.findall(r"\d{4}", match.group()))
        if not written <= years or _UNIT_SUFFIX.match(text, match.end()):
            return match.group()
        if match.re is CLOSING_DATE and (not written or re.search(r"年\s*12\.31$", match.group())):
            return match.group()
        return "▧" * len(match.group())

    return CLOSING_DATE.sub(matched_date, YEAR_SPAN.sub(matched_date, text))


def sub_annual_period(text: str) -> str | None:
    """提问和核查均不能将非年度数据当作全年数据。"""
    masked = mask_annual_dates(text.translate(_WIDTH))
    masked = _QUANTITY_RANGE.sub(lambda m: "▧" * len(m.group()), masked)
    match = _SUB_ANNUAL.search(masked)
    return text[match.start():match.end()] if match else None


def column_is_partial(rest: str) -> bool:
    """列头中的年末日期和完整区间按所属报表分别去除，不套用题面豁免。"""
    return bool(_SUB_ANNUAL.search(rest.translate(_WIDTH)))
