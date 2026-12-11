"""从项目根目录执行 python -m knowledge --help。"""

import argparse
import json
import sys
from dataclasses import asdict

from .basis import explain
from .standards import load_articles, lookup, search


def main() -> int:
    parser = argparse.ArgumentParser(description="离线核对准则原文和出处")
    sub = parser.add_subparsers(required=True, dest="command")
    exact = sub.add_parser("article", help="查准则号和条号，例如 article 14 43")
    exact.add_argument("standard", type=int)
    exact.add_argument("number", type=int)
    find = sub.add_parser("search", help="按原文短语检索")
    find.add_argument("phrase")
    find.add_argument("--standard", type=int)
    basis = sub.add_parser("basis", help="查跨期说明：非经常性损益、研发费用、收入准则")
    basis.add_argument("topic")
    args = parser.parse_args()
    try:
        if args.command == "basis":
            print(json.dumps(explain(args.topic), ensure_ascii=False, indent=2))
            return 0
        articles = load_articles()
        if args.command == "article":
            matches = [lookup(articles, args.standard, args.number)]
        else:
            matches = search(articles, args.phrase, args.standard)
        if not matches:
            raise LookupError("已收录的准则中未找到该短语")
        print(json.dumps([asdict(m) for m in matches], ensure_ascii=False, indent=2))
        return 0
    except (LookupError, ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
