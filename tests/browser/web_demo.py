"""本机页面回归。独立测试环境需安装 Playwright、Chromium 和项目依赖。

运行 python tests/browser/web_demo.py。可用 CHROMIUM 指向本机浏览器，
用 FINAUDIT_SCREENSHOTS 指定截图目录。测试强制关闭外部模型。
"""

from copy import deepcopy
from functools import partial
from hashlib import sha256
import json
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


def download_report(page, expected):
    """点击一次只触发本地文件。保留服务原文，包括缩进、行末和每条证据。"""
    target = page.get_by_role("button", name="下载完整报告", exact=True)
    assert target.is_visible() and target.is_enabled()
    requests = []

    def record(req):
        if req.url.startswith(("http:", "https:")):
            requests.append(req.url)

    page.on("request", record)
    with page.expect_download(timeout=4000) as received:
        target.press("Enter")
    download = received.value
    assert download.url.startswith("blob:") and download.suggested_filename == "finaudit-report.txt"
    assert download.path().read_bytes() == expected.encode("utf-8")
    page.remove_listener("request", record)
    assert not requests
    assert not page.locator("a[download]").count()
    assert "无法启动下载" not in page.inner_text("#action")
    return download.url


def check_download_fallback(page, expected):
    """下载不可用时保留完整复制及原文，恢复后正常释放临时 URL。"""
    page.evaluate("""() => {
      window.savedCreateURL = URL.createObjectURL;
      URL.createObjectURL = undefined;
      window.savedRevokeURL = URL.revokeObjectURL;
      URL.revokeObjectURL = url => { window.releasedURL = url; window.savedRevokeURL(url); };
    }""")
    assert page.get_by_role("button", name="下载完整报告", exact=True).is_visible()
    page.click("#download")
    assert "复制完整报告" in page.inner_text("#action")
    assert page.locator("#page").text_content() == expected
    page.click("#copy")
    page.wait_for_function("async text => (await navigator.clipboard.readText()) === text", arg=expected)
    # 链接加入文档后浏览器拒绝点击也必须释放 URL。
    page.evaluate("""() => {
      URL.createObjectURL = window.savedCreateURL;
      delete window.savedCreateURL;
      HTMLAnchorElement.prototype.click = function() {
        window.failedURL = this.href;
        throw new Error("blocked");
      };
    }""")
    page.click("#download")
    assert "复制完整报告" in page.inner_text("#action")
    assert not page.locator("a[download]").count()
    page.wait_for_function("() => !!window.failedURL && window.failedURL === window.releasedURL", timeout=4000)
    page.evaluate("delete HTMLAnchorElement.prototype.click")
    url = download_report(page, expected)
    page.wait_for_function("url => window.releasedURL === url", arg=url, timeout=4000)
    page.evaluate("URL.revokeObjectURL = window.savedRevokeURL; delete window.savedRevokeURL")


def submit_report(page, text, payload=None, *, wait=True):
    """捕获真响应后再交给浏览器，避免 Chromium 在下载后丢弃流式响应体。"""
    recorded = []

    def respond(route):
        if payload is None:
            response = route.fetch()
            recorded.append(json.loads(response.body().splitlines()[-1]))
            route.fulfill(response=response)
        else:
            route.fulfill(content_type="application/x-ndjson", body=json.dumps(payload) + "\n")

    page.route("**/verify/stream", respond, times=1)
    page.fill("#text", text)
    page.press("#text", "Control+Enter")
    if wait:
        page.wait_for_selector("#result:visible, #status.error")
        if payload is None:
            return recorded[0]


