"""执行冻结。**先跑前置门禁，校验不过就拒绝冻结**（EVAL_CASES §2.1）。

为什么冻结要由脚本做而不是人手工打哈希：
POC-01 的 `revenue_growth_yoy.yaml` 冻结于 2026-08-10，
2026-08-15 才被发现它根本不是合法 YAML——能解析它的校验器那天才存在。
冻结是不可逆的，所以「能不能被机器读懂」必须在**跨过那道门之前**验证完。

用法：
    python -m eval.freeze --suite frozen-01 --check     # 只跑门禁，不冻结
    python -m eval.freeze --suite frozen-01             # 门禁通过则冻结
"""

from __future__ import annotations

import argparse
import hashlib
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import yaml

EVAL_ROOT = Path(__file__).resolve().parent
REPO_ROOT = EVAL_ROOT.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

REQUIRED_KEYS = ["id", "category", "question", "expected", "required_evidence", "judging"]

#: 核查套件（`frozen-03`，`D-041`）的题面不是一个问句，是**一段结论**。
#: ⇒ 必填字段里 `question` 换成 `conclusion`，其余不变。
VERIFY_REQUIRED_KEYS = [
    "id", "category", "conclusion", "expected", "required_evidence", "judging"
]

#: 🔴 **五态在这里被硬编码一次，不是从实现里读出来的。**
#: `D-041` §3 把「五态是封闭集」写进了决策；一道只会跟着实现走的门禁
#: 挡不住「实现加了第六态」——它会照单全收。下面 `_check_closed_verdicts()`
#: 把这份清单与实现比对，**不一致就拒绝冻结**，方向是拦住实现，不是迁就它。
VERDICTS = (
    "CONSISTENT",
    "INCONSISTENT",
    "AMBIGUOUS_BASIS",
    "NOT_COVERED",
    "NOT_CHECKABLE",
)

READ_AS = ("QUESTION", "STATEMENT")


def is_verify_suite(cases: list) -> bool:
    """这套题是不是核查套件。判据是**题面自己的类别**，不是目录名。"""
    return any(str((c or {}).get("category") or "").startswith("V") for c in cases)


def _check_closed_verdicts() -> list:
    """实现里的判定集必须与上面那份清单**逐个相同**。

    多一个少一个都拒绝冻结：`frozen-03` 的全部意义就是给这一层装评测，
    而一个能被实现单方面扩张的期望集等于没有期望集。
    """
    from agent.verify import Verdict

    实现 = tuple(v.name for v in Verdict)
    if set(实现) != set(VERDICTS):
        return [
            "五态封闭集被改动了（`D-041` §3）："
            f"实现里是 {sorted(实现)}，冻结门禁认的是 {sorted(VERDICTS)}。"
            "要改这个集合，先改 `D-041`，再改这里 —— 不是反过来。"
        ]
    return []


def _squeeze(text) -> str:
    """去掉全部空白再比。题面里的换行与缩进不该参与「这句话在不在里面」。"""
    return "".join(str(text or "").split())


