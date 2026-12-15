from dataclasses import replace

from knowledge.standards import load_articles, lookup


def test_check_original_rejects_heading_drift_and_cross_article_hits():
    from eval.citations import located

    article = lookup(load_articles(), 28, 6)
    original = f"<title>{article.title}</title><p><span>第六条</span>&nbsp;{article.text}</p><p>第七条其他</p>"
    assert located(article, original)
    assert not located(replace(article, text=article.text[:6]), original)
    assert not located(article, original.replace("第六条", "第五条"))
    assert not located(article, original.replace("第 28 号", "第 1 号"))
    assert not located(article, original.replace("会计政策", "会计方法"))
    assert not located(article, original.replace("第七条", "第六条"))


def test_audit_uses_twenty_distinct_articles_even_on_failure():
    from eval.citations import audit

    misses = audit({14: "", 28: ""})
    assert len(misses) == 20
    assert len({(r["standard"], r["number"]) for r in misses}) == 20
    assert not any(r["located"] for r in misses)
    assert misses == audit({14: "", 28: ""})