def check_question_digests(page, submit):
    """同时替换结构化指纹、单条证据和整份报告中的同一摘要。"""
    def altered(original, claim=None):
        result = deepcopy(original)
        target = result["report"] if claim is None else result["report"]["claims"][claim]
        old = target["answer"]["question_sha256"]
        new = target["answer"]["question_sha256"] = "0" * 64
        result["page"] = result["page"].replace(old, new)
        if claim is not None:
            result["evidence"][claim] = result["evidence"][claim].replace(old, new)
        return result

    question = "\ufeff600519\t2023 年\u0085毛利率是多少？"
    statement = "600519 2023年毛利率91.96%，归母净利率50.6%，宁德时代毛利率22.9%"
    refused = submit("不存在\u001f的公司\u001c2023 年\n毛利率是多少？")
    assert refused["report"]["answer"]["refused"] and page.locator("#page").is_visible()
    response = submit(question)
    assert page.locator("#page").is_visible()
    statements = submit(statement)
    assert page.locator("#review").is_visible()
    assert statements["report"]["claims"][1]["inherited"]
    assert statements["report"]["claims"][2]["answer"]["refused"]

    for width, height in [(1360, 880), (360, 800)]:
        page.set_viewport_size({"width": width, "height": height})
        submit(question, altered(response))
        assert page.locator("#result").is_hidden(), "错误的提问指纹在两处同时出现"
        assert "提问指纹与题面不符" in page.inner_text("#status.error") and "Web Crypto" not in page.inner_text("#status.error")
        for i in [1, 2]:
            wrong = altered(statements, i)
            submit(statement, wrong)
            assert page.locator("#review").is_hidden()
            assert page.locator("#page").text_content() == wrong["page"]
            assert "完整报告" in page.inner_text("#action")
            assert not page.locator("#evidence").text_content()

    # 仅有 24 条生成答案。第 25 条虽有数，已超出后端核查上限。
    page.evaluate("""() => {
      const digest = crypto.subtle.digest.bind(crypto.subtle);
      window.hashed = [];
      crypto.subtle.digest = (alg, bytes) => {
        window.hashed.push(new TextDecoder().decode(bytes));
        return digest(alg, bytes);
      };
    }""")
    many = "600519 2023年" + "，".join(f"毛利率{i}%" for i in range(25))
    batch = submit(many)
    claims = batch["report"]["claims"]
    assert len(claims) == 25 and claims[-1]["answer"] is None
    assert page.locator("#review").is_visible()
    assert sorted(page.evaluate("window.hashed")) == sorted(
        " ".join(c["answer"]["question"].split()) for c in claims if c["answer"]
    )
    # 伪造与第 24 条相同的第 25 个答案及完整附录。不得派发额外摘要任务。
    oversized = deepcopy(batch)
    report = oversized["report"]
    report["claims"][-1] = deepcopy(claims[-2])
    report["counts"]["NOT_COVERED"] -= 1
    report["counts"][claims[-2]["verdict"]] += 1
    snippet = oversized["evidence"][-1] = batch["evidence"][-2]
    rule = "=" * 68
    oversized["page"] += f"\n{rule}\n第 25 条的证据链\n{rule}\n{snippet}\n"
    submit(many, oversized)
    assert page.locator("#review").is_hidden()
    assert page.locator("#page").text_content() == oversized["page"]
    assert page.evaluate("window.hashed.length") == 24
    page.evaluate("delete crypto.subtle.digest")
    for missing in [True, False]:
        page.evaluate("""missing => {
            crypto.subtle.digest = missing ? undefined : () => Promise.reject(new Error("digest failed"));
        }""", missing)
        submit(question, response)
        assert page.locator("#result").is_hidden() and "Web Crypto" in page.inner_text("#status.error")
        submit(statement, statements)
        assert page.locator("#review").is_hidden()
        assert page.locator("#page").text_content() == statements["page"]
        page.evaluate("delete crypto.subtle.digest")

    # Web Crypto 不能中止。让旧摘要晚于新报告完成，且计时器不得卡在摘要上。
    page.evaluate("""() => {
      const digest = crypto.subtle.digest.bind(crypto.subtle);
      crypto.subtle.digest = (...args) => new Promise(resolve => {
        window.releaseDigest = async () => resolve(await digest(...args));
      });
    }""")
    submit(question, response, wait=False)
    page.wait_for_function("() => !!window.releaseDigest", timeout=3000)
    assert page.locator("#result").is_hidden() and page.locator("#submit").is_disabled()
    page.evaluate("delete crypto.subtle.digest")
    submit(statement, statements)
    page.evaluate("""async () => {
      await window.releaseDigest();
      delete window.releaseDigest;
      await new Promise(requestAnimationFrame);
    }""")
    page.wait_for_function("() => !document.querySelector('#submit').disabled")
    assert page.locator("#review").is_visible() and page.locator("#page").text_content() == statements["page"]

    page.evaluate("""() => {
      window.savedTimer = window.setTimeout;
      window.setTimeout = (callback, ms, ...args) => {
        if (ms === 30000) window.expireDigest = callback;
        return window.savedTimer(callback, ms, ...args);
      };
      crypto.subtle.digest = () => new Promise(() => { window.digestHeld = true; });
    }""")
    submit(question, response, wait=False)
    page.wait_for_function("() => window.digestHeld && !!window.expireDigest", timeout=3000)
    page.evaluate("() => { window.expireDigest(); window.setTimeout = window.savedTimer; delete crypto.subtle.digest; }")
    page.wait_for_selector("#status.error", timeout=3000)
    assert "超时" in page.inner_text("#status") and page.locator("#submit").is_enabled()
    assert page.locator("#result").is_hidden()


