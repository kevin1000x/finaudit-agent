"""按主题查阅人工编写的跨期说明。原文摘录、指标口径与解释分列。"""

import hashlib
import json
from pathlib import Path
import re

from semantic_layer.definition import fingerprint
from semantic_layer.resolve import Refusal, Registry

from .standards import load_articles, lookup

_NONRECURRING = "net_profit_attributable_excl_nonrecurring"
_EXPENSE = "period_expense_ratio"
_GROWTH = "revenue_growth_yoy"
_CSRC = "中国证券监督管理委员会"
_MOF = "中华人民共和国财政部"
_NOTICE = "公开发行证券的公司信息披露解释性公告第 1 号——非经常性损益"
_FORMAT = "关于修订印发一般企业财务报表格式的通知（财会〔2018〕15 号）"

_METRICS = Path(__file__).resolve().parents[2] / "metrics"
# 这里只补充专题词。正式名称、指标 ID 和别名一律查指标注册表。
_TOPICS = {
    _NONRECURRING: ("非经常性损益",),
    _EXPENSE: ("研发费用", "期间费用"),
    _GROWTH: ("收入准则",),
}


def _sources(metric_id):
    if metric_id == _NONRECURRING:
        return [
            dict(name=_NOTICE, issuer=_CSRC, version="2008",
                 locator="证监会公告〔2008〕43 号，二（三）",
                 excerpt="按照一定标准定额或定量持续享受的政府补助除外",
                 url="https://www.csrc.gov.cn/csrc/c101802/c1004905/content.shtml"),
            dict(name=_NOTICE, issuer=_CSRC, version="2023",
                 locator="证监会公告〔2023〕65 号，附件 1 三（二）、三（十五）、十",
                 excerpt="因取消、修改股权激励计划一次性确认的股份支付费用",
                 url="https://www.csrc.gov.cn/csrc/c101954/c7451398/content.shtml"),
        ]
    if metric_id == _EXPENSE:
        return [dict(
            name=_FORMAT, issuer=_MOF, version="2018",
            locator="《关于修订印发2018年度一般企业财务报表格式的通知》附件 1，"
                    "第 4 页利润表及第 5 页修订新增项目说明第 1 项",
            excerpt="“研发费用”行项目，反映企业进行研究与开发过程中发生的费用化支出。",
            url="https://www.mof.gov.cn/gkml/caizhengwengao/wg2018/wg201806/201809/P020180910567409523056.pdf",
        )]
    articles = load_articles()
    return [
        dict(name=a.title, issuer=a.issuer, version=a.year, locator=a.locator,
             excerpt=a.text.split("。")[0] + "。", url=a.url, source_sha256=a.source_sha256)
        for a in (lookup(articles, 14, 43), lookup(articles, 28, 6))
    ]


_ANALYSIS = {
    _NONRECURRING: (
        "证监会第 1 号公告规定了认定范围。2008 版对部分政府补助的例外强调定额或定量持续享受，"
        "2023 版改看是否按确定标准享有并持续影响损益，还单列取消、修改股权激励计划时"
        "一次性确认的股份支付费用。相同事项的扣除额可能改变。跨版本年度的扣非净利润"
        "不可直接比较，先查附注披露的可比期影响并统一口径。"
    ),
    _EXPENSE: (
        "财会〔2018〕15 号要求一般企业在利润表单列费用化的研发支出。"
        "此前研发费用包含在管理费用中。按本指标的销售、管理、财务三费相加，"
        "2018 年前后涵盖的项目不同，未经重分类不可直接比较。要回查可比期是否已调整。"
    ),
    _GROWTH: (
        "首次执行年度的营业收入同比增长率能否直接比较，取决于比较期是否按相同口径重述。"
        "指标定义登记了第 28 号第十一条至第十六条。这里补充引用该准则第六条，要求按国家相关会计规定执行。第 14 号第四十三条明确对可比期间信息"
        "不予调整，只调整首次执行当年年初留存收益等项目。分子和基期可能采用不同收入确认规则，"
        "需结合附注披露的影响金额解释增长，不能把差异全算作经营变化。"
    ),
}


def registered_fingerprint(metric_id: str, version: int) -> str:
    """静态说明只复核过第 2 版。口径身份以 D-034 指纹表为准。"""
    table = json.loads((_METRICS / "_fingerprints.json").read_text(encoding="utf-8"))
    try:
        record = table["definitions"][metric_id]
        digest = record["sha256"]
        recorded_version = record["version"]
    except (KeyError, TypeError) as exc:
        raise ValueError("口径指纹记录缺失，需重新核对说明") from exc
    if (type(version) is not int or type(recorded_version) is not int
            or version != 2 or version != recorded_version
            or not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest)):
        raise ValueError("口径指纹无效或已换版，需重新核对说明")
    return digest


def _mentioned(alias: str, query: str, compact: str) -> bool:
    if alias.isascii():
        # 在原文保留单词间的空格，英文标识符不能是另一个 ID 的一部分。
        return re.search(rf"(?<![A-Za-z0-9_]){re.escape(alias)}(?![A-Za-z0-9_])", query) is not None
    term = "".join(alias.split())
    if term.endswith("同比"):
        # 「收入同比例增长」中的「同比例」表示相同比例。
        return re.search(re.escape(term) + "(?!例)", compact) is not None
    return bool(term) and term in compact


def explain(query: str, registry: Registry | None = None) -> dict:
    """每次只取一个已编目主题，不用模型补全未收录的依据。"""
    text = "".join(query.split())
    if registry is None:
        registry = Registry.load(_METRICS)
    candidates = {mid for mid, terms in _TOPICS.items() if any(term in text for term in terms)}
    candidates.update(mid for alias, mid in registry.by_alias.items()
                      if mid in _TOPICS and _mentioned(alias, query, text))
    if len(candidates) != 1:
        raise LookupError("请指定一个收录主题：非经常性损益、研发费用或收入准则")
    mid, = candidates
    definition = registry.resolve(mid)
    if isinstance(definition, Refusal):
        raise ValueError("当前定义无法使用或已换版，需重新核对说明")
    digest = fingerprint(definition.path)
    if digest != registered_fingerprint(mid, definition.version):
        raise ValueError("当前定义与已登记的口径指纹不符，需重新核对说明")
    sources = _sources(mid)
    registered = {(s.name, s.version) for s in definition.standard_basis}
    # 2008 是用于对照的历史版本，不属于当前指标登记的 2023 版。
    if any((s["name"], s["version"]) not in registered for s in sources
           if s["version"] != "2008"):
        raise ValueError("指标依据已改变，需重新核对说明")
    note = dict(query=query, metric_id=mid, metric_definition_version=definition.version,
                metric_fingerprint=digest, analysis=_ANALYSIS[mid],
                data_source=sources)
    return dict(note, execution_hash=execution_hash(note))


def execution_hash(note: dict) -> str:
    body = {key: value for key, value in note.items() if key != "execution_hash"}
    payload = json.dumps(body, sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(payload).hexdigest()