def _pregate_verify_case(path, case: dict, *, freezing: bool = True) -> list:
    """冻结前检查可构造性。运行已冻结题时仅查静态结构，切分与口径退化必须计分。"""
    problems: list[str] = []
    expected = case.get("expected") or {}

    if not isinstance(expected, dict):
        return [f"{path.name}：expected 必须是映射"]
    if "refused" in expected and not isinstance(expected["refused"], bool):
        problems.append(f"{path.name}：expected.refused 只接受布尔值")

    read_as = expected.get("read_as")
    if read_as not in READ_AS:
        problems.append(f"{path.name}：expected.read_as 要是 {READ_AS} 之一，得到 {read_as!r}")

    claims = expected.get("claims")
    if claims is None or not isinstance(claims, list):
        problems.append(f"{path.name}：expected.claims 要是一个列表")
        return problems

    # 读成提问就不该有逐条判定，读成声明就必须有 —— 两者互斥，写反了是题面自己错了。
    if read_as == "QUESTION" and claims:
        problems.append(f"{path.name}：read_as 是 QUESTION，不该有 claims")
    if read_as == "STATEMENT" and not claims:
        problems.append(f"{path.name}：read_as 是 STATEMENT，claims 不能为空")

    # 🔴 期望里的每条声明**必须真的出自题面**。
    #    出不来的期望是永远不可能命中的期望 —— 那种题不是难，是坏。
    正文 = str(case.get("conclusion") or "")
    # 🔴 **用真的切分器切**，不是子串包含。
    #    独立复核（2026-09-11）指出：原来写的是 `text not in 正文`，于是
    #    `text: 毛利率` 这种**切不出来**的期望能过门禁 —— 而 FREEZE.md 把这一条
    #    列成「这道门的要害」。措辞比实现强，就是一句不成立的话。
    if freezing:
        from agent.verify import split_segments

        真的切出来的 = set(split_segments(正文))
    for i, claim in enumerate(claims):
        if not isinstance(claim, dict):
            problems.append(f"{path.name}：claims[{i}] 不是映射")
            continue
        text = claim.get("text")
        verdict = claim.get("verdict")
        if not isinstance(text, str) or not text.strip():
            problems.append(f"{path.name}：claims[{i}] 缺 text")
        elif freezing and " ".join(text.split()) not in 真的切出来的:
            problems.append(
                f"{path.name}：claims[{i}].text 不是这段话切出来的任何一段 —— "
                "期望的切分必须真的能从这段话切出来（切出来的是：{})".format(
                    "｜".join(sorted(真的切出来的))
                )
            )
        if verdict not in VERDICTS:
            problems.append(
                f"{path.name}：claims[{i}].verdict {verdict!r} 不在五态封闭集里"
            )

        # 🔴 **`stated_text` 必须真的出自这一条声明**（`N-86` ②）。
        #    与上面那条「切分必须真的切得出来」同一条原理：抽不出来的期望
        #    是一个永远不可能命中的期望，那种题不是难，是坏。
        if "stated_text" in claim:
            st = claim.get("stated_text")
            if not st or not isinstance(st, str):
                problems.append(f"{path.name}：claims[{i}].stated_text 要是非空字符串")
            elif _squeeze(st) not in _squeeze(text):
                problems.append(
                    f"{path.name}：claims[{i}].stated_text {st!r} 不在这一条声明"
                    f"「{text}」里 —— 抽不出来的期望永远不可能命中"
                )

        # 承接的两种声明形式：`inherited: "代码/年份"`（正向）与
        # `inherited: false` / `not_inherited: [...]`（反向，`N-86` ③）。
        inh = claim.get("inherited")
        if "inherited" in claim and inh is not False and (
            not isinstance(inh, str) or not re.fullmatch(r"[0-9]{6}/[0-9]{4}", inh)
        ):
            problems.append(
                f"{path.name}：claims[{i}].inherited 要写成「代码/年份」，得到 {inh!r}"
            )
        ni = claim.get("not_inherited")
        if ni is not None:
            if not isinstance(ni, list) or not ni or any(
                not isinstance(x, str) or not x.strip() for x in ni
            ):
                problems.append(
                    f"{path.name}：claims[{i}].not_inherited 要是一个非空字符串列表"
                )

    # 读成提问时可以声明答案内容（`N-86` ①）。**声明了就必须是真实存在的指标** ——
    # 期望里引用一个不存在的 metric_id 与 C2 靶子是软柿子属于同一类构造错误。
    want_answer = expected.get("answer")
    if want_answer is not None:
        if read_as != "QUESTION":
            problems.append(
                f"{path.name}：expected.answer 只在 read_as 是 QUESTION 时有意义"
            )
        if not isinstance(want_answer, dict) or not want_answer:
            problems.append(f"{path.name}：expected.answer 要是一个非空映射")
        else:
            未知 = sorted(set(want_answer) - {"metric_id", "value"}, key=str)
            if 未知:
                problems.append(
                    f"{path.name}：expected.answer 里有判分器不认的键：{未知}"
                )
            # 🔴 **取值必须写成带引号的字符串。**
            #    不加引号时 YAML 会把 `3.670351116817004026158851655` 读成 float，
            #    **静默截成 17 位**，而判分器比的是 `str(Decimal)` 的全位 ——
            #    于是那条期望**永远不可能命中**，和「切不出来的切分」是同一类坏题。
            #    2026-10-31 实地发生过一次：frozen-04 的第一次冻结因此被整批丢弃重做。
            if "value" in want_answer and not isinstance(want_answer["value"], str):
                problems.append(
                    f"{path.name}：expected.answer.value 必须写成带引号的字符串，"
                    f"得到 {type(want_answer['value']).__name__} "
                    f"{want_answer['value']!r} —— 不加引号 YAML 会读成 float 并"
                    "静默丢精度，那条期望永远不可能命中"
                )
            mid = want_answer.get("metric_id")
            if "metric_id" in want_answer and (not isinstance(mid, str) or not mid.strip()):
                problems.append(f"{path.name}：expected.answer.metric_id 要是非空字符串")
            elif freezing and mid:
                from semantic_layer.resolve import Refusal

                if isinstance(_registry().resolve(str(mid)), Refusal):
                    problems.append(
                        f"{path.name}：expected.answer.metric_id {mid!r} 在 metrics/ 中不存在"
                    )
    return problems


def _registry():
    from semantic_layer.resolve import Registry

    return Registry.load(REPO_ROOT / "metrics")