def check_evidence_binding(page):
    """用两条计算结果相同、题面不同的真实响应检查索引和回显。"""
    submit = partial(submit_report, page)
    check_question_digests(page, submit)
    text = "\ufeff\n贵州茅台\t2023 年毛利率 91.96%\u2028贵州茅台 2023 年毛利率 60%。"
    original = submit(text)
    report = original["report"]
    first, second = report["claims"]
    a, b = first["answer"], second["answer"]
    assert a["evidence"]["execution_hash"] == b["evidence"]["execution_hash"]
    assert a["question_sha256"] != b["question_sha256"]
    left, right = original["evidence"]
    assert page.locator("#evidence").text_content() == right
    copy_second = page.get_by_role("button", name="复制第 2 条证据")
    assert copy_second.is_visible()
    copy_second.press("Enter")
    page.wait_for_function(
        "async () => (await navigator.clipboard.readText()) === document.querySelector('#evidence').textContent"
    )
    assert page.locator("#page").text_content() == original["page"]
    page.evaluate("() => { navigator.clipboard.writeText = () => Promise.reject(new Error('denied')); }")
    copy_second.click()
    page.wait_for_function("() => document.querySelector('#action').textContent.includes('手动复制')")
    assert page.evaluate("getSelection().toString()") == right
    assert not page.locator("#full").evaluate("el => el.open")
    page.evaluate("""() => {
      navigator.clipboard.writeText = () => new Promise((resolve, reject) => {
        window.rejectCopy = reject;
      });
    }""")
    copy_second.click()
    page.click('[data-filter="CONSISTENT"]')
    page.evaluate("window.rejectCopy()")
    assert not page.inner_text("#action")
    assert page.locator("#evidence").text_content() == left
    assert page.get_by_role("button", name="复制第 1 条证据").is_visible()
    page.evaluate("delete navigator.clipboard.writeText")

    wrong_question = dict(a, question_sha256="0" * 64)
    wrong_execution = dict(a, evidence=dict(a["evidence"], execution_hash="0" * 64))
    for changed in [
        {"evidence": [right, left]}, {"evidence": [left]}, {"evidence": [left, None]},
        {"report": dict(report, claims=[second, first])},
        {"evidence": [left.rsplit("\n", 1)[0], right]},
        {"report": dict(report, claims=[first, dict(second, answer=a)])},
        {"report": dict(report, claims=[dict(first, answer=wrong_question), second])},
        {"report": dict(report, claims=[dict(first, answer=wrong_execution), second])},
    ]:
        submit(text, {**original, **changed})
        assert page.locator("#review").is_hidden(), changed.keys()
        assert page.locator("#page").is_visible()
        assert page.locator("#page").text_content() == original["page"]
        assert "完整报告" in page.inner_text("#action")
        assert not page.locator("#detail button:visible").filter(has_text="证据").count()

    for invalid in [
        {"page": "没有对应报告"},
        dict(original, report=dict(report, text="不同的问题")),
        dict(original, report=dict(report, counts={})),
        dict(original, report=dict(report, counts=dict(report["counts"], CONSISTENT=2))),
        dict(original, report=dict(report, claims=[first, dict(second, verdict="未知")])),
        dict(original, report=dict(report, claims=[first, dict(second, answer=None)])),
    ]:
        submit(text, invalid)
        assert page.locator("#result").is_hidden()
        assert page.locator("#submit").is_enabled()
        assert page.input_value("#text") == text

    question = "600519 2023 年毛利率是多少？"
    response = submit(question)
    assert page.locator("#page").is_visible()
    synthetic = submit("900001 2023 年毛利率是多少？")
    assert "合成" in page.inner_text("#result-title")
    for changed in [
        {"page": synthetic["page"]},
        {"page": synthetic["page"], "report": dict(response["report"], answer=synthetic["report"]["answer"])},
        {"page": response["page"].replace(response["report"]["answer"]["evidence"]["execution_hash"], "0" * 64)},
    ]:
        submit(question, {**response, **changed})
        assert page.locator("#result").is_hidden()
        assert page.locator("#status.error").is_visible()
    submit(question)
    assert page.locator("#page").text_content() == response["page"]
    assert "合成" not in page.inner_text("#result-title")
    submit(question, dict(response, page=response["page"] + "\ud800"))
    page.click("#download")
    assert "复制完整报告" in page.inner_text("#action")
    text_page = response["page"] + "\r\n  证据 🧾\t\n"
    submit(question, dict(response, page=text_page, model_note="单列的模型服务提示"))
    assert page.locator("#model").is_visible()
    download_report(page, text_page)
    check_stream(page, question, response)


