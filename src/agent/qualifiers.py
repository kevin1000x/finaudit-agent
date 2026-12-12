"""识别题面中会改变取数的限定。只拒绝无法核对的口径，不据此改选指标或公式。"""

from __future__ import annotations

import re

from extractor.formula import BinOp, Ref, parse_formula
from semantic_layer.definition import MetricDefinition


# 相对时间可能与年报年份同时出现。「2023 年报披露的上年」不可取 2023 年本期列。
PERIOD_WORDS = (
    "上年同期", "去年同期",
    *(
        prefix + span
        for prefix in ("上一个", "前一个", "下一个", "上个", "下个", "上一", "前一", "下一")
        for span in (
            "会计年度", "会计期间", "会计期", "报告年度", "报告期间", "报告期",
            "财政年度", "财务年度", "财年", "年度", "年", "期",
        )
    ),
    "上报告期", "下报告期", "上财年", "下财年",
    "上年", "去年", "前年", "今年", "明年", "次年", "下年", "往年",
    "前期末", "同期", "上期", "下期", "次期", "期初", "年初",
    "上个月", "下个月", "上月", "下月", "本月", "次月",
)
# 只排除跨词界的匹配。「合并口径下期末余额」可指本年末，
# 「合并口径下期流动比率」则不能据此消掉「下期」。
_NOT_RELATIVE = re.compile(
    r"[本此首]次(?=年度?报|期间费用)|口径下(?=年[末度报]|期末|期间费用)|当前(?=期末)"
)
_SCOPE = re.compile(r"母公司|子公司|单体|个别(?:财务)?报表|非合并|未合并|不合并")
_ATTRIBUTION = re.compile(r"归属(?:于)?母公司(?:所有者|股东)?")
_BASIS_MARKER = re.compile(r"分母|营业总收入")


def period_marker(text: str) -> str | None:
    compact = _NOT_RELATIVE.sub(" ", "".join(text.split()))
    return next((word for word in PERIOD_WORDS if word in compact), None)


def separate_scope(text: str) -> str | None:
    """「归属于母公司股东」限定利润归属，不指向母公司单体报表。"""
    match = _SCOPE.search(_ATTRIBUTION.sub("", "".join(text.split())))
    return match.group() if match else None


def basis_marker(text: str) -> str | None:
    match = _BASIS_MARKER.search("".join(text.split()))
    return match.group() if match else None


def _denominator(definition: MetricDefinition) -> str | None:
    """只核对注册公式最外层除法的单字段分母，按定义的报表行名比对。"""
    try:
        tree = parse_formula(definition.formula or "")
    except ValueError:
        return None
    if isinstance(tree, BinOp) and tree.op == "/" and isinstance(tree.right, Ref):
        for field in definition.source_fields:
            if field.id == tree.right.path and field.line_item:
                return field.line_item.partition("——")[0].strip()
    return None


def _explicit(text: str, label: str) -> str | None:
    # 两边都查，避免把「非流动负债合计」当成「流动负债合计」或漏掉「营业收入净额」。
    item = re.escape(label)
    matched = re.search(
        rf"(?:^|[年度的（(，,])((?:以|用|按|把|将|采用)?{item}(?:为|作为|作|当作)分母)"
        rf"|(分母(?:为|是|用|取|采用|[:：=]){item})(?=$|[）)。！？?])",
        text,
    )
    return (matched[1] or matched[2]) if matched else None


def heading_basis(text: str, registry) -> str | None:
    """只传递明确的行项目限定，不能把标题里的公司、年份或其他内容重新拼进下一条。"""
    if not basis_marker(text):
        return None
    compact = "".join(text.split())
    if "分母" not in compact:
        return "营业总收入"
    if compact.count("分母") == 1 and "营业总收入" not in compact:
        for definition in registry.definitions.values():
            label = _denominator(definition)
            if label and (phrase := _explicit(compact, label)):
                return phrase
    # 未确认的分母保留标记，不猜行名。单独括起后不会与下一段的文字连成合法分母。
    return "分母"


def denominator_conflict(text: str, definition: MetricDefinition) -> str | None:
    if not basis_marker(text):
        return None
    compact = "".join(text.split())
    label = _denominator(definition)
    if label == "营业收入" and "营业总收入" in compact:
        return f"「{definition.display_name}」定义的分母是「营业收入」，不能改用「营业总收入」。"
    if "分母" not in compact:
        return None
    if not label:
        return f"不能从「{definition.display_name}」的登记公式确认题面指定的分母。"
    if compact.count("分母") == 1 and _explicit(compact, label):
        return None
    return f"「{definition.display_name}」的登记分母是「{label}」。题面指定的分母与它不一致或无法确认。"
