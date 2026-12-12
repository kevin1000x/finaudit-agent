"""识别题面中会改变取数的限定。只拒绝无法核对的口径，不据此改选指标或公式。"""

from __future__ import annotations

import re

from extractor.formula import BinOp, Ref, parse_formula
from semantic_layer.definition import MetricDefinition
from .quantities import currency_heading, currency_note, ratio_heading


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
_PEERS = re.compile(
    r"(?:同行业?|同业|行业|业内|板块|可比公司)(?:"
    r"(?:的)?(?:加权)?(?:平均(?:值|水平)?|均值|中位数?|整体)"
    r"|[\u4e00-\u9fff]{1,12}(?:均值|中位数))"
)
_ATTRIBUTION = re.compile(r"归属(?:于)?母公司(?:所有者|股东)?")
_BASIS_MARKER = re.compile(r"分母|营业总收入")


def period_marker(text: str) -> str | None:
    compact = _NOT_RELATIVE.sub(" ", "".join(text.split()))
    return next((word for word in PERIOD_WORDS if word in compact), None)


def separate_scope(text: str) -> str | None:
    """「归属于母公司股东」限定利润归属，不指向母公司单体报表。"""
    compact = _ATTRIBUTION.sub("", "".join(text.split()))
    match = _SCOPE.search(compact) or _PEERS.search(compact)
    return match.group() if match else None


# 程序可以按代码定位到一份年报，但不能据此确认题面中附带的另一家公司。
# 仅核对明确成对的代码与名称、题面括注。不把提问的整段前缀当作名称。
_LETTER = r"[A-Za-zＡ-Ｚａ-ｚ\u4e00-\u9fff]"
_PAIR = re.compile(
    rf"(?<!{_LETTER})({_LETTER}{{2,}})\s*[（(]\s*(?:(?:股票|证券)?代码\s*[:：]?\s*)?"
    r"(?:(?:SH|SZ|BJ)\.?\s*)?(\d{6})(?:\.(?:SH|SZ|BJ))?\s*(?=[）)，,])", re.I,
)
_NAME_NOTE = re.compile(rf"{_LETTER}{{2,}}")
_PROMPT = re.compile(r"^(?:请问|请|帮我|查询|核对|核查|分析|关于|年)+")
_DISCLOSURE = re.compile(
    r"(?:本年末|本期末|期末|年末|本年度|本年|本期|报告期末|本报告期末)(?:实际)?(?:余额|数|值)?"
    r"|合并(?:财务)?报表数据|归母|综合|按合并口径|合并数"
    r"|(?:详见)?(?:(?:19|20)\d{2})?(?:年报|年度报告)(?:披露|数据)?"
)
_ANNUAL_NOTES = {
    "合并", "合并口径", "合并报表", "合并资产负债表", "合并利润表", "合并现金流量表",
    "合并财务报表", "合并报表口径", "合并口径下",
    "年报", "本次年度报告", "报告期末", "本报告期", "本报告期末", "年末", "本年末",
    "报告期", "报告期内", "本年度", "本年", "本期", "当期", "本期数", "期末", "全年",
    "本公司", "该公司", "公司", "无变动", "合并范围变动后", "没有明显变化",
    "约数", "四舍五入", "约",
}


def is_display_note(part: str) -> bool:
    """只接受完整的报表口径或数值展示说明，不能包含公司、代码、期间切换。"""
    return part in _ANNUAL_NOTES or bool(_DISCLOSURE.fullmatch(part) or _ATTRIBUTION.fullmatch(part))


def is_basis_note(part: str, registry) -> bool:
    """只有完整括注与已知限定一致时才跳过主体核对。"""
    return (
        is_display_note(part) or part in registry.by_alias or currency_heading(part) or ratio_heading(part)
        or currency_note(part)
        or (part.endswith("汇率稳定") and currency_heading(part.removesuffix("汇率稳定")))
        or ("分母" in part and part != "分母" and heading_basis(part, registry) == part)
    )


def annotation_parts(text: str):
    """仅拆括号内的列举。括号外的逗号可能是有效的金额千分位。"""
    depth = 0
    for token in re.finditer(r"[（）()]|[^（）()]+", text):
        if token[0] in "（(":
            depth += 1
        elif token[0] in "）)":
            depth = max(depth - 1, 0)
        elif depth:
            yield from re.split(r"[,，、；;]", token[0])


def source_name_conflict(text, code, names, alias, registry) -> str | None:
    """题面中无法从所选年报确认的并列名称。只在选中真实年报后调用。"""
    if not ("（" in text or "(" in text):
        return None
    for name, claimed in _PAIR.findall(text):
        if claimed != code:
            continue
        name = _PROMPT.sub("", name)
        if name and name not in {"股票代码", "证券代码", "代码", "公司", "本公司", "该公司", alias} and name not in names:
            return name
    code_in_note = re.compile(
        rf"(?<!\d)(?:(?:SH|SZ|BJ)\.?)?{re.escape(code)}(?:\.(?:SH|SZ|BJ))?(?!\d)", re.I,
    )
    for note in annotation_parts(text):
        part = "".join(note.split())
        if is_basis_note(part, registry) or period_marker(part) or "分母" in part:
            continue
        part = re.sub(r"(?:19|20)\d{2}年度?", "", part)
        part = code_in_note.sub("", part)
        for label in re.split(r"[:：=＝/／]", part):
            if label in {
                "公司名称", "证券简称", "股票简称", "公司简称", "证券代码", "股票代码", "代码",
                "上海", "深圳", "北京", "单位", "币种", "金额单位", "比例单位",
            }:
                continue
            if not _NAME_NOTE.fullmatch(label) or label in names or label == alias:
                continue
            if not is_basis_note(label, registry):
                return label
    return None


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