def check_stream(page, question, response):
    """用同一份真实回答回放坏帧、分片、延迟结束及取消。"""
    progress = '{"progress":"复核中"}\n'.encode()
    final = json.dumps(response, ensure_ascii=False).encode() + b"\n"
    # 即使局部响应里碰巧有一份完整报告，也不能将其作为本次结果。
    page.route("**/verify/stream", lambda route: route.fulfill(
        status=206, content_type="application/x-ndjson", body=final
    ), times=1)
    page.click("#submit")
    page.wait_for_selector("#result:visible, #status.error")
    assert page.locator("#result").is_hidden(), "206 局部响应"
    for name, body in {
        "两份报告": final + final,
        "报告后还有进度": final + progress,
        "尾行未结束": final + b"{",
        "缺少末行换行": progress + final[:-1],
        "只有进度": progress,
        "无效的 UTF-8": b'{"progress":"a\xff"}\n' + final,
        "无效进度": b'{"progress":false}\n' + final,
        "进度混入结果": b'{"progress":"a",' + final[1:],
    }.items():
        page.route("**/verify/stream", lambda route: route.fulfill(
            content_type="application/x-ndjson", body=body
        ), times=1)
        page.fill("#text", question)
        page.click("#submit")
        page.wait_for_selector("#result:visible, #status.error")
        assert page.locator("#result").is_hidden(), name
        assert page.locator("#submit").is_enabled(), name
        assert page.input_value("#text") == question

    # 拒绝响应头后，立即释放未读的响应体，不等待结束。
    for status, mime in [(206, "application/x-ndjson"), (200, "application/json")]:
        page.evaluate("""([status, mime]) => {
          window.cancelled = false;
          window.fetch = async () => new Response(new ReadableStream({
            cancel() { window.cancelled = true; },
          }), {status, headers: {"Content-Type": mime}});
        }""", [status, mime])
        page.click("#submit")
        page.wait_for_selector("#status.error", timeout=3000)
        assert page.evaluate("window.cancelled")
        assert page.locator("#result").is_hidden()
        assert page.locator("#submit").is_enabled()

    # 在“复”字中间拆包，并且保持连接，直到测试主动关闭。
    page.evaluate("""() => {
      window.streams = [];
      window.fetch = async (url, {signal}) => new Response(new ReadableStream({
        start(controller) {
          streams.push({controller, signal, send(text) {
            const bytes = new TextEncoder().encode(text);
            controller.enqueue(bytes.slice(0, 15));
            controller.enqueue(bytes.slice(15));
          }});
        },
      }), {headers: {"Content-Type": "application/x-ndjson; charset=utf-8"}});
    }""")
    page.click("#submit")
    page.evaluate("text => streams[0].send(text)", progress.decode())
    page.wait_for_function("() => document.querySelector('#status').textContent === '复核中'")
    page.evaluate("text => streams[0].send(text)", final.decode())
    # 编辑后立即重新提交。上一份核查的清理不得把新提交标记为已结束。
    page.evaluate("""question => {
      const text = document.querySelector("#text");
      text.value = " " + question;
      text.dispatchEvent(new Event("input"));
      document.querySelector("#query").requestSubmit();
    }""", question)
    assert page.evaluate("streams.length === 2 && streams[0].signal.aborted")
    page.evaluate("text => streams[1].send(text)", progress.decode() + final.decode())
    page.wait_for_function("() => document.querySelector('#status').textContent === '复核中'")
    assert page.locator("#submit").is_disabled()
    assert page.locator("#result").is_hidden()
    page.evaluate("streams[1].controller.close()")
    page.wait_for_selector("#page")
    assert page.locator("#page").text_content() == response["page"]
    assert page.locator("#submit").is_enabled()
    page.clock.install()
    page.click("#submit")
    page.evaluate("text => streams[2].send(text)", progress.decode())
    page.clock.fast_forward(31_000)
    assert page.evaluate("streams.length === 3 && streams[2].signal.aborted")
    assert page.locator("#result").is_hidden()
    assert page.locator("#submit").is_enabled()
    assert "超时" in page.inner_text("#status")


