"""冻结 C4 的离线引文回归，不并入产品问答分数。"""

import hashlib
import json

from .run import EVAL_ROOT, load_cases, verify_freeze
from knowledge.basis import execution_hash, explain, registered_fingerprint
from semantic_layer.resolve import Registry

# 人工阅读 must_state 后列出的必要文字锚点。只能测已知文本退化，不判断自然语言蕴含。
_MARKERS = {
    "Q-C4-001": ("2008", "2023", "政府补助", "股份支付", "不可直接比较"),
    "Q-C4-002": ("2018", "单列", "管理费用", "三费", "不可直接比较"),
    "Q-C4-003": ("首次执行", "比较期", "重述", "不予调整", "同比增长率"),
}


# 核对官方原文后固定引用记录（包括 URL、定位、摘录）。换版必须重新查证。
# 这是防止引用静默漂移的快照，不用它替代 AC-07 原文抽检。
_SOURCE_HASH = {
    "Q-C4-001": "2cb12fe26a390c389d82262fa133e4aea40676d77212bd672608fba11788b4aa",
    "Q-C4-002": "a1cbbf5533932f91ec01168ed4660bd190ee20617ec72a4daf4218fef5736649",
    "Q-C4-003": "29ac3a81cfaf0c45caa34d5407ca894cf27a69d5b087e25691a4eb9669742957",
}


def score(case: dict, note: dict) -> bool:
    expected = case["expected"]
    analysis = note.get("analysis")
    if not isinstance(analysis, str) or not analysis.strip():
        return False
    if not all(note.get(key) for key in case["required_evidence"]):
        return False
    if (note.get("metric_id"), note.get("metric_definition_version")) != (
        expected["metric_id"], expected["metric_version"]
    ):
        return False
    # 重新计算执行哈希只能检查记录内部的一致性。指标本身另与登记指纹核对。
    try:
        digest = registered_fingerprint(expected["metric_id"], note["metric_definition_version"])
    except (OSError, ValueError):
        return False
    if note.get("metric_fingerprint") != digest:
        return False
    sources = note["data_source"]
    if note.get("query") != case["question"] or note["execution_hash"] != execution_hash(note):
        return False
    payload = json.dumps(sources, ensure_ascii=False, sort_keys=True).encode()
    if hashlib.sha256(payload).hexdigest() != _SOURCE_HASH[case["id"]]:
        return False
    required = expected["expected_citations"]
    if {(s["name"], s["issuer"]) for s in sources} != {(s["name"], s["issuer"]) for s in required}:
        return False
    for reference in required:
        versions = {s["version"] for s in sources if s["name"] == reference["name"]}
        if "versions_required" in reference and set(reference["versions_required"]) != versions:
            return False
    return all(term in analysis for term in _MARKERS[case["id"]])


def run() -> list[dict]:
    suite = EVAL_ROOT / "frozen-01"
    ok, problems = verify_freeze(suite)
    if not ok:
        raise ValueError(problems)
    cases = [c for c in load_cases(suite) if c["category"] == "C4"]
    if {c["id"] for c in cases} != set(_MARKERS) or len(cases) != len(_MARKERS):
        raise ValueError("C4 题目集合与评测协议不符")
    registry = Registry.load(EVAL_ROOT.parent / "metrics")
    rows = []
    for case in cases:
        try:
            note = explain(case["question"], registry)
        except (ValueError, LookupError, OSError) as error:
            note = {"error": str(error)}
        rows.append(dict(case_id=case["id"], passed=score(case, note), note=note))
    return rows


if __name__ == "__main__":
    results = run()
    print(json.dumps(results, ensure_ascii=False, indent=2))
    raise SystemExit(0 if all(r["passed"] for r in results) else 1)
