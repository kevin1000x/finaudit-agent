"""`src/agent/verify.py` 的回归（`R-1`，`D-041`）。

盯四件事，逐条对应 `D-041` 的四条：

1. **一个输入框自己判**：`read_as` 的判据是「有没有一个没被主体/期间消耗掉的数值」；
2. **判错了不藏**：读成什么、承接了什么，都要在报告里印得出来；
3. **五态是封闭集**：枚举恰好五个，且五个**都真的可达** ——
   一个永远不会出现的判定与不存在的判定没有区别；
4. **不算数、不判口径**：这一层不产生任何新指标，比较用的数一律来自
   `answer_question`，用户写的那个数**只进比较，不进取数**。
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from agent.verify import (
    Claim,
    ReadAs,
    Verdict,
    read_input,
    render_report,
    split_segments,
    stated_value,
)
from service import api
from semantic_layer.resolve import Registry

REPO = Path(__file__).resolve().parent.parent
#: 真实的那一份：茅台 2023，29/29 字段人工核对签署（`VERIFICATION.md` §D.16/§D.17）。
REAL = REPO / "data" / "extracted" / "600519_2023.yaml"


@pytest.fixture
def registry():
    return Registry.load(REPO / "metrics")


@pytest.fixture
def source():
    """服务用的那一套数据源，不是单独造一份 —— 核查报告要跟线上是同一套。"""
    return api._pick_source()


# --------------------------------------------------------------------------
# 1. 数值抽取：判据是「遮掉主体与期间之后还剩不剩数」
# --------------------------------------------------------------------------


def test_六位代码不算待核数值():
    """`600519` 是主体，不是用户写下的那个数。"""
    assert stated_value("600519 的资产负债率是多少") is None


def test_年份不算待核数值():
    assert stated_value("2023 年的资产负债率是多少") is None


def test_主体与期间同时出现时仍然认不出数值():
    assert stated_value("贵州茅台 600519 在 2023 年的表现如何") is None


def test_百分数按百分之一折算并带上末位容差():
    got = stated_value("净利率 50.6%")
    assert got is not None
    assert got.value == Decimal("50.6") * Decimal("0.01")
    # 「50.6%」说的是 50.55%–50.65%，半个末位 = 0.0005。
    assert got.tolerance == Decimal("0.0005")


# --------------------------------------------------------------------------
# 正负号（`N-103`）：认不出的负号会被丢掉，于是「-50.6%」被当成 50.6% 判成一致。
# 前三个测试原写在 `wip/first-review-20261213`（`a0863af`），2026-12-15 移植。
# --------------------------------------------------------------------------


@pytest.mark.parametrize("sign", ["−", "﹣", "－", "负", "- ", "− "])
def test_复制负号不翻转结论且保留原文(sign, monkeypatch):
    monkeypatch.setattr(api, "_provider", lambda: None)
    status, result = api.verify_endpoint({"text": (
        f"贵州茅台 2023 年归母净利率 {sign}50.6%，"
        f"万华化学 2019 年营业收入同比增长率 {sign}6.57％。"
    )})
    assert status == 200
    wrong, right = result["report"]["claims"]
    assert wrong["verdict"] == "INCONSISTENT"
    assert Decimal(wrong["stated_value"]) == Decimal("-0.506")
    assert right["verdict"] == "CONSISTENT"
    assert Decimal(right["stated_value"]) == Decimal("-0.0657")
    assert right["stated_text"] == sign + "6.57％"
    assert sign + "6.57％" in result["page"]


@pytest.mark.parametrize("token", [
    "–50.6%", "— 50.6%", "(50.6%)", "（50.6%）", "±50.6%", "负-50.6%",
    "–百分之50.6", "（百分之50.6）",  # 比例词前同样正负不明（`N-104`）
])
def test_正负不明不猜数也不降为问答(token, registry, source):
    text = f"贵州茅台 2023 年归母净利率 {token}"
    report = read_input(text, registry, source=source)
    assert report.read_as is ReadAs.STATEMENT
    claim, = report.claims
    assert claim.verdict is Verdict.NOT_COVERED
    assert claim.text == text and "正负" in claim.reason
    assert claim.to_dict()["stated_value"] is None


def test_带符号金额仍按原末位和单位比较():
    got = stated_value("营业收入 ﹣ 1,477.50 亿元")
    assert got is not None and got.text == "﹣ 1,477.50 亿元"
    assert got.value == Decimal("-147750000000")
    assert got.tolerance == Decimal("500000")


@pytest.mark.parametrize("sign", ["+", "＋", "﹢"])
def test_全角与小号正号照常比较且保留原文(sign, registry, source):
    """正号也有全角和小号写法。认不出时它被丢掉，报告里的原文也跟着少一个字。"""
    claim, = read_input(f"贵州茅台 2023 年归母净利率 {sign}50.6%", registry, source=source).claims
    assert claim.verdict is Verdict.CONSISTENT
    assert claim.stated.text == sign + "50.6%"


@pytest.mark.parametrize("token", ["(50.6%)", "–百分之50.6"])
def test_正负不明的一句照样立下主体与期间供后句承接(token, registry, source):
    """不核的只是那个数。这一句写下的公司和年份仍然是后一句承接的来源。"""
    first, second = read_input(
        f"贵州茅台 2023 年归母净利率 {token}，毛利率 91.96%", registry, source=source
    ).claims
    assert first.verdict is Verdict.NOT_COVERED and first.stated is None
    assert second.verdict is Verdict.CONSISTENT
    assert second.inherited.startswith("主体 600519、期间 2023 年")


@pytest.mark.parametrize("heading, blocked", [
    ("母公司报表", "前面的口径限定尚未确认"),
    ("第三季度", "前文期间限定不能直接按本年或期末取数"),
])
def test_正负不明的一句也消耗掉标题限定(heading, blocked, registry, source):
    """标题的限定约束紧随其后、写全公司与年份的那一句，不越过它落到再下一句。

    这一句没去问，限定是否成立不知道 ⇒ 与问了被拒同样处理：挡住后句的承接。
    """
    _, unclear, after = read_input(
        heading + "\n贵州茅台 2023 年归母净利率 (50.6%)\n毛利率 91.96%", registry, source=source
    ).claims
    assert unclear.verdict is Verdict.NOT_COVERED and unclear.stated is None
    assert after.verdict is Verdict.NOT_COVERED and blocked in after.reason


@pytest.mark.parametrize("sign", ["-", "－", "﹣", "负", "+", "＋", "﹢"])
def test_单位标题下带符号的六位数仍是金额而不是代码(sign, registry, source):
    """标题给了单位、六位数紧跟指标名时，它是金额，不是股票代码（`intent._CONNECTORS`）。
    符号认不出时它被当成代码遮掉，整段降成了提问 —— 一条声明一个判定都没有。"""
    report = read_input(f"金额单位：万元\n贵州茅台 2023 年营运资金{sign}176474", registry, source=source)
    assert report.read_as is ReadAs.STATEMENT
    _, claim = report.claims
    assert claim.verdict is Verdict.INCONSISTENT
    expected = Decimal("1764740000") * (-1 if sign in "-－﹣负" else 1)
    assert Decimal(claim.to_dict()["stated_value"]) == expected


def test_列表序号与金额并列时仍按多个数拒答(registry, source):
    """「（1）」的 1 紧跟括号，也算正负不明；但这句还有别的数，说「不止一个数」更对得上。"""
    claim, = read_input("（1）贵州茅台 2023 年营业收入 1,505.6 亿元", registry, source=source).claims
    assert claim.verdict is Verdict.NOT_COVERED
    assert "不止一个数" in claim.reason


def test_逗号分组的数不被切成两个数():
    """`1,477.5` 切成 `1` 与 `477.5` 时两个都是假的。"""
    got = stated_value("营业收入 1,477.5 亿元")
    assert got is not None
    assert got.value == Decimal("1477.5") * (Decimal(10) ** 8)


def test_个百分点被认成变动而不是水平值():
    got = stated_value("同比提升 1.2 个百分点")
    assert got is not None
    assert got.is_delta is True


def test_百分号不被误认成变动():
    got = stated_value("净利率 50.6%")
    assert got is not None
    assert got.is_delta is False


# --------------------------------------------------------------------------
# 2. 断句
# --------------------------------------------------------------------------


def test_按标点切句():
    assert split_segments("甲。乙；丙，丁") == ["甲", "乙", "丙", "丁"]


def test_顿号不切():
    """「营业收入、净利润都增长了」是一条声明的两个主语，切开是两条碎片。"""
    assert split_segments("营业收入、净利润都增长了") == ["营业收入、净利润都增长了"]


def test_空片段被丢掉():
    assert split_segments("甲。。。乙。") == ["甲", "乙"]


# --------------------------------------------------------------------------
# 3. `read_as`：一个输入框，系统自己判（`D-041` §1）
# --------------------------------------------------------------------------


def test_没有待核数值时读成提问并走问答路径(registry, source):
    rep = read_input("贵州茅台 2023 年的资产负债率是多少？", registry, source=source)
    assert rep.read_as is ReadAs.QUESTION
    assert rep.claims == []
    # 🔴 问答能力没有消失 —— 它就在核查里面。
    assert rep.answer is not None and not rep.answer.refused


def test_带了一个数就读成待核声明(registry, source):
    rep = read_input("贵州茅台 2023 年的资产负债率是 17.98%。", registry, source=source)
    assert rep.read_as is ReadAs.STATEMENT
    assert rep.answer is None
    assert len(rep.claims) == 1


# --------------------------------------------------------------------------
# 4. 五态：**五个都要可达**
# --------------------------------------------------------------------------


def _verdicts(rep):
    return [c.verdict for c in rep.claims]


def test_可核且一致(registry, source):
    """⚠️ 靶子由「资产负债率」换成「毛利率」（`D-045`）。

    `debt_to_asset_ratio` 的口径是一次选择（定义自己写着「与做了调整的口径
    不可直接比较」）⇒ 它现在一律判「口径未声明」，拿它考「一致」考不到。
    换的是靶子，**不是放宽期望** —— 「一致」这一态仍然必须真的走通。
    """
    rep = read_input("600519 在 2023 年的毛利率为 91.96%。", registry, source=source)
    assert _verdicts(rep) == [Verdict.CONSISTENT]


def test_可核但不一致(registry, source):
    """口径写全了（「归母净利率」是正式名），数写错了。"""
    rep = read_input("贵州茅台 2023 年归母净利率是 0.4525。", registry, source=source)
    assert _verdicts(rep) == [Verdict.INCONSISTENT]


def test_口径未声明时不判一致也不判不一致(registry, source):
    """「净利率」不带口径限定，而系统替用户选了归母口径 —— 这次选择要让用户看见。"""
    rep = read_input("贵州茅台 2023 年净利率 50.6%。", registry, source=source)
    assert _verdicts(rep) == [Verdict.AMBIGUOUS_BASIS]
    # 🔴 不是「不给结论」：比较结果仍然说出来，只是不写成「一致」。
    assert "对得上" in rep.claims[0].reason
    assert "换一个口径就是另一个数" in rep.claims[0].reason


def test_数据不覆盖(registry, source):
    rep = read_input("000651 在 2023 年的资产负债率为 55%。", registry, source=source)
    assert _verdicts(rep) == [Verdict.NOT_COVERED]


def test_不是可核声明(registry, source):
    rep = read_input(
        "贵州茅台 2023 年净利率 50.6%，盈利能力持续增强。", registry, source=source
    )
    assert _verdicts(rep)[-1] is Verdict.NOT_CHECKABLE


def test_五态全部可达(registry, source):
    """一个永远不会出现的判定与不存在的判定没有区别 —— 逐个走通。"""
    到过 = set()
    for text in (
        "600519 在 2023 年的毛利率为 91.96%。",   # `D-045`：换靶子，见 test_可核且一致
        "贵州茅台 2023 年归母净利率是 0.4525。",
        "贵州茅台 2023 年净利率 50.6%。",
        "000651 在 2023 年的资产负债率为 55%。",
        "贵州茅台 2023 年净利率 50.6%，盈利能力持续增强。",
    ):
        到过.update(_verdicts(read_input(text, registry, source=source)))
    assert 到过 == set(Verdict)


def test_判定枚举恰好五个():
    """`D-041` §3：五态是封闭集，不许出现第六种。"""
    assert len(Verdict) == 5
    assert {v.name for v in Verdict} == {
        "CONSISTENT",
        "INCONSISTENT",
        "AMBIGUOUS_BASIS",
        "NOT_COVERED",
        "NOT_CHECKABLE",
    }


def test_变动幅度一律核不了并说清为什么(registry, source):
    """拿「同比提升 1.2 个百分点」跟某一年的水平值比，是一个看起来正常的错判定。"""
    rep = read_input(
        "贵州茅台 2023 年净利率 50.6%，同比提升 1.2 个百分点。", registry, source=source
    )
    第二条 = rep.claims[1]
    assert 第二条.verdict is Verdict.NOT_COVERED
    assert "变动幅度" in 第二条.reason


# --------------------------------------------------------------------------
# 5. 判错了不藏（`D-041` §2）
# --------------------------------------------------------------------------


def test_承接上下文时必须印出来(registry, source):
    rep = read_input(
        "贵州茅台 2023 年净利率 50.6%，资产负债率 17.98%。", registry, source=source
    )
    第二条 = rep.claims[1]
    assert 第二条.inherited is not None
    assert "600519" in 第二条.inherited and "2023" in 第二条.inherited
    # 承接了就得进人读页面，不能只躺在结构里。
    assert 第二条.inherited in render_report(rep, registry)


def test_自己写全了主体与期间时不承接(registry, source):
    rep = read_input(
        "贵州茅台 2023 年净利率 50.6%，600519 在 2023 年的资产负债率为 17.98%。",
        registry,
        source=source,
    )
    assert rep.claims[1].inherited is None


def test_报告第一行说清读成了什么(registry, source):
    页 = render_report(
        read_input("贵州茅台 2023 年的资产负债率是多少？", registry, source=source),
        registry,
    )
    assert 页.splitlines()[0] == "我把这段话读成：一个提问"

    页2 = render_report(
        read_input("600519 在 2023 年的资产负债率为 17.98%。", registry, source=source),
        registry,
    )
    assert 页2.splitlines()[0] == "我把这段话读成：待核声明"


def test_核不了被写成正当输出而不是失败(registry, source):
    页 = render_report(
        read_input("000651 在 2023 年的资产负债率为 55%。", registry, source=source),
        registry,
    )
    assert "正当输出" in 页


def test_每条可核声明后面挂的是_render_answer_的逐字输出(registry, source):
    """`D-032`：核查报告不另写一版证据页。"""
    from agent.answer import render_answer

    rep = read_input("600519 在 2023 年的资产负债率为 17.98%。", registry, source=source)
    页 = render_report(rep, registry)
    证据 = render_answer(
        rep.claims[0].answer, registry.definitions.get(rep.claims[0].answer.metric_id)
    )
    assert 证据 in 页


# --------------------------------------------------------------------------
# 6. 计数与序列化
# --------------------------------------------------------------------------


def test_计数五个键恒在(registry, source):
    # `D-045`：换靶子，见 test_可核且一致
    got = read_input("600519 在 2023 年的毛利率为 91.96%。", registry, source=source)
    assert set(got.counts()) == {v.name for v in Verdict}
    assert got.counts()["CONSISTENT"] == 1
    assert got.counts()["NOT_CHECKABLE"] == 0


def test_序列化带上判定与它的含义(registry, source):
    # `D-045`：换靶子，见 test_可核且一致
    d = read_input(
        "600519 在 2023 年的毛利率为 91.96%。", registry, source=source
    ).to_dict()
    claim = d["claims"][0]
    assert claim["verdict"] == "CONSISTENT"
    assert claim["verdict_meaning"]
    # 用户写的那个数原样带回去 —— 它是被判定的对象，读者要能看见判的是哪个数。
    assert claim["stated_text"] == "91.96%"


# --------------------------------------------------------------------------
# 7. `D-010` 的边界就是签名（不收文件、不落盘、不把用户的数当事实）
# --------------------------------------------------------------------------


def test_核查一整段话时一个字节都不落盘(registry, source, monkeypatch, tmp_path):
    """`D-010` 边界补充：**不落盘**。用真的写入拦截来验，不是抄一遍签名。

    ⚠️ 本条是独立复核（2026-09-11）点名换掉的。原来那一版三条断言全是把
    `read_input` 的签名抄了一遍（`参数[0] == "text"`、`annotation == "str"`），
    **只能因为有人改签名而红，对 `D-010` 一个字都没验** ——
    正是 `rules/failure-modes.md` 里那种「用指针本身证明指针指到的东西存在」。
    第六道门查不出它：`check_gates.py` 只查语法恒真。
    """
    写过: list = []

    真的open = open

    def 记一笔(file, mode="r", *a, **kw):
        if any(w in str(mode) for w in ("w", "a", "x", "+")):
            写过.append(str(file))
        return 真的open(file, mode, *a, **kw)

    monkeypatch.setattr("builtins.open", 记一笔)
    for name in ("write_text", "write_bytes"):
        monkeypatch.setattr(
            Path,
            name,
            lambda self, *a, **kw: 写过.append(str(self)),
        )

    read_input(
        "贵州茅台 2023 年净利率 50.6%，资产负债率 17.98%，盈利能力持续增强。",
        registry,
        source=source,
    )
    assert 写过 == [], 写过


def test_用户文本不进任何缓存键(registry, source):
    """同一段话核两次、中间核一段别的，结果必须逐字相同。

    缓存住用户文本等于开始留存它，而「把存储清空不丢任何东西」是
    `D-021` 豁免三的第二条判据。
    """
    一 = read_input("600519 2023 年资产负债率 17.98%。", registry, source=source)
    read_input("贵州茅台 2023 年净利率 50.6%。", registry, source=source)
    二 = read_input("600519 2023 年资产负债率 17.98%。", registry, source=source)
    assert 一.to_dict() == 二.to_dict()


def test_用户写的数不进取数只进比较(registry, source):
    """同一个问句，带不带那个数，系统算出来的必须是同一个数。"""
    # `D-045`：换靶子，见 test_可核且一致。换掉之后这一条才还考得到「不一致」。
    带 = read_input("600519 在 2023 年的毛利率为 99%。", registry, source=source)
    不带 = read_input("600519 在 2023 年的毛利率是多少", registry, source=source)
    assert 带.claims[0].answer.value == 不带.answer.value
    # 而判定当然不同 —— 99% 是错的。
    assert 带.claims[0].verdict is Verdict.INCONSISTENT


#: 本模块**允许**出现的全部 import。白名单，不是黑名单。
#: ⚠️ 独立复核（2026-09-11）点名换掉的：原来是一张黑名单
#: （`llm` / `model` / `openai` 三个子串），`import anthropic`、`import httpx`
#: 照样穿得过去，传递导入更不查。**黑名单永远漏，白名单不会。**
_ALLOWED_IMPORTS = frozenset(
    {
        "__future__",
        "re",
        "dataclasses",
        "decimal",
        "enum",
        "semantic_layer.explain",
        ".answer",
        ".intent",
        ".periods",  # 只依赖 re 与数量单位表，声明和问答共用年度识别。
        ".qualifiers",  # 只用登记定义和封闭公式树核对口径，不访问模型或网络。
        ".quantities",  # 仅依赖 re 和 decimal，问答及核查共用单位表。
    }
)


def test_模块的import是一张白名单():
    """与 `intent.py` 同一条边界：LLM 由调用方注入，本模块不知道对面是什么。"""
    import ast

    源 = (REPO / "src" / "agent" / "verify.py").read_text(encoding="utf-8")
    名字 = set()
    for node in ast.walk(ast.parse(源)):
        if isinstance(node, ast.Import):
            名字.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            名字.add("." * (node.level or 0) + (node.module or ""))
    多出来的 = 名字 - _ALLOWED_IMPORTS
    assert 多出来的 == set(), (
        "本模块多了这些 import：" + str(sorted(多出来的)) + "。"
        "要加一个，先想清楚它会不会把 LLM 客户端、网络或磁盘带进这一层。"
    )


# --------------------------------------------------------------------------
# 8. 服务端点
# --------------------------------------------------------------------------


def test_verify_端点返回报告与人读页面():
    码, 体 = api.verify_endpoint({"text": "600519 在 2023 年的资产负债率为 17.98%。"})
    assert 码 == 200
    assert 体["report"]["read_as"] == "STATEMENT"
    assert 体["page"].startswith("我把这段话读成：")


def test_verify_端点核不了也是200():
    """`D-003`：核不了是正常业务结果，不是错误。"""
    码, 体 = api.verify_endpoint({"text": "000651 在 2023 年的资产负债率为 55%。"})
    assert 码 == 200
    assert 体["report"]["counts"]["NOT_COVERED"] == 1


@pytest.mark.parametrize(
    "载荷",
    [
        None,
        "不是对象",
        {},
        {"text": ""},
        {"text": "   "},
        {"text": 123},
        {"question": "走错门了"},
    ],
)
def test_verify_端点畸形输入一律400(载荷):
    assert api.verify_endpoint(载荷)[0] == 400


def test_verify_端点超长输入400():
    assert api.verify_endpoint({"text": "长" * 9000})[0] == 400


def test_verify_端点不看多余字段():
    """`D-010`：多给的字段一律不看 —— 不解释、不报错，也不接。"""
    码, 体 = api.verify_endpoint(
        {
            "text": "600519 在 2023 年的资产负债率为 17.98%。",
            "upload": "我的报表.xlsx",
            "rows": [{"total_assets": 1}],
        }
    )
    assert 码 == 200
    assert "upload" not in 体["report"]
    assert "我的报表" not in 体["page"]


def test_answer_端点没有被改动():
    """`D-012`：`frozen-01` / `frozen-02` 的评测臂打的是它，不许换掉它脚下的地面。"""
    码, 体 = api.answer_endpoint({"question": "600519 2023 年的资产负债率"})
    assert 码 == 200
    assert set(体) >= {"answer", "page"}
    assert "report" not in 体


def test_真实数据源确实在(source):
    """上面那些「一致」的读数建在这一份上，它不在就整组测试没有意义。"""
    assert REAL.is_file()
    assert source is not None
    assert "600519" in set(source.entity_names.values())


# --------------------------------------------------------------------------
# 9. 上下文承接：主体与期间写在一句「不可核」的话里时也要捡起来
# --------------------------------------------------------------------------


def test_上下文从不可核的那一句里也要捡起来(registry, source):
    """设计 `frozen-03` 时照出来的缺陷 —— 见 `_context_from_text` 的抬头。

    第一句没有待核数值（判 `NOT_CHECKABLE`、不产生 answer），
    而主体与期间**就写在它里面**。捡不起来，第二句会被说成「核不了」，
    那是**错的**，不是保守。
    """
    rep = read_input(
        "600519 2023 年的营业收入、营业成本都在增长，流动比率 4.62。",
        registry,
        source=source,
    )
    assert [c.verdict for c in rep.claims] == [
        Verdict.NOT_CHECKABLE,
        Verdict.CONSISTENT,
    ]
    assert rep.claims[1].inherited is not None


def test_上下文也能从公司简称里捡起来(registry, source):
    rep = read_input(
        "贵州茅台 2023 年表现不错，流动比率 4.62。", registry, source=source
    )
    assert rep.claims[1].verdict is Verdict.CONSISTENT
    assert "600519" in rep.claims[1].inherited


def test_认出多家公司时不猜主体(registry, source):
    """与 `intent.py` 同一条纪律：分不清就不猜。

    🔴 断言的是**主体那一维没被承接**，不是「整条都没承接」——
    承接是逐维的：期间只有一个（2023），承接它是对的；主体有两家，不许猜。
    """
    rep = read_input(
        "贵州茅台 与 万华化学 2023 年都在增长，流动比率 4.62。",
        registry,
        source=source,
    )
    第二条 = rep.claims[1]
    assert "主体" not in (第二条.inherited or "")
    # 拿不到主体 ⇒ 核不了，而不是挑一家算出个数来。
    assert 第二条.verdict is Verdict.NOT_COVERED
    assert "没有认得出的公司" in 第二条.reason


def test_公司名踩了边界时不猜主体(registry, source):
    """🔴 独立复核（2026-09-11）实测出来的绕过。

    `intent.py` 为「南**华鑫科技**」这类前缀歧义付过代价才立起一道边界，
    而本层原来用一行裸子串匹配从旁边绕了过去 —— 下面那层的回归全是绿的。
    """
    rep = read_input(
        "南华鑫科技 2023 年表现不错，资产负债率 0.55。", registry, source=source
    )
    第二条 = rep.claims[1]
    assert "主体" not in (第二条.inherited or "")
    assert 第二条.verdict is Verdict.NOT_COVERED


def test_公司名右边还连着字时不猜主体(registry, source):
    """同上，右边界那一侧（`N-70`：「…集团有限公司」与「…」常常是两个法人）。"""
    rep = read_input(
        "华鑫科技集团有限公司 2023 年表现不错，资产负债率 0.55。",
        registry,
        source=source,
    )
    assert "主体" not in (rep.claims[1].inherited or "")
    assert rep.claims[1].verdict is Verdict.NOT_COVERED


def test_多个年份时不猜期间(registry, source):
    """挑一个年份的后果最隐蔽：拿另一年的数去否定一条关于这一年的声明。"""
    rep = read_input(
        "600519 2022 年与 2023 年都在增长，流动比率 4.62。", registry, source=source
    )
    第二条 = rep.claims[1]
    assert "期间" not in (第二条.inherited or "")
    assert 第二条.verdict is Verdict.NOT_COVERED
    assert "没有期间" in 第二条.reason


def test_后面的句子自己写了别的公司时主体不被覆盖(registry, source):
    """🔴 独立复核实测：系统曾拿茅台的数去否定一条关于万华化学的声明。

    承接守卫原来只认六位代码，而 `N-65` 之后主体也可以是简称 ⇒
    任何用简称写主体的后续句子都会被前一句覆盖掉。
    """
    rep = read_input(
        "贵州茅台 2023 年毛利率 91.96%，万华化学 2019 年资产负债率 62%。",
        registry,
        source=source,
    )
    第二条 = rep.claims[1]
    assert 第二条.inherited is None
    # 🔴 万华化学 2019 的真值是 0.5465，不是茅台的 0.1798。
    #    `D-045` 之后这一条的判定是「口径未声明」（资产负债率的口径是一次选择），
    #    **而这一题考的不是判定，是「拿谁的数去比的」** ⇒ 判据下沉到取数本身：
    #    直接断言 answer.value 就是万华的那个数。比原来那条断言更紧，不是更松。
    assert 第二条.verdict is Verdict.AMBIGUOUS_BASIS
    assert str(第二条.answer.value).startswith("0.5464")
    assert "54.64" in 第二条.reason and "%" in 第二条.reason


def test_没有年份时期间承接但主体不承接(registry, source):
    rep = read_input("贵州茅台 的表现不错，流动比率 4.62。", registry, source=source)
    第二条 = rep.claims[1]
    # 主体承自前一句（前一句只提了一家，认得准）；期间前一句没写，也就无从承接。
    assert "主体 600519" in (第二条.inherited or "")
    assert 第二条.verdict is Verdict.NOT_COVERED
    assert "没有期间" in 第二条.reason


# --------------------------------------------------------------------------
# 9b. 认不出的主体也是主体（2026-11-01 实测）
# --------------------------------------------------------------------------
#
# 🔴 `V-031` 钉住的是「后一句写了一家**认得出**的公司」。认不出的那一侧此前
#    一道题都没有，而券商结论里最常见的恰恰是覆盖面之外的同行：
#
#    「贵州茅台 2023 年毛利率 91.96%，宁德时代 2023 年毛利率 91.96%」
#
#    第二条曾判 **✅ 一致** —— 拿茅台的数确认了一条关于宁德时代的声明，
#    还印一句「主体 600519 承自前一句」当作交代。


def test_认不出的公司名不承接前一句的主体(registry, source):
    rep = read_input(
        "贵州茅台 2023 年毛利率 91.96%，宁德时代 2023 年毛利率 91.96%",
        registry,
        source=source,
    )
    第二条 = rep.claims[1]
    assert 第二条.verdict is Verdict.NOT_COVERED
    assert "主体" not in (第二条.inherited or "")
    assert "宁德时代" in 第二条.reason


def test_认不出的公司名不带年份时也不承接(registry, source):
    rep = read_input(
        "贵州茅台 2023 年毛利率 91.96%，宁德时代毛利率 22.9%",
        registry,
        source=source,
    )
    第二条 = rep.claims[1]
    assert 第二条.verdict is Verdict.NOT_COVERED
    assert "主体" not in (第二条.inherited or "")


def test_连词后面跟着认不出的公司名也不承接(registry, source):
    rep = read_input(
        "贵州茅台 2023 年毛利率 91.96%，而五粮液毛利率 75.8%",
        registry,
        source=source,
    )
    第二条 = rep.claims[1]
    assert 第二条.verdict is Verdict.NOT_COVERED
    assert "五粮液" in 第二条.reason


@pytest.mark.parametrize(
    "后一句, 判定",
    [
        ("其中净利率 50.6%", Verdict.AMBIGUOUS_BASIS),
        ("公司流动比率 4.62", Verdict.CONSISTENT),
        ("同时流动比率 4.62", Verdict.CONSISTENT),
        ("流动比率达 4.62", Verdict.CONSISTENT),
        ("期末流动比率 4.62", Verdict.CONSISTENT),
    ],
)
def test_连词与指代词不挡承接(registry, source, 后一句, 判定):
    """反向对照：挡住承接的判据不能把「其中」「公司」这类续写一并挡掉。"""
    rep = read_input(
        "贵州茅台 2023 年毛利率 91.96%，" + 后一句, registry, source=source
    )
    第二条 = rep.claims[1]
    assert "主体 600519" in (第二条.inherited or "")
    assert 第二条.verdict is 判定


def test_自己写了年份的续写照样承接主体(registry, source):
    rep = read_input(
        "贵州茅台 2023 年毛利率 91.96%，2022 年毛利率 91.87%",
        registry,
        source=source,
    )
    第二条 = rep.claims[1]
    assert "主体 600519" in (第二条.inherited or "")
    assert "期间" not in (第二条.inherited or "")


@pytest.mark.parametrize("相对", ["去年", "上年同期"])
def test_相对时间不承接期间(registry, source, 相对):
    """「去年毛利率 91.87%」说的是另一年。承接 2023 就是拿 2023 的数去否定它。"""
    rep = read_input(
        "贵州茅台 2023 年毛利率 91.96%，" + 相对 + "毛利率 91.87%",
        registry,
        source=source,
    )
    第二条 = rep.claims[1]
    assert 第二条.verdict is Verdict.NOT_COVERED
    assert "期间" not in (第二条.inherited or "")
    assert 相对 in 第二条.reason


def test_承接的是最近一次写下的主体与期间(registry, source):
    """标签写的是「承自前一句」。前一句写了万华化学 2019，就不能承接更早的茅台 2023。"""
    rep = read_input(
        "600519 2023 年速动比率 3.67，万华化学 2019 年资产负债率 54.6%，流动比率 1.0",
        registry,
        source=source,
    )
    第三条 = rep.claims[2]
    assert "600309" in (第三条.inherited or "")
    assert "2019" in (第三条.inherited or "")
    assert "600519" not in (第三条.inherited or "")
    assert 第三条.answer is not None and str(第三条.answer.entity) == "600309"


def test_不可核的句子里写的主体也立为上下文(registry, source):
    rep = read_input(
        "600519 2023 年流动比率 4.62，万华化学 2019 年表现不错，资产负债率 54.6%",
        registry,
        source=source,
    )
    第三条 = rep.claims[2]
    assert "600309" in (第三条.inherited or "")
    assert "600519" not in (第三条.inherited or "")


def test_认不出的主体之后的续写也不承接更早的主体(registry, source):
    """「宁德时代…，净利率 12%」里的净利率很可能是宁德时代的。承接茅台是猜。"""
    rep = read_input(
        "贵州茅台 2023 年毛利率 91.96%，宁德时代 2023 年毛利率 22.9%，净利率 12%",
        registry,
        source=source,
    )
    第三条 = rep.claims[2]
    assert 第三条.verdict is Verdict.NOT_COVERED
    assert "主体" not in (第三条.inherited or "")
    assert "宁德时代" in 第三条.reason


# --------------------------------------------------------------------------
# 10. 两类「看起来完全正常的错判定」，2026-09-11 实测出来的
# --------------------------------------------------------------------------


def test_一句话里两个数时不挑一个来核(registry, source):
    """🔴 区间断言。真值 4.6239 **落在 4.5~5.0 里面**，用户那句话是对的。

    只取第一个数会拿 4.5 去比，判出一个理直气壮的「不一致」——
    本仓最典型的那种错：读者没有任何线索看得出它错了。
    """
    rep = read_input(
        "600519 2023 年流动比率在 4.5~5.0 之间。", registry, source=source
    )
    assert rep.claims[0].verdict is Verdict.NOT_COVERED
    assert "不止一个数" in rep.claims[0].reason
    # 另一个数要点名，不能只说「有别的数」。
    assert "5.0" in rep.claims[0].reason


def test_并列断言同样不挑(registry, source):
    rep = read_input(
        "600519 2023 年流动比率与速动比率分别是 4.62 和 3.67。",
        registry,
        source=source,
    )
    assert rep.claims[0].verdict is Verdict.NOT_COVERED
    assert "不止一个数" in rep.claims[0].reason


def test_同比下降百分之几是变动不是水平值(registry, source):
    """单位挡不住这一类：写的是 `%`，说的是**差**。"""
    rep = read_input(
        "600519 2023 年资产负债率同比下降 3.5%。", registry, source=source
    )
    assert rep.claims[0].verdict is Verdict.NOT_COVERED
    assert "同比" in rep.claims[0].reason
    assert "变动" in rep.claims[0].reason


def test_变动词落在指标名里面时不算变动(registry, source):
    """🔴 「营业收入同比增长率」里的「同比」「增长」是那个指标自己的名字。

    不做这个例外，一个本来能核的声明会被拒掉。
    """
    rep = read_input(
        "600519 2023 年营业收入同比增长率 18.04%。", registry, source=source
    )
    # 判成什么不重要（那取决于真值），重要的是**它没有因为「同比」被拒**。
    assert rep.claims[0].verdict in (Verdict.CONSISTENT, Verdict.INCONSISTENT)


def test_numbers_in_交出全部而不是第一个():
    from agent.verify import numbers_in

    assert len(numbers_in("流动比率在 4.5~5.0 之间")) == 2
    assert len(numbers_in("600519 2023 年速动比率 3.67")) == 1


# --------------------------------------------------------------------------
# 11. 每请求扇出闸门（独立复核 2026-09-11：8000 字节 → 533 次取数 + 533 次模型调用）
# --------------------------------------------------------------------------


def test_一次请求最多核二十四条(registry, source):
    from agent.verify import MAX_CHECKABLE_CLAIMS

    问过: list = []

    def 记一笔(q):
        问过.append(q)
        return ""

    rep = read_input("某指标 9%，" * 200, registry, source=source, ask_model=记一笔)
    真的核过 = [c for c in rep.claims if c.answer is not None]
    assert len(真的核过) == MAX_CHECKABLE_CLAIMS
    # 模型调用次数跟着一起被摁住 —— 那才是会把服务卡住的那一半。
    assert len(问过) <= MAX_CHECKABLE_CLAIMS


def test_被闸门拦下的条目说清楚是被拦的(registry, source):
    rep = read_input("某指标 9%，" * 200, registry, source=source)
    被拦 = [c for c in rep.claims if c.answer is None and c.stated is not None]
    assert 被拦, "应该有被闸门拦下的条目"
    assert all(c.verdict is Verdict.NOT_COVERED for c in 被拦)
    # 不静默截断：读者要知道后面的**没有核**，而不是以为都核过了。
    assert "后面的没有核" in 被拦[0].reason


# --------------------------------------------------------------------------
# 12. 期间口径 / 金额被当成代码 / 模型归一
# --------------------------------------------------------------------------


def test_比年度更细的期间一律不核(registry, source):
    """20 份定义全是年度口径，拿全年的数核季度声明是又一个静默错判。"""
    rep = read_input(
        "600519 2023 年前三季度速动比率 3.67。", registry, source=source
    )
    assert rep.claims[0].verdict is Verdict.NOT_COVERED
    assert "比年度更细" in rep.claims[0].reason


def test_六位数金额不被当成股票代码(registry, source):
    """「自由现金流 639735 万元」曾让整段被降级成「一个提问」。"""
    rep = read_input(
        "贵州茅台 2023 年自由现金流 639735 万元。", registry, source=source
    )
    # 首先：它是一条待核声明，不是一个提问。
    assert rep.read_as is ReadAs.STATEMENT
    assert rep.claims[0].stated.text.startswith("639735")
    # 取数也必须定位到题面里的公司，不能把金额当代码。
    assert rep.claims[0].answer.entity == "600519"
    assert rep.claims[0].verdict is Verdict.AMBIGUOUS_BASIS


def test_模型归一过就一律算口径未声明(registry, source):
    """🔴 不这样的话，判定由一个非确定性组件决定，而用户一个字都没改。"""
    一 = read_input(
        "600519 2023 年净利润率 50.6%。",
        registry,
        source=source,
        ask_model=lambda q: "归母净利率",
    )
    二 = read_input(
        "600519 2023 年净利润率 50.6%。",
        registry,
        source=source,
        ask_model=lambda q: "净利率",
    )
    assert 一.claims[0].verdict is Verdict.AMBIGUOUS_BASIS
    assert 二.claims[0].verdict is Verdict.AMBIGUOUS_BASIS
    assert "是**模型**把它归到了" in 一.claims[0].reason


def test_核不了不用红叉(registry, source):
    """🔴 「核不了」是正当输出，不是失败 —— 行首记号不能把它漆成缺陷。

    `REPLAN` §2.1 的样例用的是 ❌，而同一份文件又写着「核不了是正当输出」，
    **两句话对不上**。红叉只留给 `INCONSISTENT`。
    """
    from agent.verify import _MARK

    assert _MARK[Verdict.NOT_COVERED] != "❌"
    assert _MARK[Verdict.NOT_CHECKABLE] != "❌"
    assert _MARK[Verdict.INCONSISTENT] == "❌"

    页 = render_report(
        read_input("000651 2023 年流动比率 1.05。", registry, source=source), registry
    )
    assert "❌" not in 页


# --------------------------------------------------------------------------
# `D-045`：口径未声明的第二条判据（`N-84`）
# --------------------------------------------------------------------------


def test_正式名也定不下口径时判口径未声明(registry, source):
    """🔴 `N-84` 的那个缺陷本身：`速动比率` 是**正式名**，原先 20/20 不触发。

    原判据只看「别名 ≠ 正式名」，于是定义自己写着「两套算法的结果不可直接比较」
    的指标，用户写出它的正式名就被判「一致」—— 把一次系统替他做的口径选择藏起来。
    """
    rep = read_input("600519 2023 年速动比率 3.67。", registry, source=source)
    assert _verdicts(rep) == [Verdict.AMBIGUOUS_BASIS]
    理由 = rep.claims[0].reason
    assert "这个名字本身定不下口径" in 理由
    # 🔴 **数字对得上这件事不许消失** —— 换的是判定，不是把信息藏起来。
    assert "对得上" in 理由
    assert "跨来源引用速动比率前须确认对方口径" in 理由


def test_口径不是一次选择的指标仍然判得出一致(registry, source):
    """反方向。把 20 份全标成「口径未声明」的改法会在这里红。"""
    rep = read_input("600519 2023 年毛利率 91.96%。", registry, source=source)
    assert _verdicts(rep) == [Verdict.CONSISTENT]


def test_口径不是一次选择的指标仍然判得出不一致(registry, source):
    rep = read_input("600519 2023 年流动比率 2.10。", registry, source=source)
    assert _verdicts(rep) == [Verdict.INCONSISTENT]


def test_两条判据并联而不是互相顶替(registry, source):
    """`负债率` 同时命中两条（别名 ≠ 正式名；且该指标口径本身是一次选择）。

    ⚠️ 判定只有一个，而**两句理由都要印出来** —— 读者要看得出是哪一条让它被标的。
    """
    rep = read_input("600519 2023 年负债率 17.98%。", registry, source=source)
    assert _verdicts(rep) == [Verdict.AMBIGUOUS_BASIS]
    理由 = rep.claims[0].reason
    assert "这个名字本身定不下口径" in 理由
    assert "而它不带口径限定" in 理由


def test_只命中别名那一条时理由里不出现另一条(registry, source):
    """`销售毛利率`：别名比正式名更具体，而 `gross_profit_margin` 是 false。"""
    rep = read_input("600519 2023 年销售毛利率 91.96%。", registry, source=source)
    assert _verdicts(rep) == [Verdict.AMBIGUOUS_BASIS]
    理由 = rep.claims[0].reason
    assert "而它不带口径限定" in 理由
    assert "这个名字本身定不下口径" not in 理由


def test_变动判据排在口径判据之前(registry, source):
    """`资产负债率` 是 true，但「同比下降…个百分点」说的是**差**。

    顺序反过来的后果：一条本该说「我只算得出水平值」的声明，
    会被说成「口径未声明」—— 一句答非所问的真话。
    """
    rep = read_input(
        "600519 2023 年资产负债率同比下降 0.5 个百分点。", registry, source=source
    )
    assert _verdicts(rep) == [Verdict.NOT_COVERED]


def test_表被拿掉时核查层退回改之前的行为(registry, source, monkeypatch):
    """造回归：把口径选择表清空，`速动比率` 应当又变成「一致」。

    这一条钉住的是「这张表真的在决定判定」，而不是碰巧。
    ⚠️ 它同时说明缺表是**静默**退化 —— 守表在不在的是
    `tests/test_basis_choice.py` 那条「20 份一个不多一个不少」。
    """
    from semantic_layer.basis_choice import BasisChoiceTable

    monkeypatch.setattr(registry, "basis_choice", BasisChoiceTable(entries={}))
    rep = read_input("600519 2023 年速动比率 3.67。", registry, source=source)
    assert _verdicts(rep) == [Verdict.CONSISTENT]


# --------------------------------------------------------------------------
# `N-89`：夹在数字之间的半角逗号是千分位，不是断句
# --------------------------------------------------------------------------


def test_千分位逗号不断句():
    """🔴 原来 `1,764.7491` 被切成两段，前一段拿 `1` 去核营运资金。

    `_NUMBER` 为千分位专门写了一条规则，而**它在生产路径上从来没被走到过** ——
    切分排在它前面。注释与事实对不上。
    """
    assert split_segments("600519 2023 年营运资金 1,764.7491 亿元") == [
        "600519 2023 年营运资金 1,764.7491 亿元"
    ]


def test_半角逗号在别处照样断句():
    """判据只看标点：半角逗号**两侧都是数字**时才不是断句符。"""
    assert split_segments("甲,乙") == ["甲", "乙"]
    assert split_segments("速动比率 3.67,毛利率 91.96%") == [
        "速动比率 3.67",
        "毛利率 91.96%",
    ]
    assert split_segments("甲。乙；丙，丁") == ["甲", "乙", "丙", "丁"]


def test_千分位金额核得出一致(registry, source):
    """端到端：带千分位的金额不再被判成一个理直气壮的「不一致」。"""
    rep = read_input(
        "600519 2023 年营运资金 1,764.7491 亿元。", registry, source=source
    )
    assert _verdicts(rep) == [Verdict.CONSISTENT]
    assert rep.claims[0].stated.text == "1,764.7491 亿元"


def test_并列的两个数不再被切开各判一次(registry, source):
    """顺带堵住的同形坑：`分别是 1,2` 原先被切成两段、两个数各自判一次。

    而 `numbers_in()` 抬头写死了「一句话里剩下两个数时不挑一个」。
    """
    assert split_segments("600519 2023 年流动比率分别是 4.5,5.0") == [
        "600519 2023 年流动比率分别是 4.5,5.0"
    ]
    rep = read_input(
        "600519 2023 年流动比率分别是 4.5,5.0。", registry, source=source
    )
    assert _verdicts(rep) == [Verdict.NOT_COVERED]
    assert "不止一个数" in rep.claims[0].reason


@pytest.mark.parametrize("prefix", ["\ufeff", "\ufeff\n", "  \ufeff\r\n \ufeff\t"])
def test_pasted_bom_cannot_become_an_extra_claim(monkeypatch, prefix):
    monkeypatch.setattr(api, "_provider", lambda: None)
    text = "贵州茅台 2023 年毛利率 91.96%。"
    status, body = api.verify_endpoint({"text": prefix + text + "\ufeff"})
    assert status == 200
    assert body == api.verify_endpoint({"text": text})[1]
    assert len(body["report"]["claims"]) == 1


def test_bom_does_not_join_separate_amounts_or_authorize_blank_input(monkeypatch):
    monkeypatch.setattr(api, "_provider", lambda: None)
    assert api.verify_endpoint({"text": " \ufeff \n\ufeff"})[0] == 400
    text = "600519 2023 年毛利率 9\ufeff1.96%。"
    assert split_segments(text) == ["600519 2023 年毛利率 9 1.96%"]
    _, body = api.verify_endpoint({"text": text})
    assert body["report"]["claims"][0]["verdict"] == "NOT_COVERED"
    assert api.verify_endpoint({"text": "\ufeff" * api.MAX_VERIFY_BYTES + text})[0] == 400


@pytest.mark.parametrize("separator", [", ", " , ", ",\ufeff", ",\n", "\n, ", ",\u202f", ",\u3000"])
def test_pasted_grouped_amount_stays_one_claim(registry, source, separator):
    text = f"600519 2023 年营运资金 1{separator}764.7491 亿元。"
    report = read_input(text, registry, source=source)
    assert _verdicts(report) == [Verdict.CONSISTENT]
    assert report.claims[0].stated.text == "1,764.7491 亿元"
    assert report.claims[0].stated.value == Decimal("176474910000")


def test_repeated_grouping_distinguishes_revenue_from_following_company():
    text = "600519 2023 年营运资金 176, 474,\n910, 000 元, 600309 2019 年毛利率 50%"
    assert split_segments(text) == [
        "600519 2023 年营运资金 176,474,910,000 元", "600309 2019 年毛利率 50%",
    ]
    for following in ["600309 2019 年毛利率 50%", "2023 年毛利率 91.96%"]:
        assert split_segments("营运资金 1, " + following) == ["营运资金 1", following]


@pytest.mark.parametrize("amount", [
    "1,7645.7491 亿元", "1,7645 亿元", "1000,111 亿元", "1, 2", "分别为 1, 764",
    "1,76,491 亿元", "4.5, 5.0", "1, 7645.7491 亿元", "1,764,5000.01 元",
])
def test_ambiguous_or_malformed_grouping_does_not_compare_a_partial_amount(registry, source, amount):
    report = read_input("600519 2023 年营运资金 " + amount, registry, source=source)
    assert _verdicts(report) == [Verdict.NOT_COVERED]


@pytest.mark.parametrize("amount", [
    "１, 764.7491 亿元", "1, ７６４.7491 亿元", "1，764.7491 亿元", "１，７６４．７４９１ 亿元", "１,７６４．７４９１ 亿元",
    "1，\n764.7491 亿元", "176，474，910，000 元", "176，474, 910，000 元",
])
def test_fullwidth_group_separator_requires_a_three_digit_group(registry, source, amount):
    report = read_input("600519 2023 年营运资金 " + amount, registry, source=source)
    claim, = report.claims
    assert claim.stated.value == Decimal("176474910000")
    # 一元精度和万分之一亿元精度不同，不能因为归一后的数值相同就给出同一判定。
    if amount.endswith("亿元"):
        assert claim.stated.tolerance == Decimal("5000")
        assert claim.verdict is Verdict.CONSISTENT
    else:
        assert claim.stated.tolerance == Decimal("0.5")
        assert claim.verdict is Verdict.INCONSISTENT


def test_fullwidth_separator_still_delimits_two_companies_or_new_years():
    for following in ["600309 2019年毛利率 50%", "2023年毛利率 91.96%", "2019 至 2023 年"]:
        assert split_segments("毛利率 1，" + following) == ["毛利率 1", following]