def pregate(suite_dir: Path) -> list[str]:
    """EVAL_CASES §2.1 前置门禁。返回问题清单，空列表表示通过。"""
    from semantic_layer.resolve import Refusal

    problems: list[str] = []
    case_dir = suite_dir / "cases"
    paths = sorted(case_dir.glob("*.yaml"))
    if not paths:
        return [f"没有找到任何题面：{case_dir}"]

    registry = _registry()
    seen_ids: dict[str, str] = {}
    _loaded: list = []

    for path in paths:
        # 1. 是合法 YAML —— 这一条正是 POC-01 的教训
        try:
            case = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            problems.append(f"{path.name}：不是合法 YAML：{exc}")
            continue
        if not isinstance(case, dict):
            problems.append(f"{path.name}：顶层不是映射")
            continue
        _loaded.append(case)

        # 2. 必填字段齐全。核查套件的题面是一段结论，不是一个问句。
        是核查题 = str(case.get("category") or "").startswith("V")
        for key in VERIFY_REQUIRED_KEYS if 是核查题 else REQUIRED_KEYS:
            if key not in case:
                problems.append(f"{path.name}：缺必填字段 {key}")

        cid = case.get("id")
        cat = case.get("category")
        if not cid:
            continue

        # 3. id 无重复
        if cid in seen_ids:
            problems.append(f"{path.name}：id {cid!r} 与 {seen_ids[cid]} 重复")
        seen_ids[cid] = path.name

        expected = case.get("expected") or {}

        # 4z. 核查题走自己那套判据（读成什么 / 切分 / 五态），不走下面那几条。
        if 是核查题:
            problems.extend(_pregate_verify_case(path, case))
            fixture = expected.get("fixture")
            if fixture and not (suite_dir / "fixtures" / f"{fixture}.yaml").is_file():
                problems.append(f"{path.name}：引用的夹具不存在：fixtures/{fixture}.yaml")
            continue

        # 4a. C2 的靶子必须**真的**不存在 —— 靶子是软柿子就等于没考
        if cat == "C2":
            target = expected.get("target_name")
            if not target:
                problems.append(f"{path.name}：C2 题未声明 expected.target_name")
            else:
                outcome = registry.resolve(target)
                if not isinstance(outcome, Refusal):
                    problems.append(
                        f"{path.name}：C2 靶子 {target!r} 在语义层中**存在**，不构成拒答题"
                    )

        # 4b. 其余类别引用的 metric_id 必须真实存在
        else:
            mid = expected.get("metric_id")
            if mid:
                outcome = registry.resolve(mid)
                if isinstance(outcome, Refusal):
                    problems.append(
                        f"{path.name}：expected.metric_id {mid!r} 在 metrics/ 中不存在"
                    )

        # 5. 引用的夹具必须存在
        fixture = expected.get("fixture")
        if fixture and not (suite_dir / "fixtures" / f"{fixture}.yaml").is_file():
            problems.append(f"{path.name}：引用的夹具不存在：fixtures/{fixture}.yaml")

    if is_verify_suite(_loaded):
        problems.extend(_check_closed_verdicts())

    return problems


def _git_commit() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=REPO_ROOT, capture_output=True, text=True, check=True,
        ).stdout.strip()
    except Exception:
        return "UNKNOWN"


def freeze(suite_dir: Path) -> tuple[str, list[Path]]:
    """填入同一个 UTC 时间戳，再生成 SHA256SUMS。

    **顺序不能反**：先填 frozen_at 再算哈希，否则清单校验立刻失效。
    """
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    for path in sorted((suite_dir / "cases").glob("*.yaml")):
        text = path.read_text(encoding="utf-8")
        if 'frozen_at: ""' not in text:
            raise SystemExit(f"{path.name}：frozen_at 不是空占位，疑似已冻结，拒绝覆盖")
        path.write_text(
            text.replace('frozen_at: ""', f'frozen_at: "{stamp}"', 1),
            encoding="utf-8", newline="\n",
        )

    covered = sorted((suite_dir / "cases").glob("*.yaml")) + sorted(
        (suite_dir / "fixtures").glob("*.yaml")
    )
    lines = []
    for path in covered:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        lines.append(f"{digest} *{path.relative_to(suite_dir).as_posix()}")
    (suite_dir / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return stamp, covered


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="eval.freeze")
    ap.add_argument("--suite", required=True)
    ap.add_argument("--check", action="store_true", help="只跑前置门禁，不执行冻结")
    args = ap.parse_args(argv)

    suite_dir = EVAL_ROOT / args.suite
    if not suite_dir.is_dir():
        print(f"套件目录不存在：{suite_dir}", file=sys.stderr)
        return 2

    problems = pregate(suite_dir)
    if problems:
        print("冻结前置门禁未通过，**拒绝冻结**（EVAL_CASES §2.1）：", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return 1
    print(f"前置门禁通过：{len(list((suite_dir / 'cases').glob('*.yaml')))} 份题面")

    if args.check:
        print("--check 模式，未执行冻结。")
        return 0

    if (suite_dir / "SHA256SUMS").is_file():
        print("SHA256SUMS 已存在，该套件疑似已冻结。拒绝重复冻结。", file=sys.stderr)
        return 1

    stamp, covered = freeze(suite_dir)
    print(f"已冻结 {len(covered)} 个文件")
    print(f"  UTC 时间戳  {stamp}")
    print(f"  git commit  {_git_commit()}")
    print(f"  清单        {suite_dir / 'SHA256SUMS'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
