"""无状态请求–响应端点（`02-04` T1）。

契约是**纯函数**，不是 HTTP：`answer_endpoint(payload) -> (状态码, 响应体)`。
HTTP 那一层由部署方给 —— 理由见包的 docstring。

## 三条硬约束，逐条有测试守着

1. **任何输入都不返回 5xx。** 部署文件损坏导致注册表不可用时单独报服务故障。 这是 `D-022` 那条纪律延到 HTTP 边界：
   「每一步的失败都落成拒答，不抛异常」。一个 500 对用户来说是「它坏了」，
   而这个系统的正确行为是**说清为什么给不出答案**。
2. **响应里的 `page` 逐字是 `render_answer()` 的输出。** 不另写一版渲染 ——
   另写一版就等于对外展示了一个没被 `AC-06` 量过的东西（`D-032`）。
3. **只收一个问题字符串。** 没有文件上传、没有 CSV、没有表格粘贴（`D-010`）。

## 无状态

模块里没有任何跨请求的可变容器。唯一的缓存是只读注册表与覆盖清单，
两者都可由磁盘重新推导 —— `D-021` 豁免三里明确允许的**可丢弃缓存**。
`tests/test_service.py` 用语法树查「模块级没有可变容器、没有 `global`」。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import sys
from functools import lru_cache
from pathlib import Path
from urllib.parse import parse_qs

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT / "src") not in sys.path:  # pragma: no cover - 部署环境各不相同
    sys.path.insert(0, str(REPO_ROOT / "src"))

from agent.answer import answer_question, render_answer  # noqa: E402
from agent.verify import read_input, render_report  # noqa: E402
from semantic_layer.explain import render_explanation  # noqa: E402
from semantic_layer.resolve import Registry  # noqa: E402

from . import coverage as cov  # noqa: E402
from . import model  # noqa: E402
from ._body import read_json  # noqa: E402

__all__ = [
    "MAX_QUESTION_BYTES",
    "MAX_VERIFY_BYTES",
    "TOKEN_ENV",
    "TOKEN_HEADER",
    "answer_endpoint",
    "authorized",
    "coverage_endpoint",
    "verify_endpoint",
    "needs_token",
    "presented_token",
    "serve",
]

#: 令牌从环境变量读，**不进仓库**。
TOKEN_ENV = "FINAUDIT_API_TOKEN"

#: 🔴 **我们的令牌走自己的头，不占 `Authorization`。**
#:
#: 因为托管平台可能自己就要用 `Authorization`：`N-63` 裁定的 HF Spaces，
#: 按 `D-005` 必须建成 **private**（`D-005` 允许对外的是「可访问的链接」，不是源码），
#: 而 private Space 的平台门禁吃的就是 `Authorization: Bearer <hf_token>`。
#: 两个都往一个头上塞，只能塞进去一个。
#:
#: ⇒ 分开：`Authorization` 留给平台，服务自己的令牌走 `X-Finaudit-Token`。
#: 仍然接受 `Authorization: Bearer`，那是 Space 建成 public 时的路径 ——
#: **少一条兼容不会让谁更安全，只会让部署那天多一个说不清的 401。**
TOKEN_HEADER = "X-Finaudit-Token"


def needs_token(host: str) -> bool:
    """这次监听要不要令牌。**判据只有一句：外面够得着吗。**

    绑在回环地址上 = 只有本机能连 ⇒ 开发用，不要令牌。
    绑在别的地址上 = 网络上够得着 ⇒ **必须**有令牌。

    ## 为什么用「绑在哪」判，而不是「有没有设令牌」

    「设了就检查、没设就放行」是个**静默失败**的设计：部署时忘了配环境变量，
    服务照常起来，而且完全敞开 —— 没有任何一处会响。
    按监听地址判则相反：忘了配令牌，服务**起不来**并说明原因。
    **失败方向要选吵的那个。**
    """
    return host not in ("127.0.0.1", "::1", "localhost")


def presented_token(get_header):
    """调用方出示的令牌。`get_header(name)` 取一个请求头，取不到给 `None`。

    先看 `X-Finaudit-Token`，再退到 `Authorization: Bearer` —— 顺序不能反：
    平台的门禁令牌也在 `Authorization` 上，先读它就会拿平台的令牌来跟我们的比，
    然后给出一个「令牌不对」的 401，而两个令牌其实都是对的。
    """
    direct = get_header(TOKEN_HEADER)
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    auth = get_header("Authorization")
    prefix = "Bearer "
    if isinstance(auth, str) and auth.startswith(prefix):
        return auth[len(prefix):]
    return None


def authorized(presented, token) -> bool:
    """出示的令牌对不对。

    ⚠️ **用 `hmac.compare_digest` 而不是 `==`**：字符串相等在第一个不同的字节上就返回，
    比较耗时随「猜对了几个字符」变化，可以被用来逐字节试出令牌。
    """
    if not token:
        return True  # 不需要令牌的那种监听，上游已经判过（`needs_token`）
    if not isinstance(presented, str):
        return False
    # 🔴 **两边都先编成 bytes。** `hmac.compare_digest` 的 `str` 版本只接受
    # 全 ASCII 的字符串，任一边出现非 ASCII 字符它**抛 `TypeError`** ——
    # 而 `presented` 来自请求头，也就是说**调用方送一个字节就能把鉴权打成 500**。
    # bytes 版本没有这个限制。
    #
    # 2026-09-08 实测触发：把服务挂进 cninfo 那个 FastAPI 应用、令牌设成一串中文，
    # 每一次带令牌的请求都 500。本仓 45 条服务测试一条都没红 ——
    # 它们喂的是 **body**，没有一条喂过**头部取值**（`test_service.py` 的
    # 「任何输入都不许 5xx」那一节，输入面漏了一半）。
    # `surrogatepass` 而不是默认错误处理：孤立代理字符（`chr(0xD800)` 之流）
    # 用默认的 `encode("utf-8")` 会抛 `UnicodeEncodeError` —— 又是同一个洞。
    # ⚠️ 不写成 `try/except: return False`：那会让「编不出来的输入」比
    #    「编得出来的输入」提前返回，等于自己在比对上开一条时序旁路。
    #    `surrogatepass` 让这条路径**无分支**。
    return hmac.compare_digest(
        presented.encode("utf-8", "surrogatepass"),
        str(token).encode("utf-8", "surrogatepass"),
    )


#: 问题字符串的上限。**不是安全边界，是礼貌边界** ——
#: 意图解析对超长输入不会崩，只会拒答；这条只是不让一次请求拖着几 MB 的正文走。
MAX_QUESTION_BYTES = 2000

#: 核查入口那一段话的上限。**比问题宽，因为它本来就是一段话**，
#: 不是一个问句 —— 一段券商 AI 的结论段落轻易过 2000 字节。
#:
#: ⚠️ **这一条原来的注释写错了**，说超长输入「只会切出很多条 `NOT_CHECKABLE`」。
#: 独立复核（2026-09-11）实测：8000 字节切出 **533 段**，而**带数的每一段都要
#: 完整走一遍取数 + 求值**，接上模型时还是 533 次模型调用。
#: ⇒ 真正的闸门是 `agent.verify.MAX_CHECKABLE_CLAIMS`（每请求可核声明条数）；
#: 这个字节数只是不让一次请求拖着几 MB 的正文走。
MAX_VERIFY_BYTES = 8000


@lru_cache(maxsize=1)
def _registry():
    """口径注册表。**只读，可丢弃** —— 清掉重新从 `metrics/` 加载得到同一份。"""
    return Registry.load_for_query(REPO_ROOT / "metrics")


def _available_registry():
    """服务自身的配置故障与用户输入分开处理，不能把坏注册表当成未定义的指标。"""
    from yaml import YAMLError

    try:
        registry = _registry()
    except (OSError, ValueError, YAMLError):
        return None
    return registry if registry.definitions else None


_REGISTRY_DOWN = "指标定义暂不可用，请稍后重试。"


@lru_cache(maxsize=1)
def _provider():
    """模型配置，没配就是 `None`。**只读一次**，与 `_registry()` 同 —— 换配置要重启。"""
    return model.provider_from_env()


def _aliases(registry: Registry | None = None) -> tuple:
    """给模型看的候选清单。

    🔴 **与 `parse_intent` 用来校验的是同一张表**（都来自 `_registry().by_alias`）。
    另抄一份给模型看，两份就会分叉，而那时模型会被要求去挑一条不存在的东西。
    """
    return tuple(sorted((registry or _registry()).by_alias))


def _flags(registry: Registry | None = None):
    """只从本次查询的注册表取释义，避免证据页与校验依据来自不同版本。"""
    return (registry or _registry()).vocabulary.descriptions


# 释义、别名和注册表共享一份快照，原有的清缓存入口也必须刷新同一份数据。
_flags.cache_clear = _registry.cache_clear
_aliases.cache_clear = _registry.cache_clear
_source = cov.read_source


class _NoRow:
    """「哪一份都没有这一行」时的取数位。

    它存在的唯一理由是**别去冒充一份真实年报**。上游拿到它会正常走到
    `UNAVAILABLE` 拒答（`D-003`：拒答是正确输出），而证据页上的出处一栏
    说的是「查过这几份，都没有这一行」—— 一句能被核对的实话。
    """

    def __init__(self, sources, stock_code, fiscal_year, *, conflict=False):
        self._sources = sources
        self.conflict = conflict
        self.stock_code = None if stock_code is None else str(stock_code)
        self.fiscal_year = fiscal_year
        self.row: dict = {}
        self.found = False

    @property
    def batch_id(self) -> str:
        if self.conflict:
            refs = "、".join(sorted(f"{s.fixture_id}@{s.sha256[:12]}" for s in self._sources))
            return f"数据源冲突：{refs}，{self.stock_code}/{self.fiscal_year}"
        names = "、".join(s.fixture_id for s in self._sources) or "（一份都没有）"
        return (
            "查过的数据源：" + names
            + "；都没有 " + str(self.stock_code) + "/" + str(self.fiscal_year) + " 这一行"
        )

    def by_field(self, path):  # pragma: no cover - 没有行就不会取到字段
        return None


class _Sources:
    """把若干份数据源接成 `answer_question` 认得的那一个。

    ⚠️ **不是「挑一份」**：`eval/run.py` 那边多于一份就拒绝运行，理由是
    「运行器不替人挑一份，挑错了整批结论都建立在错的数据上」。
    那条理由在**评测**里成立（一次跑一整批，必须同源）；
    在**服务**里不成立 —— 每次请求只问一家公司一年，
    「哪一份有这一行」是确定的，不需要谁去挑。

    同一主体和年度有重复记录时拒答，不让文件名顺序决定答案。
    """

    def __init__(self, paths):
        self._sources = cov.sources(paths)
        self.stock_code = None
        self.fiscal_year = None
        self.row: dict = {}
        self.found = False

        # `N-65`：把每一份的简称表并起来。
        # 🔴 **两份对同一个简称给出不同代码时，那个简称整条丢掉。**
        # 同一条「分不清就不猜」的纪律：留下任意一个，用户拿到的是一个
        # 看起来完全正常的错答案；丢掉，他拿到的是一句「认不出这家公司」。
        names: dict = {}
        natures: dict = {}
        冲突: set = set()
        for src in self._sources:
            冲突.update(src.ambiguous_names)
            src_natures = getattr(src, "entity_natures", None) or {}
            for 名, 码 in (getattr(src, "entity_names", None) or {}).items():
                if 名 in names and names[名] != 码:
                    冲突.add(名)
                names[名] = 码
                # `G4` 要用它标出虚构公司。
                # 🔴 **任一份源说 synthetic 就是 synthetic**，不是后写覆盖。
                #    2026-09-10 独立复核实测：写成 `natures[名] = ...` 时，
                #    两份源对同一个名字给出不同 nature 会是**最后一份赢** ——
                #    real→syn 的顺序保守，syn→real 的顺序把合成标成了真实。
                #    而上面那个冲突检测比的是**代码**，同名同码不同 nature 穿得过去。
                #    彼时安全只因为 `coverage.SOURCE_DIRS` 恰好把 real 排在前面 ——
                #    那是排序巧合。`D-010` 的方向必须由代码保证，不靠顺序。
                这一份 = src_natures.get(名, "synthetic")
                if natures.get(名) != "synthetic":
                    natures[名] = 这一份
        for 名 in 冲突:
            names.pop(名, None)
            natures.pop(名, None)
        self.entity_names = names
        self.entity_natures = natures
        #: 被丢掉的那些。留着是为了**将来能说清为什么认不出** ——
        #: 「两份数据源对这个简称给的代码不一样」比「认不出」有用得多。
        self.ambiguous_names = frozenset(冲突)

    @property
    def batch_id(self) -> str:
        """还没定位到某一行时，说清**手上有哪几份**，不编一个行号。"""
        return "sources:" + "+".join(s.batch_id for s in self._sources)

    def at(self, stock_code, fiscal_year):
        """哪一份有这一行就用哪一份。

        🔴 **都没有的时候不许退回「第一份」。** 那份文件是某一家真实公司的年报，
        退回它意味着证据页会印出**那家公司的名字与它的 PDF 指纹**，
        而提问问的是另一家 —— 拼出来就是一条伪造的出处。
        2026-09-06 浏览器实跑撞到过：问 000651，页面答「万华化学 000651 ·
        2023 年年度报告（年报 PDF SHA-256 87411c60…）」。

        ⇒ 都没有就返回一个**说清「查了哪几份、都没有」**的空位。
        """
        key = str(stock_code), int(fiscal_year)
        matches = [s for s in self._sources if key in s.row_keys]
        if len(matches) > 1:
            return _NoRow(matches, stock_code, fiscal_year, conflict=True)
        if matches:
            return matches[0].at(*key)
        return _NoRow(self._sources, stock_code, fiscal_year)

    def by_field(self, path):  # pragma: no cover - 未定位时不会被取数
        return None


def _pick_source():
    paths = cov.source_paths()
    return _Sources(paths) if paths else None


def answer_endpoint(payload) -> tuple:
    """`POST /answer`。返回 `(状态码, 响应体)`。

    **只有两种 4xx**：请求体不是一个带 `question` 字符串的对象、或者字符串太长。
    其余一切 —— 认不出指标、没有这家公司、口径不许作答 —— 都是 **200 + 一次拒答**，
    因为那些是**正常业务结果**，不是错误（`D-003`）。
    """
    if not isinstance(payload, dict):
        return 400, {"detail": "请求体要是一个 JSON 对象，且带一个 question 字段"}
    # `D-010`：只收问题字符串。多给的字段一律不看 —— 不解释、不报错，也不接。
    question = payload.get("question")
    if not isinstance(question, str) or not question.strip():
        return 400, {"detail": "question 要是一个非空字符串"}
    # ⚠️ `surrogatepass`，理由与 `_token_ok` 那一处逐字相同：
    #    `json.loads` 对一个孤立代理的转义写法**不报错**，返回的字符串里就带着它，
    #    而默认的 `encode("utf-8")` 会抛 `UnicodeEncodeError` —— 一路穿出去就是 5xx。
    #    头部那一侧 2026-09-08 已经补过，**body 这一侧当时漏了**；
    #    测试面也是镜像的：`坏头部` 表里有 `chr(0xD800)`，`畸形输入` 表里没有。
    #    2026-09-10 独立复核用一个 22 字节的纯 ASCII 请求体把它打穿了。
    if len(question.encode("utf-8", "surrogatepass")) > MAX_QUESTION_BYTES:
        return 400, {"detail": "question 太长（上限 " + str(MAX_QUESTION_BYTES) + " 字节）"}

    registry = _available_registry()
    if registry is None:
        return 503, {"detail": _REGISTRY_DOWN}

    # `N-64`：模型接在这里，而不是接在 `agent/` 里。
    # `agent/intent.py` 只收一个 `(question) -> str` 的可调用对象，
    # **它不知道对面是什么**，也不 import 任何客户端 —— 这条边界是架构本身，
    # 不是风格偏好（`D-001` / `D-003`）。没配模型时 `asker is None`，整条路径离线跑完。
    provider = _provider()
    asker = model.Asker(provider, _aliases(registry)) if provider is not None else None

    answer = answer_question(
        " ".join(question.split()), registry, source=_pick_source(), ask_model=asker
    )
    defn = registry.definitions.get(answer.metric_id) if answer.metric_id else None
    body = {
        "answer": answer.to_dict(),
        # 逐字是 `render_answer()` 的输出。**不另写一版**（`D-032`）。
        "page": render_answer(answer, defn, _flags(registry)),
    }
    # 拒答理由是「数据源里没这一行」时，补一句**覆盖面**的话 ——
    # 「我们没有这家公司」与「这家公司没有这个指标」是两件事（见 `coverage.why_not`）。
    refusal = answer.refusal or {}
    if refusal.get("code") == "UNAVAILABLE" and refusal.get("source") == "answer:数据源":
        body["coverage_note"] = cov.why_not(answer.entity, answer.period)
    # 「配了模型、这次没接通」与「本来就没配模型」会给出**一模一样的拒答**，
    # 而那两件事对复核者不是一回事 —— 不说，同一个问题两次不同结果就无从解释。
    #
    # ⚠️ 它**不进证据页**（`render_answer` 的输出）。证据页讲的是「这次回答的依据」；
    #    「模型没接通」是服务的运行状况，不是任何口径依据。混进去会让证据页
    #    开始承载运维信息，而这一页的价值恰恰来自它只讲一件事。
    if asker is not None and asker.error:
        body["model_note"] = (
            "配了指标归一模型，但这次没问上（" + str(asker.error) + "）。"
            "上面的判断只用了别名表 —— 模型接通时，同一个说法可能能被认出来。"
        )
    return 200, body


def verify_endpoint(payload) -> tuple:
    """`POST /verify`。**这是 `D-041` 的那一个输入框。** 返回 `(状态码, 响应体)`。

    与 `answer_endpoint` 的关系：**这一个是上层，那一个是下层，两个都留着。**

    - `/verify` 收一段话，自己判它是提问还是待核声明（`D-041` §1），
      是提问就原样走下层那条路，**问答能力没有消失，它就在核查里面**；
    - `/answer` 不动。`frozen-01` / `frozen-02` 的评测臂打的就是它，
      而 `D-012` 不许动已冻结的那半 —— 换掉它等于换掉评测臂脚下的地面。
      上面这半由 `frozen-03` 单独覆盖（`D-041` §5）。

    4xx 的判据与 `/answer` 逐字相同：只有「请求体不是带 `text` 字符串的对象」
    与「字符串太长」两种。认不出指标、没有这家公司、核不了 —— 全是
    **200 + 一份说清为什么的核查报告**（`D-003`）。
    """
    return _verify(payload)


def _verify(payload, progress=None) -> tuple:
    """本地演示和 /verify 共用整个核查过程。HTTP 层可按需订阅进度。"""
    if not isinstance(payload, dict):
        return 400, {"detail": "请求体要是一个 JSON 对象，且带一个 text 字段"}
    # `D-010` 边界补充：**只收一段话**。不收文件、不收结构化载荷、不落盘。
    # 多给的字段一律不看 —— 不解释、不报错，也不接。
    text = payload.get("text")
    if not isinstance(text, str) or not text.replace("\ufeff", " ").strip():
        return 400, {"detail": "text 要是一个非空字符串"}
    # `surrogatepass` 的理由与 `answer_endpoint` 那一处逐字相同，不重复。
    if len(text.encode("utf-8", "surrogatepass")) > MAX_VERIFY_BYTES:
        return 400, {"detail": "text 太长（上限 " + str(MAX_VERIFY_BYTES) + " 字节）"}

    registry = _available_registry()
    if registry is None:
        return 503, {"detail": _REGISTRY_DOWN}
    if progress:
        progress("输入已校验，正在核对口径与数据。")

    provider = _provider()
    asker = model.Asker(provider, _aliases(registry)) if provider is not None else None

    report = read_input(
        text, registry, source=_pick_source(), ask_model=asker
    )
    if progress:
        progress(f"已按{report.read_as.value}处理，正在生成证据页。")
    evidence = []
    body = {
        "report": report.to_dict(),
        # 逐字是 `render_report()` 的输出。**不另写一版**（`D-032`）。
        "page": render_report(report, registry, _flags(registry), evidence_out=evidence),
    }
    # 与原文中的声明顺序一一对应。未产生答案的条目保留 null 占位。
    body["evidence"] = evidence
    # 与 `/answer` 同一条理由：「配了模型没接通」与「本来就没配模型」
    # 会给出一模一样的结果，而那两件事对复核者不是一回事。
    if asker is not None and asker.error:
        body["model_note"] = (
            "部分或全部指标归一请求未成功（" + str(asker.error) + "）。"
            "各条实际采用的识别方式见对应证据页。"
        )
    return 200, body


def _metric_entry(key, metric) -> dict:
    return {"id": key, "name": metric.display_name, "version": metric.version,
            "aliases": list(metric.aliases)}


def _metric_catalog() -> list[dict]:
    """列的是已登记口径。是否有足够的已核字段，仍需提交后经取数与执行闸门判断。"""
    registry = _available_registry()
    if registry is None:
        return []
    return [_metric_entry(key, metric) for key, metric in sorted(registry.definitions.items())]


def _coverage_http(path: str) -> tuple:
    """仅支持按登记 ID 查原文的 HTTP 服务声明此能力。旧挂载仍可提供原有清单。"""
    query = parse_qs(path.partition("?")[2], keep_blank_values=True)
    if "metric" not in query:
        status, body = coverage_endpoint()
        if status == 200 and body.get("metrics"):
            body = dict(body, metric_details=True)
        return status, body
    names = query["metric"]
    if len(query) != 1 or len(names) != 1 or not re.fullmatch(r"[a-z][a-z0-9_]{0,127}", names[0]):
        return 400, {"detail": "请指定一个登记指标标识。"}
    registry = _available_registry()
    if registry is None:
        return 503, {"detail": _REGISTRY_DOWN}
    # 参数只能在同一份注册表中查找，不解析为路径或文件名。
    key = names[0]
    metric = registry.definitions.get(key)
    if metric is None:
        return 404, {"detail": "未找到该指标，请刷新覆盖清单。"}
    page = render_explanation(metric, _flags(registry))
    return 200, dict(_metric_entry(key, metric), page=page, page_sha256=hashlib.sha256(page.encode()).hexdigest())


def coverage_endpoint() -> tuple:
    """`GET /coverage`。**先让人看清能问什么，再让他问。**"""
    body = dict(cov.summary(), metrics=_metric_catalog())
    if not body["metrics"]:
        body["notice"] += _REGISTRY_DOWN
    return 200, body


# --------------------------------------------------------------------------
# 运行器：**stdlib，零依赖**
# --------------------------------------------------------------------------
#
# `N-63` 裁定 (a)：找一个**按请求触发、能缩到零**的地方跑它。
# 那类平台（Cloud Run / Fly Machines / Render 之流）要的只有两件事 ——
# 监听 `$PORT`、绑 `0.0.0.0`。所以这个 stdlib 运行器就够用，
# **不需要为了上线引进一个 Web 框架**（服务端依赖闭包实测只有 PyYAML 一个）。
#
# ⚠️ 它是单线程的。**`/verify` 让「一次请求就是读几个 YAML 加一次算术」
# 这句话差点不成立**：一段话会被切成若干条声明，每一条都完整走一遍
# 取数 + 求值（独立复核 2026-09-11 实测一次请求 533 条）。
# ⇒ 闸门加在 `agent.verify.MAX_CHECKABLE_CLAIMS` 上（现为 24），**不是**往这里加线程池 ——
# 加线程池等于开始在这一层维护并发状态，而无状态是 `D-021` 豁免三的前提。

_NDJSON = "application/x-ndjson"


def _encode_json(value):
    # 题面可能含孤立代理字符。仅把它们转义回 JSON，中文直接输出 UTF-8。
    return json.dumps(value, ensure_ascii=False).encode("utf-8", "backslashreplace")


def _stream_verify(payload, writer, send_headers, send_json):
    """校验通过才开流。每条进度单独刷出，最后一行原样交付同一次核查的结果。"""
    opened = False

    def emit(event):
        nonlocal opened
        if not opened:
            send_headers(200, _NDJSON)
            opened = True
        writer.write(_encode_json(event) + b"\n")
        writer.flush()

    try:
        status, body = _verify(payload, lambda message: emit({"progress": message}))
        if status == 200:
            emit(body)
        elif not opened:
            send_json(status, body)
    except (ConnectionError, TimeoutError):
        return  # 浏览器已断开，停止当前请求，不重复核查或补发响应。


def serve(host: str | None = None, port: int | None = None):  # pragma: no cover - 手工用
    """起服务。`python -m service.api` 就是它。

    `host` / `port` 不给时从环境读（`HOST` / `PORT`）—— 缩到零的托管平台
    是靠 `$PORT` 告诉你监听哪里的。
    """
    from http.server import BaseHTTPRequestHandler, HTTPServer

    host = host if host is not None else os.environ.get("HOST", "127.0.0.1")
    port = port if port is not None else int(os.environ.get("PORT", "8100"))
    token = os.environ.get(TOKEN_ENV) or ""

    # 🔴 **外面够得着就必须有令牌，否则拒绝启动。**
    # 这里刻意不是「没设令牌就放行」—— 那样部署时忘了配环境变量，
    # 服务会照常起来并且完全敞开，没有任何一处会响。
    if needs_token(host) and not token:
        raise SystemExit(
            "拒绝启动：监听 " + host + " 是网络上够得着的地址，但没有设 " + TOKEN_ENV + "。\n"
            "要么设一个令牌，要么绑回环地址（127.0.0.1）只给本机用。"
        )

    class Handler(BaseHTTPRequestHandler):
        timeout = 10

        def _headers(self, status, mime, size=None):
            self.send_response(status)
            self.send_header("Content-Type", mime + "; charset=utf-8")
            if status == 200 and self._route() == "/verify":
                self.send_header("Vary", "Accept")
            if size is not None:
                self.send_header("Content-Length", str(size))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()

        def _send(self, status: int, body: dict):
            raw = _encode_json(body)
            try:
                self._headers(status, "application/json", len(raw))
                self.wfile.write(raw)
            except (ConnectionError, TimeoutError):
                # 页面切换或输入变化会取消进行中的请求。
                self.close_connection = True

        def _route(self):
            # 只认单独运行与挂载在 /audit 这两个入口，不按任意后缀分发。
            return self.path.partition("?")[0].removesuffix("/").removeprefix("/audit")

        def _not_found(self):
            self._send(404, {"detail": "只有 GET /coverage、POST /verify 与 POST /answer"})

        def _ok(self) -> bool:
            """鉴权。**失败给 401，不给 200 + 拒答。**

            拒答是「你问的这个我答不了」，是业务结果；
            认证失败是「我不知道你是谁」，连业务都还没开始。两件事不混。
            """
            if authorized(presented_token(self.headers.get), token):
                return True
            self._send(401, {"detail": "缺少或不正确的令牌（" + TOKEN_HEADER + "）"})
            return False

        def do_GET(self):
            if not self._ok():
                return
            if self._route() == "/coverage":
                self._send(*_coverage_http(self.path))
            else:
                self._not_found()

        def do_POST(self):
            if not self._ok():
                return
            route = self._route()
            if route == "/verify":
                endpoint, limit = verify_endpoint, MAX_VERIFY_BYTES
            elif route == "/answer":
                endpoint, limit = answer_endpoint, MAX_QUESTION_BYTES
            else:
                return self._not_found()

            status, payload = read_json(self.headers, self.rfile, limit)
            if status != 200:
                return self._send(status, payload)
            # 仅单独、显式请求 NDJSON 时开流。通配符、多值或旧客户端仍收 JSON。
            accept = self.headers.get_all("Accept", [])
            if route == "/verify" and len(accept) == 1 and accept[0].strip(" \t").lower() == _NDJSON:
                return _stream_verify(payload, self.wfile, self._headers, self._send)
            self._send(*endpoint(payload))

        def log_message(self, *args):
            # 不打访问日志。**问题字符串是用户输入**，打进日志就等于开始留存它，
            # 而「把存储清空不丢任何东西」是 `D-021` 豁免三的第二条判据。
            pass

    HTTPServer((host, port), Handler).serve_forever()


if __name__ == "__main__":  # pragma: no cover
    serve()
