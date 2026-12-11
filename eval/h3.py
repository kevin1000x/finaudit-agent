"""C5 离线证伪实验。只检验当前材料是否要求建图，不接入产品，不改冻结计分。

python -m eval.h3
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from itertools import permutations

import yaml

from .run import EVAL_ROOT, REPO_ROOT, verify_freeze
from extractor.formula import field_refs, parse_formula
from semantic_layer.resolve import Refusal, Registry

COMPANY = "本公司"
TRADE = re.compile(r"(本公司|[A-Z])(?:又)?(采购自|销售给)(本公司|[A-Z])")
DISTRACTORS = ("D销售给E", "F采购自D", "G销售给H", "H采购自E")
POLICY = "关于修订印发一般企业财务报表格式的通知（财会〔2018〕15 号）"
PathTuple = tuple[str, ...]


def rank(query: str, docs: dict[str, str]) -> list[str]:
    """字二元组 TF-IDF 余弦；仅用文本，分数相同时按段落标识排序。"""
    def tokens(text):
        s = "".join(text.split())
        return Counter(s[i:i + 2] for i in range(len(s) - 1))

    counts = {key: tokens(text) for key, text in docs.items()}
    df = Counter(term for row in counts.values() for term in row)

    def unit(row):
        weights = {
            term: n * (1 + math.log((1 + len(docs)) / (1 + df[term])))
            for term, n in row.items()
        }
        norm = math.hypot(*weights.values()) or 1
        return {term: weight / norm for term, weight in weights.items()}

    q = unit(tokens(query))
    scores = {
        key: math.fsum(q.get(term, 0) * weight for term, weight in unit(row).items())
        for key, row in counts.items()
    }
    return sorted(docs, key=lambda key: (-scores[key], key))


def paths(start: str, edges: list[tuple[str, str]]) -> list[PathTuple]:
    """只在实验进程中遍历简单路径，允许回到起点闭环。"""
    successors = defaultdict(set)
    for a, b in edges:
        successors[a].add(b)
    result = []
    stack = [(start,)]
    while stack:
        path = stack.pop()
        for dest in successors[path[-1]]:
            if dest not in path or dest == start:
                result.append((*path, dest))
                if dest != start:
                    stack.append((*path, dest))
    return sorted(result)


def _retrieval(query, docs, read):
    """摘要器只读命中文本，不能从问题中抄回漏掉的事实。"""
    order = rank(query, docs)
    return [
        {"k": k, "hits": order[:k], "answer": read([docs[key] for key in order[:k]])}
        for k in sorted({1, 3, 5, 10, len(docs)}) if k <= len(docs)
    ]


def _trade(text: str) -> tuple[str, str]:
    match = TRADE.fullmatch(text)
    if not match:
        raise ValueError(f"不识别的受控购销句：{text}")
    a, verb, b = match.groups()
    return (b, a) if verb == "采购自" else (a, b)


def _summarize_trades(texts: list[str]) -> list[PathTuple] | None:
    # 有限个候选次序逐条核对，不建邻接表。缺段时能证实闭环，不能排除闭环。
    facts = {_trade(text) for text in texts}
    complete = []
    for middle in permutations("ABC"):
        p = (COMPANY, *middle, COMPANY)
        if all(edge in facts for edge in zip(p, p[1:])):
            complete.append(p)
    if not complete and len(texts) < 4 + len(DISTRACTORS):
        return None
    return complete


def _cycles(question: str) -> dict:
    # 从题面而非 expected 读取交易。其他四条为明确标注的合成干扰项。
    trades = [m.group() for m in TRADE.finditer("".join(question.split()))]
    if len(trades) != 4:
        raise ValueError("题面必须恰好含四条交易")
    # 交错编号，避免同分时按编号取前四条就能拿全有效信息。
    paragraphs = [text for pair in zip(trades, DISTRACTORS, strict=True) for text in pair]
    docs = {str(i): t for i, t in enumerate(paragraphs, 1)}
    edges = [_trade(t) for t in docs.values()]
    blind = "请识别本公司与 A、B、C 是否存在循环交易，并给出完整路径。"
    return {
        "paragraphs": docs,
        "relations": edges[::2],
        "blind_vector": _retrieval(blind, docs, _summarize_trades),
        "walk": [p for p in paths(COMPANY, edges) if p[-1] == COMPANY and set(p[1:-1]) == set("ABC")],
        "vector": _retrieval(question, docs, _summarize_trades),
    }


def _policy(question: str) -> dict:
    """原题未指明政策。控制实验指定财会〔2018〕15 号，只测显式依据依赖。"""
    registry = Registry.load(REPO_ROOT / "metrics")
    if len(registry.definitions) != 20:
        raise ValueError("Q-C5-002 的实验范围是 20 份指标定义，请核对语料")
    docs = {}
    edges = []
    direct = []
    versions = {}
    inputs_digest = hashlib.sha256()
    for key in sorted(registry.definitions):
        metric = registry.resolve(key)
        if isinstance(metric, Refusal):
            raise ValueError(metric.detail)
        # 目前公式只能引用报表字段。日后若支持依赖其他指标，不能继续只查直接引用。
        inputs = set(field_refs(parse_formula(metric.formula)))
        if not inputs <= metric.source_field_ids or inputs & registry.definitions.keys():
            raise ValueError(f"{key} 不再满足仅有原始字段依赖的前提")
        versions[key] = metric.version
        inputs_digest.update(hashlib.sha256(metric.path.read_bytes()).digest())
        docs[key] = "\n".join([key, metric.display_name, *(b.name for b in metric.standard_basis)])
        edges.extend((b.name, key) for b in metric.standard_basis)
        if any(b.name == POLICY for b in metric.standard_basis):
            direct.append((POLICY, key))

    def summarize(texts: list[str]) -> list[PathTuple]:
        return sorted((POLICY, t.splitlines()[0]) for t in texts if POLICY in t.splitlines()[2:])

    return {
        "definitions": len(docs),
        "versions": versions,
        "definitions_sha256": inputs_digest.hexdigest(),
        "walk": paths(POLICY, edges),
        "direct_scan": direct,
        "vector": _retrieval(question + POLICY, docs, summarize),
    }


def run() -> dict:
    suite = EVAL_ROOT / "frozen-01"
    ok, problems = verify_freeze(suite)
    if not ok:
        raise ValueError("；".join(problems))

    def question(number: int) -> str:
        case = suite / "cases" / f"Q-C5-{number:03}.yaml"
        return yaml.safe_load(case.read_text(encoding="utf-8"))["question"]

    first = question(1)
    report = {
        "freeze_sha256": hashlib.sha256((suite / "SHA256SUMS").read_bytes()).hexdigest(),
        "source": "frozen-01/Q-C5-001、002，含合成对照与本仓 metrics 定义",
        "literal": _cycles(first),
        "reversed_last_trade": _cycles(first.replace("C 又采购自本公司", "C 又销售给本公司")),
        "named_policy": _policy(question(2)),
    }
    raw = json.dumps(report, sort_keys=True, ensure_ascii=False).encode()
    report["execution_hash"] = hashlib.sha256(raw).hexdigest()
    return report


if __name__ == "__main__":
    print(json.dumps(run(), indent=2, ensure_ascii=False))
