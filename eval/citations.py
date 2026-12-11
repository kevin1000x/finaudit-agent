"""AC-07 用独立下载的财政部 HTML 核对原文。无网络隐式访问。"""

import argparse
import hashlib
import json
import random
import re
from html.parser import HTMLParser
from pathlib import Path

from knowledge.standards import Article, load_articles, lookup

SEED = 20261211


class Paragraphs(HTMLParser):
    """保留网页标题与各段文字，忽略 span 等排版标签。"""

    def __init__(self):
        super().__init__()
        self.tag = ""
        self.title = ""
        self.rows = []

    def handle_starttag(self, tag, attrs):
        if tag in ("title", "p"):
            self.tag = tag
            self.fragments = []

    def handle_data(self, data):
        if self.tag:
            self.fragments.append(data)

    def handle_endtag(self, tag):
        if tag != self.tag:
            return
        text = "".join("".join(self.fragments).split())
        if tag == "title":
            self.title = text
        elif text:
            self.rows.append(text)
        self.tag = ""


def located(article: Article, html: str) -> bool:
    """条号必须在原文唯一定位，正文逐字核到下一条、章或文末。"""
    page = Paragraphs()
    page.feed(html)
    page.close()
    if page.title != "".join(article.title.split()):
        return False
    indices = [i for i, row in enumerate(page.rows) if row.startswith(article.locator)]
    if len(indices) != 1:
        return False
    start = indices[0]
    body = [page.rows[start][len(article.locator):]]
    for row in page.rows[start + 1:]:
        if re.match(r"第[一二三四五六七八九十]+[条章]|附件下载", row):
            break
        body.append(row)
    return "".join(body) == "".join(article.text.split())


def audit(originals: dict[int, str]) -> list[dict]:
    articles = load_articles()
    sample = random.Random(SEED).sample(articles, 20)
    result = []
    for item in sample:
        hit = lookup(articles, item.standard, item.number)
        result.append(dict(standard=hit.standard, number=hit.number, locator=hit.locator,
                           located=located(hit, originals[item.standard])))
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cas14", type=Path)
    parser.add_argument("cas28", type=Path)
    args = parser.parse_args()
    raw = {14: args.cas14.read_bytes(), 28: args.cas28.read_bytes()}
    checks = audit({key: value.decode() for key, value in raw.items()})
    count = sum(row["located"] for row in checks)
    digests = {key: hashlib.sha256(value).hexdigest() for key, value in raw.items()}
    print(json.dumps(dict(seed=SEED, html_sha256=digests, checks=checks,
                          located=count, total=len(checks)), ensure_ascii=False, indent=2))
    return 0 if count >= 18 else 1


if __name__ == "__main__":
    raise SystemExit(main())
