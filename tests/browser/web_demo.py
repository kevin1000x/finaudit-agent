"""本机页面回归。独立测试环境需安装 Playwright、Chromium 和项目依赖。

运行 python tests/browser/web_demo.py。可用 CHROMIUM 指向本机浏览器，
用 FINAUDIT_SCREENSHOTS 指定截图目录。测试强制关闭外部模型。
"""

import os
from pathlib import Path
import secrets
import subprocess
import sys
from urllib.parse import urlencode

from playwright.sync_api import sync_playwright


ROOT = Path(__file__).resolve().parents[2]


def capture(page, name):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    out = os.environ.get("FINAUDIT_SCREENSHOTS")
    if out:
        Path(out).mkdir(exist_ok=True, parents=True)
        page.screenshot(path=Path(out) / f"{name}.png")


def check(browser, url, key):
    context = browser.new_context(viewport={"width": 1360, "height": 880})
    context.grant_permissions(["clipboard-read", "clipboard-write"], origin=url)
    page = context.new_page()
    errors, posts = [], []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.on("request", lambda req: posts.append(req.url) if req.method == "POST" else None)
    page.goto(url)
    page.fill("#key", "wrong")
    page.get_by_text("读取覆盖范围").click()
    page.wait_for_selector("#status.error")
    assert page.locator("#query").is_hidden()
    page.fill("#key", key)
    page.get_by_text("读取覆盖范围").click()
    page.wait_for_selector("#query")
    assert page.locator("#real").inner_text().count("年") >= 2
    capture(page, "desk")
    page.click("#help")
    assert page.locator("#guide").is_visible()
    page.keyboard.press("Escape")
    assert page.locator("#guide").is_hidden()
    assert page.locator("#multiple").is_visible()
    page.click("#multiple")
    assert not posts
    page.click("#submit")
    page.wait_for_selector("#result")
    assert page.locator("#claims button").count() == 5
    assert "待核声明" in page.inner_text("#result-title")
    original = page.locator("#page").text_content()
    assert "不一致" in original
    capture(page, "result")

    page.click('[data-filter="INCONSISTENT"]')
    assert page.locator("#claims button").count() == 1
    assert "流动比率" in page.locator("#evidence").text_content()
    assert "4.623" in page.locator("#reason").inner_text()
    page.click('[data-filter="NOT_CHECKABLE"]')
    assert "盈利能力" in page.locator("#detail").inner_text()
    assert page.locator("#evidence").is_hidden()
    page.click('[data-filter="ALL"]')
    page.locator("#claims button").first.press("Enter")
    assert "年报第 63 页" in page.locator("#evidence").text_content()
    assert "91.955%" in page.inner_text("#reason") and "91.965%" in page.inner_text("#reason")
    page.click("#copy")
    page.wait_for_function("async () => (await navigator.clipboard.readText()) === document.querySelector('#page').textContent")
    page.click("#share")
    link = page.input_value("#url")
    assert key not in link and "#text=" in link
    page.goto(link)
    page.wait_for_selector("#result", state="hidden")
    assert len(posts) == 1
    page.click("#submit")
    page.wait_for_selector("#result")
    assert page.locator("#page").text_content() == original

    page.set_viewport_size({"width": 360, "height": 800})
    page.locator("#result").evaluate("el => el.scrollIntoView()")
    capture(page, "phone-results")
    page.locator("#claims button").nth(1).click()
    capture(page, "phone-evidence")
    page.click("#clear")
    assert not page.input_value("#text") and page.locator("#result").is_hidden()
    page.evaluate("window.scrollTo(0, 0)")
    capture(page, "phone")
    long_text = "年" * 3000
    page.fill("#text", long_text)
    assert page.input_value("#text") == long_text
    assert page.locator("#submit").is_disabled()
    page.fill("#text", "贵州茅台 2023 年毛利率是多少？")
    page.press("#text", "Control+Enter")
    page.wait_for_selector("#page")
    assert "0.919649" in page.inner_text("#page") and page.locator("#claims").is_hidden()
    arg = "<img src=x onerror=alert(1)>"
    page.goto(url + "#" + urlencode({"text": arg}))
    page.wait_for_selector("#result", state="hidden")
    assert page.input_value("#text") == arg and len(posts) == 3
    page.click("#submit")
    page.wait_for_selector("#result")
    assert not page.locator("img").count() and not errors
    sample = "900001 2023 年毛利率 50.6%。"
    page.fill("#text", sample)
    page.click("#submit")
    page.wait_for_selector("#result")
    assert "合成" in page.inner_text("#verdict")
    assert "合成" in page.inner_text("#claims")
    # 剪贴板权限对话框可能晚于下一次核查结束。
    for method in ("resolve", "reject"):
        page.evaluate("""() => {
          navigator.clipboard.writeText = () => new Promise((resolve, reject) => {
            window.finishCopy = {resolve, reject};
          });
        }""")
        page.click("#copy")
        page.fill("#text", "贵州茅台 2023 年毛利率 91.96%")
        page.click("#submit")
        page.wait_for_selector("#result")
        page.evaluate("method => window.finishCopy[method]()", method)
        assert not page.inner_text("#action")
        assert not page.locator("#full").evaluate("el => el.open")
    page.evaluate("delete navigator.clipboard.writeText")
    assert page.locator("#example").is_visible()
    page.click("#example")
    assert page.locator("#result").is_hidden()
    assert "净利率" in page.input_value("#text")
    assert page.locator("#picker").is_hidden()
    before = len(posts)
    page.click("#catalog")
    page.wait_for_selector("#metrics button")
    assert page.locator("#metrics button").count() == 20
    page.fill("#find", "roo-not-found")
    assert page.locator("#metrics button").count() == 0
    assert "没有" in page.inner_text("#metrics")
    page.fill("#find", "roe")
    assert "加权平均净资产收益率" in page.inner_text("#metrics")
    page.keyboard.press("Escape")
    assert "净利率" in page.input_value("#text")
    assert page.locator("#picker").is_hidden()
    page.click("#catalog")
    page.select_option("#company", label="贵州茅台 · 600519 · 2023 年")
    page.fill("#find", "毛利率")
    capture(page, "catalog-phone")
    page.locator("#metrics button").first.click()
    assert "贵州茅台 2023 年毛利率是多少" in page.input_value("#text")
    assert len(posts) == before and page.locator("#result").is_hidden()
    page.click("#submit")
    page.wait_for_selector("#result")
    assert "0.919649" in page.inner_text("#page")
    page.fill("#text", sample)
    page.route("**/verify/stream", lambda route: route.fulfill(
        content_type="application/x-ndjson", body='{"progress":"checking"}\n'
    ))
    page.click("#submit")
    page.wait_for_selector("#status.error")
    assert page.locator("#result").is_hidden()
    assert page.input_value("#text") == sample
    assert not errors
    context.close()


if __name__ == "__main__":
    key = secrets.token_urlsafe(24)
    server = subprocess.Popen(
        [sys.executable, "-B", "-c",
         "import runpy, service.api; service.api._provider = lambda: None; "
         "runpy.run_module('service', run_name='__main__')"],
        cwd=ROOT, stdout=subprocess.PIPE, text=True,
        env=dict(os.environ, PORT="0", FINAUDIT_API_TOKEN=key, PYTHONPATH="src", PYTHONUTF8="1"),
    )
    try:
        url = server.stdout.readline().strip()
        assert url.startswith("http://127.0.0.1:")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=os.environ.get("CHROMIUM"))
            check(browser, url, key)
            browser.close()
        print("本机核查页回归通过")
    finally:
        server.terminate()
        server.wait(timeout=10)