def check_metric_details(page, posts):
    """只有明确查看口径才读取原文。查看和关闭不得影响草稿。"""
    current = page.input_value("#text")
    before = len(posts)
    calls = []
    page.on("request", lambda req: calls.append(req) if "/coverage?metric=" in req.url else None)
    page.click("#catalog")
    page.fill("#find", "毛利率")
    show = page.get_by_role("button", name="查看毛利率口径")
    assert show.count() == 1 and not calls
    original = page.get_by_role("region", name="指标口径原文")
    detail = page.locator("#metricDetail")
    endpoint = page.url + "coverage?metric=gross_profit_margin"
    with page.expect_response(endpoint) as response:
        show.press("Enter")
    data = response.value.json()
    original.wait_for()
    assert original.text_content() == data["page"]
    assert [(req.method, req.url) for req in calls] == [("GET", endpoint)]
    assert not calls[0].post_data
    assert page.locator("#picker").evaluate("el => el.scrollWidth <= el.clientWidth")
    assert original.evaluate("el => el.scrollWidth <= el.clientWidth && el.scrollHeight > el.clientHeight")
    capture(page, "metric-phone")
    page.get_by_role("button", name="复制指标口径").press("Enter")
    page.wait_for_function("async text => (await navigator.clipboard.readText()) === text", arg=data["page"])
    original.press("Escape")
    assert detail.is_hidden() and show.evaluate("el => el === document.activeElement")
    assert page.input_value("#text") == current

    def with_digest(text):
        return dict(data, page=text, page_sha256=sha256(text.encode()).hexdigest())

    body = data["page"]
    for status, invalid in [
        (206, data), (200, dict(data, version=data["version"] + 1)),
        (200, dict(data, aliases=[])), (200, dict(data, page=body[:-1])),
        (200, with_digest(body.replace("毛利率", "流动比率", 1))),
        (200, with_digest(body.replace("也叫：", "另有：", 1))),
        (200, with_digest(body.split("系统实际执行的表达式")[0] + "系统实际执行的表达式\n  ")),
    ]:
        page.route(endpoint, lambda route: route.fulfill(status=status, json=invalid), times=1)
        show.click()
        page.get_by_role("button", name="重新读取口径").wait_for()
        assert original.is_hidden() and not page.text_content("#metricPage")
        page.get_by_role("button", name="返回指标列表").click()

    # 在异步摘要已算好但尚未返回时切换搜索，再试关闭整个对话框。
    page.evaluate("""() => {
      const fetch = window.fetch;
      window.fetch = (url, init) => {
        window.detailSignal = init.signal;
        return fetch(url, init);
      };
      const digest = crypto.subtle.digest.bind(crypto.subtle);
      crypto.subtle.digest = async (...args) => {
        const bytes = await digest(...args);
        return new Promise(resolve => { window.finishDigest = () => resolve(bytes); });
      };
      window.restoreDetails = () => { window.fetch = fetch; delete crypto.subtle.digest; };
    }""")
    for close in [False, True]:
        show.click()
        page.wait_for_function("() => !!window.finishDigest")
        if close:
            page.get_by_role("button", name="关闭", exact=True).click()
        else:
            page.fill("#find", "roe")
        page.wait_for_function("() => window.detailSignal.aborted")
        page.evaluate("() => { window.finishDigest(); delete window.finishDigest; }")
        assert detail.is_hidden() and not page.text_content("#metricPage")
        if not close:
            page.fill("#find", "毛利率")
    page.evaluate("window.restoreDetails()")
    assert len(posts) == before and page.input_value("#text") == current


