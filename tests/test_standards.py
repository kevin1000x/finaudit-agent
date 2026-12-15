"""离线引文可定位性的正反对照。"""

import dataclasses
import os
import subprocess
import sys

import pytest


def test_article_set_and_exact_lookup():
    from knowledge.standards import load_articles, lookup

    articles = load_articles()
    assert len(articles) == 45 + 18
    hit = lookup(articles, 14, 43)
    assert hit.year == "2017"
    assert hit.locator == "第四十三条"
    assert "对可比期间信息不予调整" in hit.text
    assert "已完成的合同，是指" in hit.text
    assert "第四十四条" not in hit.text
    assert hit.url.startswith("https://kjs.mof.gov.cn/")
    assert "按照国家相关会计规定执行" in lookup(articles, 28, 6).text
    with pytest.raises(LookupError):
        lookup(articles, 28, 43)


def test_search_filters_and_no_match():
    from knowledge.standards import load_articles, search

    articles = load_articles()
    assert search(articles, "可变对价的最佳估计数")[0].number == 16
    assert not search(articles, "可变对价", standard=28)
    assert not search(articles, "  ")
    assert not search(articles, "应交增值税")
    assert all(a.standard == 28 for a in search(articles, "追溯", standard=28))


def test_missing_or_changed_article_cannot_pass(tmp_path):
    from knowledge.standards import CATALOG, parse_articles

    doc = CATALOG[14]
    text = doc.path.read_text(encoding="utf-8")
    for bad in (text.replace("第四十三条", "第四十四条"), text.replace("不予调整", "予以调整")):
        path = tmp_path / "copy.txt"
        path.write_text(bad, encoding="utf-8")
        with pytest.raises(ValueError):
            parse_articles(dataclasses.replace(doc, path=path))


def test_cli_no_guess():
    cmd = [sys.executable, "-B", "-m", "knowledge", "article", "28", "43"]
    # 两端都钉成 UTF-8：只写 text=True 时父进程按区域编码解码（中文 Windows 是 GBK），
    # 而子进程的编码随继承来的 PYTHONIOENCODING 变，两边一错开 stderr 就读成 None。
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    run = subprocess.run(cmd, capture_output=True, encoding="utf-8", env=env)
    assert run.returncode == 1
    assert "未收录" in run.stderr


def test_phrase_across_paragraphs_returns_original_text():
    from knowledge.standards import load_articles, lookup, search

    articles = load_articles()
    article = lookup(articles, 28, 6)
    assert "\n" in article.text[:80]
    assert search(articles, article.text[:80]) == [article]
