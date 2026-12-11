"""冻结 C4 的离线引文回归，不并入产品问答分数。"""

import json

from .run import EVAL_ROOT, load_cases, verify_freeze
from knowledge.basis import explain
from semantic_layer.resolve import Registry

# 人工阅读 must_state 后列出的必要文字锚点。只能测已知文本退化，不判断自然语言蕴含。
_MARKERS = {
    "Q-C4-001": ("2008", "2023", "政府补助", "股份支付", "不可直接比较"),
    "Q-C4-002": ("2018", "单列", "管理费用", "三费", "不可直接比较"),
    "Q-C4-003": ("首次执行", "比较期", "重述", "不予调整", "同比增长率"),
}


def score(case: dict, note: dict) -> bool:
    expected = case["expected"]
    if not all(note.get(key) for key in case["required_evidence"]):
        return False
    if (note.get("metric_id"), note.get("metric_definition_version")) != (
        expected["metric_id"], expected["metric_version"]
    ):
        return False
    sources = note["data_source"]
    if not all(all(s.get(k) for k in ("version", "name", "issuer", "locator", "url", "excerpt"))
               for s in sources):
        return False
    required = expected["expected_citations"]
    if {(s["name"], s["issuer"]) for s in sources} != {(s["name"], s["issuer"]) for s in required}:
        return False
    for reference in required:
        versions = {s["version"] for s in sources if s["name"] == reference["name"]}
        if "versions_required" in reference and set(reference["versions_required"]) != versions:
            return False
    return all(term in note.get("analysis", "") for term in _MARKERS[case["id"]])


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
        except (ValueError, LookupError) as error:
            note = {"error": str(error)}
        rows.append(dict(case_id=case["id"], passed=score(case, note), note=note))
    return rows


if __name__ == "__main__":
    results = run()
    print(json.dumps(results, ensure_ascii=False, indent=2))
    raise SystemExit(0 if all(r["passed"] for r in results) else 1)