def check_claim_search(page):
    """只查原始声明。无匹配时不保留旧证据或活动的单条复制入口。"""
    search = page.get_by_role("searchbox", name="查找声明原文")
    clear = page.get_by_role("button", name="清除查找")
    pager = page.get_by_role("navigation", name="声明分页")
    jump = pager.get_by_label("选择声明页码")
    rows = page.locator("#claims button")
    text = "披露ROA变化；" * 24 + "盈利能力增强；" + "ＲＯＡ变化；" * 2 + "贵州茅台2023年毛利率60%"
    submit_report(page, "盈利能力增强；" * 23 + "贵州茅台2023年毛利率60%")
    assert not search.count()
    data = submit_report(page, text)
    assert len(data["report"]["claims"]) == 28 and search.is_visible()
    assert not search.input_value() and clear.is_disabled()
    requests = []
    def record(req):
        requests.append(req)

    page.on("request", record)
    jump.select_option("2")
    search.fill("r\u0085ｏ\ufeff A")
    assert search.evaluate("el => document.activeElement === el")
    assert "1–24 / 26" in pager.inner_text() and jump.input_value() == "1"
    assert "全部 26" in page.inner_text("#filters")
    assert "不是可核声明 26" in page.inner_text("#filters")
    jump.select_option("2")
    assert rows.count() == 2 and rows.first.locator("small").inner_text() == "26"
    search.press("Escape")
    assert not search.input_value() and jump.input_value() == "1"
    page.click('[data-filter="INCONSISTENT"]')
    search.fill("ｒｏａ")
    assert "没有" in page.inner_text("#matches") and not rows.count()
    assert page.locator("#detail").is_hidden() and not page.locator("#evidence").text_content()
    assert "全部 26" in page.inner_text("#filters") and "不一致 0" in page.inner_text("#filters")
    search.dispatch_event("keydown", {"key": "Escape", "isComposing": True})
    assert search.input_value() == "ｒｏａ"
    clear.click()
    assert search.evaluate("el => document.activeElement === el")
    assert rows.count() == 1 and "第 28 条" in page.inner_text("#verdict")
    search.fill("６０ ％")
    search.press("Enter")
    proof = data["evidence"][-1]
    assert proof and page.locator("#evidence").text_content() == proof
    page.get_by_role("button", name="复制第 28 条证据").click()
    page.wait_for_function("async text => (await navigator.clipboard.readText()) === text", arg=proof)
    page.locator("#result").evaluate("el => el.scrollIntoView()")
    capture(page, "search-" + str(page.viewport_size["width"]))
    for term in ("[.*]", "营业成本", "91.96"):
        search.fill(term)
        assert "全部 0" in page.inner_text("#filters")
        assert "没有" in page.inner_text("#matches") and not rows.count()
    assert page.locator("#page").text_content() == data["page"]
    page.click("#copy")
    page.wait_for_function("async text => (await navigator.clipboard.readText()) === text", arg=data["page"])
    download_report(page, data["page"])
    page.remove_listener("request", record)
    assert not [req for req in requests if req.url.startswith(("http:", "https:"))]
    submit_report(page, text)
    assert not search.input_value() and rows.count() == 24
    assert page.locator('[data-filter="ALL"]').get_attribute("aria-pressed") == "true"


