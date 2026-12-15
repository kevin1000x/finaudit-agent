"""覆盖面：**我们对哪些公司/哪些年份真的有数据**（`02-04` T2）。

## 为什么这件事要单独有一个模块

`D-039` 要的是给用户用的产品，而产品最容易犯、也最致命的一个错是
**把覆盖面装大**。这个项目的卖点是可审计；一旦对一家没有数据的公司
编出一个数，卖点当场归零 —— 比答错一道题严重得多。

⇒ 覆盖面**由磁盘推导，不手写**（`N-42` 的判据：这道门扫的集合必须
等于它声称在检查的集合）。手写清单会和真实数据源分叉，而分叉的那一刻
它看起来仍然是绿的。

## 真实数据从哪来（`N-61`，2026-09-06 收口）

`data/extracted/*.yaml` 是 `python -m extractor export` 的产物：
跑一次抽取器，**只导出人工逐字段核对过的字段**，带 `kind: real`
与年报 PDF 的 SHA-256。本模块只读它，不自己去解 PDF。

⚠️ **覆盖面的上限是「核对过的」，不是「抽得出的」。**
磁盘上有三份年报 PDF，但只有两家逐字段核对过，所以只有两家在清单里。

## 真实年报须同时满足目录和数据源条件

按目录贴标签是 `N-42` 的形状：往 `data/extracted/` 放一份合成文件，
它就会被标成年报原文，而页面上没有一处露得出来。
`FixtureSource` 与覆盖清单共用同一判据，目录允许、`meta.kind == "real"` 且有 64 位十六进制 PDF 指纹。
认不出就当合成 —— 把真实说成合成只是保守，反过来是这个项目最不能犯的错（`D-010`）。

## ⚠️ 本模块的字符串会被**原样印在纯文本证据页与网页上**

所以里面不许写 Markdown 强调号。写了的话 `**我们没有**` 会带着星号印出来
（2026-09-06 浏览器实跑撞到过一次）。`tests/test_service.py` 有一条守着。
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from agent.answer import FixtureSource

REPO_ROOT = Path(__file__).resolve().parent.parent.parent

#: 找数据源的地方，按优先级。**这是本模块唯一的「配置」，而且它是常量。**
#: 加一个目录进来就等于扩大覆盖面，那是要写在这里、能被 review 的一行。
SOURCE_DIRS = (
    # 只含已核验的公开年报导出。
    ("real", REPO_ROOT / "data" / "extracted"),
    # 合成夹具。**永远标成合成**，不许当成真实覆盖面。
    ("synthetic", REPO_ROOT / "eval" / "frozen-01" / "fixtures"),
)


@dataclass(frozen=True)
class Row:
    """覆盖清单里的一行：某个来源里的某家公司某一年。"""

    nature: str          # "real" | "synthetic"
    fixture_id: str
    stock_code: str
    fiscal_year: int
    #: 公司简称。**只有真实年报才有** —— 合成夹具的「公司名」是虚构的，
    #: 把它显示成公司名等于请人去搜一家不存在的公司。默认空串。
    short_name: str = ""

    def to_dict(self) -> dict:
        return {
            "nature": self.nature,
            "fixture_id": self.fixture_id,
            "stock_code": self.stock_code,
            "fiscal_year": self.fiscal_year,
            "short_name": self.short_name,
        }


def source_paths() -> list[Path]:
    return [
        path for _, directory in SOURCE_DIRS if directory.is_dir()
        for path in sorted(directory.glob("*.yaml"))
    ]


@lru_cache(maxsize=None)
def read_source(path: Path, allow_real: bool = True) -> FixtureSource | None:
    """清单和答题共用快照。跳过无法解码的来源，其他文件仍可独立核查。"""
    import yaml

    try:
        return FixtureSource(path, allow_real=allow_real)
    except (OSError, ValueError, yaml.YAMLError, RecursionError):
        return None


def sources(paths) -> tuple[FixtureSource, ...]:
    files = []
    for path in map(Path, paths):
        allow_real = all(nature == "real" for nature, folder in SOURCE_DIRS if folder == path.parent)
        source = read_source(path, allow_real)
        if source is not None:
            files.append(source)
    return tuple(files)


def coverage() -> tuple:
    """只展示有唯一可定位来源的公司和年度，与实际取数遵守同一个判据。"""
    files = sources(source_paths())
    occurrences = Counter(key for src in files for key in src.row_keys)
    return tuple(
        Row("real" if src.is_real else "synthetic", src.fixture_id, code, year, src.short_name or "")
        for src in files for code, year in src.row_keys
        if occurrences[code, year] == 1 and (code, year) not in src.conflicts
    )


# 文件集合与核查入口每次同时发现。实际文件只在首次加载时解码，显式清理时也清除它。
coverage.cache_clear = read_source.cache_clear


def covered(stock_code, fiscal_year) -> bool:
    if stock_code is None or fiscal_year is None:
        return False
    try:
        year = int(fiscal_year)
    except (TypeError, ValueError):
        return False
    return any(r.stock_code == str(stock_code) and r.fiscal_year == year for r in coverage())


def summary() -> dict:
    """`GET /coverage` 的响应体。**先让人看清能问什么，再让他问。**"""
    rows = coverage()
    real = [r for r in rows if r.nature == "real"]
    synthetic = [r for r in rows if r.nature == "synthetic"]
    return {
        "rows": [r.to_dict() for r in rows],
        "counts": {"real": len(real), "synthetic": len(synthetic), "total": len(rows)},
        # 🔴 这句话不许被前端吞掉。把合成数据说成真实数据，比数据本身更严重（`D-010`）。
        "notice": (
            "真实年报抽取结果 " + str(len(real)) + " 行；"
            "合成夹具 " + str(len(synthetic)) + " 行（虚构公司与数值，不是任何真实公司的年报）。"
            + (
                "当前没有任何真实公司的数据可供核查。"
                if not real else ""
            )
        ),
    }


def why_not(stock_code, fiscal_year) -> str:
    """覆盖面之外的提问，拿到的理由。

    ⚠️ **不许渲染成「该公司没有这个指标」** —— 那是两件事：
    「我们没有这家公司的数据」与「这家公司没有这个指标」，混同就是编。
    """
    rows = coverage()
    same_code = sorted({r.fiscal_year for r in rows if r.stock_code == str(stock_code)})
    if same_code:
        return (
            "我们有 " + str(stock_code) + " 的数据，但没有 " + str(fiscal_year) + " 年；"
            "有的年份是：" + "、".join(str(y) for y in same_code)
        )
    codes = sorted({r.stock_code for r in rows})
    return (
        "我们没有 " + str(stock_code) + " 这家公司的数据 —— "
        "这说的是「我们没有」，不是「这家公司没有这个指标」。"
        "当前有数据的是：" + ("、".join(codes) if codes else "（一家都没有）")
    )
