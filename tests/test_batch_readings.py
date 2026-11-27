"""`scripts/batch_extract.py` 的两个读数（`D-049` / `N-99` 判据）。

这个脚本不是门禁，但它数出来的两个数要写进批跑报告：
「整份完成数」与「可用字段 / 计划字段」。数错了，报告就错了，所以计数逻辑单独钉住。
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import batch_extract as be  # noqa: E402

PLANNED = ["bs.a", "bs.b", "is.c", "notes.d"]


def _rows():
    return [
        {"stock": "600001", "status": "OK", "fields": list(PLANNED), "unavailable": [], "planned": PLANNED},
        {
            "stock": "600002",
            "status": "PARTIAL",
            "fields": ["notes.d"],
            "unavailable": [
                {"field_id": "bs.a", "scope": "table", "reason": "锚点 = 0"},
                {"field_id": "bs.b", "scope": "table", "reason": "锚点 = 0"},
                {"field_id": "is.c", "scope": "field", "reason": "零命中"},
            ],
            "planned": PLANNED,
        },
        {"stock": "600003", "status": "REFUSED", "code": "UNAVAILABLE", "planned": PLANNED},
        {"stock": "600004", "status": "EXCEPTION", "error": "AmbiguousColumnRole", "planned": PLANNED},
    ]


def test_整份完成数只数一个字段都不缺的():
    readings = be.field_readings(_rows())
    assert readings["reports"] == 4
    assert readings["complete"] == 1


def test_可用字段的分子分母各自报出来():
    """分母是每份报告的计划字段之和，拒答与异常的报告照样进分母、分子记 0。"""
    readings = be.field_readings(_rows())
    assert readings["available"] == 4 + 1
    assert readings["planned"] == 4 * len(PLANNED)


def test_逐字段分清整表拒_单字段拒_整份没出来():
    per = be.field_readings(_rows())["per_field"]
    assert per["bs.a"] == {"extracted": 1, "table": 1, "field": 0, "whole": 2}
    assert per["is.c"] == {"extracted": 1, "table": 0, "field": 1, "whole": 2}
    assert per["notes.d"] == {"extracted": 2, "table": 0, "field": 0, "whole": 2}


def test_有记录不等于有值_不带值的记录单独数():
    """`ROW_ABSENT` / `ATTEMPTED_UNKNOWN` 也是记录，但公式拒算它们（`formula._operand`）。
    「可用字段」里含多少条这种记录要单独报，否则分子看起来比能算的多。"""
    rows = _rows()
    rows[0]["no_value"] = {"bs.b": "row_absent"}
    readings = be.field_readings(rows)
    assert readings["available"] == 5
    assert readings["no_value"] == {"row_absent": 1}


def test_闸门通过的份数单独报():
    """资产负债表整表拒答时恒等式三项都缺，勾稽闸门（`D-018`）不过，这一份一个指标都算不了。
    「可用字段」多不等于能算的多，所以闸门通过的份数单独报。"""
    rows = _rows()
    rows[0]["gate_passed"] = True
    rows[1]["gate_passed"] = False
    assert be.field_readings(rows)["gate_passed"] == 1


def test_旧格式的行没有计划字段时不报逐字段读数():
    """`D-048` 那一批是改前跑的，行里没有 `planned`。宁可不报，也不拿别的东西凑一个分母。"""
    old = [{"stock": "600001", "status": "OK", "fields": PLANNED}]
    assert be.field_readings(old) is None