def check_pagination(page, posts):
    """在手机宽度核对原始行号、筛选、键盘、复制与真实服务端报告。"""
    rows = page.locator("#claims button")
    pages = page.get_by_role("navigation", name="声明分页")
    jump = pages.get_by_label("选择声明页码")
    previous = pages.get_by_role("button", name="上一页")
    following = pages.get_by_role("button", name="下一页")

    def submit(text, total):
        data = submit_report(page, text)
        page.wait_for_selector("#review")
        assert len(data["report"]["claims"]) == total
        assert page.locator("#page").text_content() == data["page"]
        return data

    large = "a;" * 3999 + "1%"  # 恰好 8,000 字节。最后一条拒核，仍有证据。
    mixed = "盈利能力增强；" * 49 + "贵州茅台2023年毛利率60%"
    submit(large, 4000)
    mounted = rows.count()
    response = submit(mixed, 50)
    assert (mounted, rows.count()) == (24, 24), (mounted, rows.count())
    before = len(posts)
    assert "1–24 / 50" in pages.inner_text() and previous.is_disabled()
    following.press("Enter")
    assert rows.first.locator("small").inner_text() == "25" and jump.input_value() == "2"
    previous.press("Enter")
    assert jump.evaluate("el => el === document.activeElement")
    jump.select_option("2")
    following.press("Enter")
    assert jump.evaluate("el => el === document.activeElement") and following.is_disabled()
    assert "49–50 / 50" in pages.inner_text() and rows.count() == 2
    assert rows.last.get_attribute("aria-pressed") == "true"
    assert rows.last.locator("small").inner_text() == "50"
    rows.last.press("Enter")
    assert page.locator("#detail").evaluate("el => el === document.activeElement")
    proof = response["evidence"][-1]
    assert proof and page.locator("#evidence").text_content() == proof
    page.get_by_role("button", name="复制第 50 条证据").click()
    page.wait_for_function("async text => (await navigator.clipboard.readText()) === text", arg=proof)
    page.press("#back", "Enter")
    assert rows.last.evaluate("el => el === document.activeElement")
    page.click('[data-filter="NOT_CHECKABLE"]')
    assert "1–24 / 49" in pages.inner_text() and jump.input_value() == "1"
    assert page.locator("#evidence").is_hidden() and not page.inner_text("#action")
    jump.select_option("3")
    assert rows.count() == 1 and rows.first.locator("small").inner_text() == "49"
    page.click('[data-filter="INCONSISTENT"]')
    assert pages.is_hidden() and rows.first.locator("small").inner_text() == "50"
    download_report(page, response["page"])
    assert page.locator("#evidence").text_content() == proof
    page.click("#copy")
    page.wait_for_function("async text => (await navigator.clipboard.readText()) === text", arg=response["page"])
    assert len(posts) == before

    response = submit(large, 4000)
    assert "1–24 / 4000" in pages.inner_text() and jump.input_value() == "1"
    assert jump.locator("option").count() == 167
    before = len(posts)
    jump.select_option("167")
    assert "3985–4000 / 4000" in pages.inner_text() and rows.count() == 16
    assert rows.last.locator("small").inner_text() == "4000"
    assert "第 4000 条" in page.inner_text("#verdict")
    assert page.locator("#evidence").text_content() == response["evidence"][-1]
    assert page.locator("#page").text_content() == response["page"]
    pages.evaluate("el => el.scrollIntoView()")
    capture(page, "pagination-phone")
    download_report(page, response["page"])
    assert len(posts) == before
    page.fill("#text", "新的草稿")
    assert pages.is_hidden() and not rows.count()
    assert page.locator("#download").is_hidden()


