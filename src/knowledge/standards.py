"""从财政部规范性文件的正文快照还原可核对的条文。"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

_ROOT = Path(__file__).parent / "sources"
_MOF = "https://kjs.mof.gov.cn/zt/kjzzss/kuaijizhunzeshishi/"


@dataclass(frozen=True)
class Document:
    standard: int
    title: str
    year: str
    url: str
    path: Path
    count: int
    sha256: str


CATALOG = {
    14: Document(
        14, "企业会计准则第 14 号——收入", "2017",
        _MOF + "201709/t20170907_2694006.htm", _ROOT / "cas14.txt", 45,
        "f537a784a9f65dfa6a25cf1ecb10cff22d154fcb56573434aefed0c0905a91ea",
    ),
    28: Document(
        28, "企业会计准则第 28 号——会计政策、会计估计变更和差错更正", "2006",
        _MOF + "200806/t20080618_46220.htm", _ROOT / "cas28.txt", 18,
        "c3eb13f428da6cb40cceded1cde5f7468b7705bf6eab83faf2e9d90d599a40bc",
    ),
}


@dataclass(frozen=True)
class Article:
    standard: int
    number: int
    title: str
    year: str
    url: str
    locator: str
    text: str
    source_sha256: str
    issuer: str = "中华人民共和国财政部"


def parse_articles(doc: Document) -> tuple[Article, ...]:
    raw = doc.path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != doc.sha256:
        raise ValueError(f"{doc.title} 正文哈希不符")
    # 仅在段首分条，条内的“按照第×条”保留在原段。
    body = re.sub(r"^第[一二三四五六七八九十]+章.*\n", "", raw.decode(), flags=re.M)
    parts = re.split(r"^(第[一二三四五六七八九十]+条)", body, flags=re.M)
    if parts[0] or len(parts) != 2 * doc.count + 1:
        raise ValueError(f"{doc.title} 条文数量或起点不符")
    articles = []
    digits = "零一二三四五六七八九"
    for n, (locator, text) in enumerate(zip(parts[1::2], parts[2::2]), 1):
        tens, unit = divmod(n, 10)
        numeral = (digits[tens] if tens > 1 else "") + ("十" if tens else "")
        numeral += digits[unit] if unit else ""
        if locator != f"第{numeral}条" or not text.strip():
            raise ValueError(f"{doc.title} 第 {n} 条缺失或乱序")
        articles.append(Article(doc.standard, n, doc.title, doc.year, doc.url,
                                locator, text.strip(), doc.sha256))
    return tuple(articles)


def load_articles() -> tuple[Article, ...]:
    return tuple(article for doc in CATALOG.values() for article in parse_articles(doc))


def lookup(articles, standard: int, number: int) -> Article:
    for article in articles:
        if (article.standard, article.number) == (standard, number):
            return article
    raise LookupError(f"未收录第 {standard} 号准则第 {number} 条")


def search(articles, phrase: str, standard: int | None = None) -> list[Article]:
    """按原文字面查找，避免把仅有几个相似字的条文当作依据。"""
    phrase = "".join(phrase.split())
    return [a for a in articles if (standard is None or a.standard == standard)
            and phrase and phrase in "".join(a.text.split())]