def check_replay(page, url, key, posts):
    """复算只填入公开原文，不保留到历史状态或自动提交。"""
    draft = "贵州茅台 2023 年毛利率91.96%，归母净利率50.6%\n复核 + & # = <b>测试</b> 🧾"
    page.fill("#text", draft)
    page.click("#submit")
    page.wait_for_selector("#result")
    before = len(posts)
    page.click("#share")
    link = page.input_value("#url")
    assert link.startswith(url + f"#bytes={len(draft.encode())}&text=")
    assert key not in link

    # 初次打开先鉴权，在等待令牌时也清空地址栏。
    opened = page.context.new_page()
    requests = []
    opened.on("request", lambda req: requests.append((req.method, req.url)))
    opened.goto(link)
    opened.wait_for_selector("#key")
    assert opened.url == url and not opened.input_value("#text")
    opened.fill("#key", key)
    opened.get_by_text("读取覆盖范围").click()
    opened.wait_for_selector("#query")
    assert opened.input_value("#text") == draft
    assert all(method == "GET" and "text=" not in target for method, target in requests)
    # 令牌失效后后退，重新鉴权不能带回刚才那条链接的草稿。
    opened.goto(url + "#bytes=3&text=abc")
    opened.wait_for_function("() => document.querySelector('#text').value === 'abc'")
    opened.route("**/verify/stream", lambda route: route.fulfill(
        status=401, json={"detail": "请重新输入令牌"}
    ), times=1)
    opened.click("#submit")
    opened.wait_for_selector("#key")
    opened.evaluate("""() => new Promise(resolve => {
        addEventListener('popstate', () => resolve(), {once: true})
        history.back()
    })""")
    opened.fill("#key", key)
    opened.get_by_text("读取覆盖范围").click()
    opened.wait_for_selector("#query")
    assert not opened.input_value("#text") and opened.locator("#submit").is_disabled()
    assert sum(method == "POST" for method, _ in requests) == 1
    opened.close()

    for bad in [
        link.split("%25")[0], link.split("%EF%BC%8C")[0], url + "#bytes=120",
        link[:-1], link + "&bytes=1", link + "&text=x", link + "&auto=1",
        url + "#text=a&text=b", url + "#text=a&bytes=01", url + "#text=%FF",
        url + "#text=%00&bytes=1", url + "#text=%20", url + "#text=" + "a" * 8001,
    ]:
        page.goto(bad)
        page.wait_for_function("() => location.hash === ''")
        assert "复算链接不完整" in page.inner_text("#status")
        assert page.locator("#result").is_hidden()
        assert not page.input_value("#text") and page.locator("#submit").is_disabled()

    page.goto(url + "#" + urlencode({"text": draft}))
    page.wait_for_function("() => location.hash === ''")
    assert page.input_value("#text") == draft
    assert "旧版" in page.inner_text("#status") and "长度" in page.inner_text("#status")
    page.goto(link)
    page.wait_for_function("() => location.hash === ''")
    assert page.input_value("#text") == draft
    assert "旧版" not in page.inner_text("#status")
    assert page.evaluate("!JSON.stringify(history.state).includes('贵州茅台')")
    assert len(posts) == before
    page.click("#submit")
    page.wait_for_selector("#result")
    page.evaluate("history.back()")
    page.wait_for_function("() => !document.querySelector('#text').value")
    assert page.locator("#result").is_hidden()
    page.fill("#text", "当前历史项的草稿")
    page.evaluate("history.forward()")
    page.wait_for_function("() => !document.querySelector('#text').value")
    assert len(posts) == before + 1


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
    assert page.get_by_role("navigation", name="声明分页").is_hidden()
    assert "待核声明" in page.inner_text("#result-title")
    original = page.locator("#page").text_content()
    assert "不一致" in original
    capture(page, "result")
    check_download_fallback(page, original)

    page.click('[data-filter="INCONSISTENT"]')
    assert page.locator("#claims button").count() == 1
    assert "流动比率" in page.locator("#evidence").text_content()
    assert "4.623" in page.locator("#reason").inner_text()
    page.click('[data-filter="NOT_CHECKABLE"]')
    assert "盈利能力" in page.locator("#detail").inner_text()
    assert page.locator("#evidence").is_hidden()
    assert not page.locator("#detail button:visible").filter(has_text="证据").count()
    page.click('[data-filter="ALL"]')
    page.locator("#claims button").first.press("Enter")
    assert "年报第 63 页" in page.locator("#evidence").text_content()
    assert "91.955%" in page.inner_text("#reason") and "91.965%" in page.inner_text("#reason")
    page.click("#copy")
    page.wait_for_function("async () => (await navigator.clipboard.readText()) === document.querySelector('#page').textContent")
    page.click("#share")
    link = page.input_value("#url")
    assert key not in link and "#bytes=" in link and "&text=" in link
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
    check_metric_details(page, posts)
    page.click("#catalog")
    page.wait_for_selector("#metrics .pick")
    assert page.locator("#metrics .pick").count() == 20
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
    page.locator("#metrics .pick").first.click()
    assert "贵州茅台 2023 年毛利率是多少" in page.input_value("#text")
    assert len(posts) == before and page.locator("#result").is_hidden()
    page.click("#submit")
    page.wait_for_selector("#result")
    assert "0.919649" in page.inner_text("#page")
    check_claim_search(page)
    page.set_viewport_size({"width": 1360, "height": 880})
    check_claim_search(page)
    page.set_viewport_size({"width": 360, "height": 800})
    check_pagination(page, posts)
    check_replay(page, url, key, posts)
    check_evidence_binding(page)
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
