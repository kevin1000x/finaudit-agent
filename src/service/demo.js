"use strict";

const $ = id => document.getElementById(id);
const verdicts = {
  INCONSISTENT: "不一致", AMBIGUOUS_BASIS: "口径未声明",
  NOT_COVERED: "核不了", NOT_CHECKABLE: "不是可核声明", CONSISTENT: "一致",
};
const pageSize = 24;
const maxCheckedClaims = 24;  // verify.MAX_CHECKABLE_CLAIMS
const maxQuestionBytes = 32 * 1024;  // 题面可能比输入多出前文限定和主体。
let maxBytes;
let catalog;
let hasMetricDetails = false;
let activeMetric;
let pending;
let copySequence = 0;

function node(tag, text, className = "") {
  const el = document.createElement(tag);
  el.textContent = text;
  el.className = className;
  return el;
}

const evidenceBar = node("div", "", "row");
const copyEvidence = node("button", "", "plain");
$("source").before(evidenceBar);
evidenceBar.append($("source"), copyEvidence);

function statusLine(message, error = false) {
  $("status").textContent = message;
  $("status").classList.toggle("error", error);
}

function clearResult() {
  pending?.abort();
  pending = null;
  copySequence++;
  copyEvidence.onclick = null;
  $("download").onclick = null;
  $("claimSearch").value = $("matches").textContent = "";
  $("claimSearch").oninput = $("claimSearch").onkeydown = $("clearSearch").onclick = null;
  evidenceBar.hidden = true;
  $("link").hidden = $("result").hidden = true;
  $("url").value = "";
  for (const id of ["page", "filters", "pager", "claims", "action", "evidence", "reason", "claim", "inherited", "model"]) {
    $(id).replaceChildren();
  }
  statusLine("");
  updateCount();
}

function updateCount() {
  const text = $("text").value;
  const bytes = new TextEncoder().encode(text).length;
  const over = bytes > maxBytes;
  $("count").textContent = bytes + " / " + maxBytes + " 字节";
  $("count").classList.toggle("error", over);
  $("text").setAttribute("aria-invalid", String(over));
  $("submit").disabled = !!pending || over || !text.trim();
  $("clear").disabled = !text;
  if (over) statusLine("输入超过上限，请删减 " + (bytes - maxBytes) + " 字节后再核查。", true);
}

function replaySize(text) {
  if (!present(text) || text.includes("\0")) return 0;
  const bytes = new TextEncoder().encode(text).length;
  return bytes <= maxBytes ? bytes : 0;
}

// 长度用于发现截断，不能证明来源。旧链接使用表单编码，空格写成加号。
function readReplay(hash) {
  if (hash.length > maxBytes * 3 + 48) return null;
  // 长度放在原文之前。截掉末尾也不会被当作没有长度的旧链接。
  const match = /^#(?:bytes=([1-9]\d{0,3})&)?text=([^&#]+)$/.exec(hash);
  if (!match) return null;
  const legacy = !match[1];
  try {
    const text = decodeURIComponent(legacy ? match[2].replaceAll("+", " ") : match[2]);
    const bytes = replaySize(text);
    if (!bytes || (!legacy && bytes !== Number(match[1]))) return null;
    return {text, legacy};
  } catch {
    return null;
  }
}

// 等待令牌时就从地址栏移除原文。只在鉴权后预填，不自动提交。
let replayHash = "";
function takeFragment() {
  if (!/(?:^#|&)(?:text|bytes)(?:=|&|$)/.test(location.hash)) return;
  replayHash = location.hash;
  history.replaceState({replay: performance.now()}, "", "/");
  prefill();
}

function prefill() {
  if ($("query").hidden || !replayHash) return;
  const draft = readReplay(replayHash);
  replayHash = "";
  $("text").value = draft?.text ?? "";
  clearResult();
  if (!draft) statusLine("复算链接不完整或无效，请核对原文后重新生成。", true);
  else if (draft.legacy) statusLine("旧版链接无法核对原文长度。请确认内容完整后再提交复算。");
  else statusLine("已从链接填入原文。请检查后再提交复算。");
  $("text").focus();
}

async function request(path, body, signal) {
  const headers = {};
  const key = $("key").value.trim();
  if (key && /[^ -~]/.test(key)) throw new Error("本机服务令牌仅支持可打印 ASCII 字符。");
  if (key) headers["X-Finaudit-Token"] = key;
  if (body) headers["Content-Type"] = "application/json";
  const response = await fetch(path, {
    method: body ? "POST" : "GET", headers, body, signal,
    credentials: "omit", redirect: "error",
  });
  signal?.throwIfAborted();
  if (response.status === 401) {
    if ($("picker").open) $("picker").close();
    $("auth").hidden = false;
    $("coverage").hidden = $("query").hidden = $("examples").hidden = true;
    $("key").focus();
  }
  if (!response.ok) throw new Error((await response.json()).detail);
  return response;
}

function failure(error) {
  const message = error instanceof TypeError || error instanceof SyntaxError
    ? "未收到有效响应，请确认本机服务正在运行后重试。" : error.message;
  statusLine(message, true);
}

async function coverage(event) {
  event?.preventDefault();
  $("retry").hidden = true;
  const button = $("auth").querySelector("button");
  button.disabled = true;
  try {
    const data = await (await request("/coverage")).json();
    $("real").replaceChildren();
    $("company").replaceChildren();
    $("synthetic").replaceChildren();
    for (const row of data.rows) {
      const year = row.fiscal_year + " 年";
      if (row.nature === "real") {
        const line = node("div", "", "row");
        const name = node("strong", row.short_name, "group");
        name.append(node("small", row.stock_code));
        line.append(name, node("span", year, "year"));
        $("real").append(line);
        const label = [row.short_name, row.stock_code, year].join(" · ");
        $("company").add(new Option(label, row.short_name + " " + year));
      } else {
        $("synthetic").append(node("span", "合成 " + row.stock_code + " · " + year));
      }
    }
    catalog = data.metrics;
    hasMetricDetails = data.metric_details === true;
    $("catalog").disabled = !$("company").options.length || catalog?.length === 0;
    $("notice").textContent = data.notice;
    $("auth").hidden = true;
    $("coverage").hidden = $("query").hidden = $("examples").hidden = false;
    maxBytes = data.max_bytes;
    statusLine("");
    updateCount();
    prefill();
  } catch (error) {
    failure(error);
    $("retry").hidden = !$("auth").hidden;
  } finally {
    button.disabled = false;
  }
}

async function sha256(bytes) {
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, "0")).join("");
}

// 只请求登记 ID。正文来自同一份口径，核对目录版本和完整原文后再展示。
async function readMetric({id, name, aliases, version}, signal) {
  const invalid = new Error("指标口径不完整或版本已变更，请刷新后再试。");
  if (typeof id !== "string" || !/^[a-z][a-z0-9_]{0,127}$/.test(id)) throw invalid;
  const response = await request("/coverage?metric=" + id, undefined, signal);
  if (response.status !== 200) {
    if (response.body) void response.body.cancel().catch(() => {});
    throw invalid;
  }
  const data = await response.json();
  const heading = `${name}    ${id}    版本 ${version}\n` +
    (aliases.length ? "也叫：" + aliases.join("、") + "\n" : "");
  const section = "\n系统实际执行的表达式\n";
  if (data?.id !== id || data.name !== name || data.version !== version ||
      !Array.isArray(data.aliases) || data.aliases.length !== aliases.length ||
      aliases.some((alias, i) => data.aliases[i] !== alias) ||
      typeof data.page !== "string" || !data.page.startsWith(heading) ||
      !present(data.page.split(section)[1]) || typeof data.page_sha256 !== "string") throw invalid;
  const hex = await sha256(new TextEncoder().encode(data.page));
  signal.throwIfAborted();
  if (data.page_sha256 !== hex) throw invalid;
  return data.page;
}

function hideMetric(restoreFocus = false) {
  if (!activeMetric) return;
  const {controller, trigger} = activeMetric;
  activeMetric = null;
  controller.abort();
  copySequence++;
  $("metricDetail").hidden = true;
  $("metricPage").textContent = $("metricStatus").textContent = "";
  $("metricPick").onclick = $("metricRetry").onclick = null;
  $("metrics").hidden = false;
  if (restoreFocus) trigger.focus();
}

async function showMetric(metric, trigger, choose) {
  const controller = new AbortController();
  activeMetric = {controller, trigger};
  const timer = setTimeout(() => controller.abort(), 30_000);
  const status = $("metricStatus");
  $("metrics").hidden = true;
  $("metricDetail").hidden = false;
  $("metricName").textContent = metric.name + " · v" + metric.version;
  $("metricPick").onclick = choose;
  $("metricRetry").onclick = () => showMetric(metric, trigger, choose);
  $("metricPage").hidden = $("metricCopy").hidden = $("metricRetry").hidden = true;
  status.classList.remove("error");
  status.textContent = "正在读取指标口径…";
  $("metricBack").focus();
  try {
    const page = await readMetric(metric, controller.signal);
    if (activeMetric?.controller !== controller || !$("picker").open) return;
    $("metricPage").textContent = page;
    $("metricPage").hidden = $("metricCopy").hidden = false;
    $("metricPage").scrollTop = 0;
    status.textContent = "";
  } catch {
    if (activeMetric?.controller !== controller || !$("picker").open) return;
    status.textContent = controller.signal.aborted ? "读取口径超时，请重试。" : "未能核实指标口径，请重新读取或刷新页面。";
    status.classList.add("error");
    $("metricRetry").hidden = false;
  } finally {
    clearTimeout(timer);
  }
}

$("metricCopy").onclick = () => copy($("metricPage"), "指标口径", $("metricStatus"));
$("metricBack").onclick = () => hideMetric(true);
$("company").onchange = () => hideMetric();
$("picker").onclose = () => hideMetric();
$("picker").oncancel = event => {
  if (!activeMetric) return;
  event.preventDefault();
  hideMetric(true);
};

// 目录仅供选择问法。绝不在打开、搜索或关闭对话框时提交用户输入。
function renderMetrics(entries) {
  hideMetric();
  const list = $("metrics");
  const term = $("find").value.trim().toLowerCase();
  list.replaceChildren();
  for (const metric of entries) {
    const {name, id, aliases, version} = metric;
    if (![name, id, ...aliases].some(s => s.toLowerCase().includes(term))) continue;
    const row = node("div", "", "metric");
    const button = node("button", "", "pick");
    button.append(node("strong", name), node("small", "v" + version));
    const other = aliases.filter(alias => alias !== name);
    if (other.length) button.append(node("span", other.join(" · ")));
    button.onclick = () => {
      $("picker").close();
      $("text").value = $("company").value + name + "是多少？";
      clearResult();
      $("text").focus();
    };
    row.append(button);
    if (hasMetricDetails) {
      const inspect = node("button", "查看口径", "inspect");
      inspect.setAttribute("aria-label", "查看" + name + "口径");
      inspect.setAttribute("aria-controls", "metricDetail");
      inspect.onclick = () => showMetric(metric, inspect, button.onclick);
      row.append(inspect);
    }
    list.append(row);
  }
  if (!list.childElementCount) list.textContent = "没有匹配的指标，请更换关键词。";
  list.scrollTop = 0;
}

$("catalog").onclick = async () => {
  $("catalog").disabled = true;
  try {
    const entries = catalog ?? await (await request("/metrics")).json();
    $("find").value = "";
    $("find").oninput = () => renderMetrics(entries);
    renderMetrics(entries);
    $("picker").showModal();
  } catch (error) {
    failure(error);
  } finally {
    $("catalog").disabled = false;
  }
};

function badge(kind) {
  const label = node("span", verdicts[kind], "badge");
  label.dataset.kind = kind;
  return label;
}

// 与 verify._normalize_lines 一致，保留影响判定的换行，BOM 不能把两侧数字拼在一起。
function normalizedInput(text) {
  return text.split(/[\n\r\f\v\u001c-\u001e\u0085\u2028\u2029]/u)
    .map(line => line.split(/[\p{White_Space}\u001f\ufeff]+/u).filter(Boolean).join(" "))
    .filter(Boolean).join("\n");
}

function present(text) {
  return typeof text === "string" && text.trim().length > 0;
}

function validAnswer(answer) {
  const ev = answer?.evidence;
  if (!ev || typeof ev !== "object" || Array.isArray(ev)) return false;
  if (ev.data_source != null && typeof ev.data_source !== "string") return false;
  if (answer.refused === true) return answer.value === null && answer.refusal?.refused === true;
  return answer.refused === false && answer.refusal === null && present(ev.data_source) &&
    typeof answer.value === "string" && /^-?\d+(?:\.\d+)?(?:E[+-]?\d+)?$/.test(answer.value) &&
    typeof ev.execution_hash === "string" && /^[0-9a-f]{64}$/.test(ev.execution_hash);
}

function normalizedQuestion(text) {
  return text.split(/[\p{White_Space}\u001c-\u001f]+/u).filter(Boolean).join(" ");
}

// 同一公司年度同一指标的执行指纹可以相同，还要核对题面和附录中的提问指纹。
function matchesAnswer(answer, asked, page) {
  function matches(label, value) {
    if (typeof value !== "string" || !/^[0-9a-f]{64}$/.test(value)) return false;
    const heading = "\n      " + label + "\n      ↳ ";
    const at = page.indexOf(heading);
    return at >= 0 && at === page.lastIndexOf(heading) && page.startsWith(value + "\n", at + heading.length);
  }
  return (answer.question === asked || answer.question === normalizedQuestion(asked)) &&
    matches("这次提问的指纹", answer.question_sha256) &&
    matches("这次执行的指纹", answer.evidence.execution_hash);
}

// 附录和结构化字段可能同时写错。按 answer_question 的 " ".join(question.split())
// 从带有承接内容的题面另算摘要。它只核对本次响应内部的一致性，不认证来源。
// false 表示收到的数据不符，null 表示浏览器无法计算。
async function questionDigestsMatch(report, signal) {
  const answers = report.answer ? [report.answer] : [];
  for (const {answer} of report.claims) {
    if (answer) answers.push(answer);
    if (answers.length > maxCheckedClaims) return false;
  }
  if (!answers.length) return true;
  // digest 不接受 AbortSignal。编辑或超时时立即退出，不等待旧摘要。
  signal.throwIfAborted();
  let cancel;
  const cancelled = new Promise(resolve => {
    cancel = () => resolve(false);
    signal.addEventListener("abort", cancel, {once: true});
  });
  try {
    if (typeof globalThis.crypto?.subtle?.digest !== "function") return null;
    const checks = answers.map(async ({question, question_sha256}) => {
      if (question.length > maxQuestionBytes || /[\ud800-\udfff]/u.test(question)) return false;
      const bytes = new TextEncoder().encode(normalizedQuestion(question));
      return bytes.length > 0 && bytes.length <= maxQuestionBytes && await sha256(bytes) === question_sha256;
    });
    return await Promise.race([Promise.all(checks).then(results => results.every(Boolean)), cancelled]);
  } catch {
    return null;
  } finally {
    signal.removeEventListener("abort", cancel);
  }
}

function validReport({report, page, model_note}, input) {
  if (!present(page) || !present(report?.text) || report.text !== normalizedInput(input) ||
      (model_note != null && typeof model_note !== "string") ||
      !Array.isArray(report.claims) || !report.counts) return false;
  if (report.read_as === "QUESTION") {
    if (report.claims.length || !validAnswer(report.answer) ||
        !matchesAnswer(report.answer, report.text, page)) return false;
  } else if (report.read_as !== "STATEMENT" || !report.claims.length || report.answer !== null) {
    return false;
  }
  const counts = Object.fromEntries(Object.keys(verdicts).map(kind => [kind, 0]));
  for (const claim of report.claims) {
    if (!present(claim?.text) || !present(claim.reason) ||
        (claim.inherited !== null && typeof claim.inherited !== "string") ||
        typeof claim.verdict !== "string" || !Object.hasOwn(counts, claim.verdict)) return false;
    const {answer, verdict} = claim;
    if (answer === null) {
      if (verdict !== "NOT_CHECKABLE" && verdict !== "NOT_COVERED") return false;
    } else if (verdict === "NOT_CHECKABLE" || !validAnswer(answer) ||
               (answer.refused && verdict !== "NOT_COVERED")) return false;
    counts[verdict]++;
  }
  return Object.keys(counts).every(kind => report.counts[kind] === counts[kind]);
}

// 整份报告接在摘要之后的每一段证据都必须与原序号逐字相符。禁止从报告猜测缺失片段。
function aligned({report, page, evidence}) {
  if (!Array.isArray(evidence) || evidence.length !== report.claims.length) return false;
  const rule = "=".repeat(68);
  let end = page.length;
  for (let i = evidence.length - 1; i >= 0; i--) {
    const {answer, asked, inherited, text} = report.claims[i];
    const snippet = evidence[i];
    if (answer === null) {
      if (snippet !== null) return false;
      continue;
    }
    if (typeof snippet !== "string" || !snippet.startsWith("问的是什么\n") ||
        typeof asked !== "string" || !(inherited ? asked.endsWith(text) : asked === text) ||
        !matchesAnswer(answer, asked, snippet)) return false;
    const section = `\n${rule}\n第 ${i + 1} 条的证据链\n${rule}\n${snippet}\n`;
    if (!page.endsWith(section, end)) return false;
    end -= section.length;
  }
  return true;
}

// 只按服务端给出的五态分组。保留原始序号，筛选后的下标不能用来查证据。
function review(report, evidence) {
  const claims = report.claims;
  const filters = $("filters");
  const list = $("claims");
  const search = $("claimSearch");
  const clear = $("clearSearch");
  let current = "ALL";
  function normalize(text) {
    return text.normalize("NFKC").replace(/[\p{White_Space}\uFEFF]/gu, "").toLowerCase();
  }
  const searchable = claims.length > pageSize;
  const texts = searchable ? claims.map(claim => normalize(claim.text)) : [];

  function synthetic(claim) {
    // 与 render_answer 同源，不能用公司简称或金额推断数据性质。
    return claim.answer?.evidence.data_source?.startsWith("fixture:");
  }
  function select(index, button, focus) {
    // 等待剪贴板权限时，用户可能已经筛选或切到另一条声明。
    copySequence++;
    $("action").textContent = "";
    for (const el of list.children) el.setAttribute("aria-pressed", String(el === button));
    const claim = claims[index];
    $("verdict").replaceChildren("第 " + (index + 1) + " 条", badge(claim.verdict));
    if (synthetic(claim)) $("verdict").append(node("small", "合成样例"));
    $("claim").textContent = claim.text;
    $("inherited").textContent = claim.inherited || "";
    $("reason").textContent = claim.reason;
    $("evidence").textContent = evidence[index] || "";
    const label = "第 " + (index + 1) + " 条证据";
    copyEvidence.textContent = "复制" + label;
    copyEvidence.onclick = () => copy($("evidence"), label);
    evidenceBar.hidden = $("evidence").hidden = !evidence[index];
    $("evidence").scrollTop = 0;
    if (focus) {
      $("detail").focus({preventScroll: true});
      $("detail").scrollIntoView({block: "nearest"});
    }
  }

  function renderRows(indices) {
    list.replaceChildren();
    list.parentElement.hidden = !indices.length;
    if (!indices.length) {
      copySequence++;
      copyEvidence.onclick = null;
      for (const id of ["action", "verdict", "claim", "inherited", "reason", "evidence"]) $(id).replaceChildren();
      return;
    }
    // 沿用短报告的优先级，只在当前页里挑第一条需要复核的声明。
    const priority = Object.keys(verdicts).find(k => indices.some(i => claims[i].verdict === k));
    const first = indices.find(i => claims[i].verdict === priority);
    for (const index of indices) {
      const claim = claims[index];
      const button = node("button", "");
      button.setAttribute("aria-controls", "detail");
      button.setAttribute("aria-pressed", "false");
      button.append(node("small", String(index + 1).padStart(2, "0")), badge(claim.verdict));
      if (synthetic(claim)) button.append(node("small", "合成样例"));
      button.append(node("span", claim.text, "snippet"));
      button.onclick = () => select(index, button, true);
      list.append(button);
      if (index === first) select(index, button, false);
    }
    const selected = list.querySelector('[aria-pressed="true"]');
    list.scrollTop = Math.max(0, selected.offsetTop + selected.offsetHeight - list.clientHeight);
  }

  function filter(kind) {
    current = kind;
    const keyword = normalize(search.value);
    clear.disabled = !search.value;
    const indices = [];
    const counts = {ALL: 0};
    claims.forEach((claim, index) => {
      if (keyword && !texts[index].includes(keyword)) return;
      counts.ALL++;
      counts[claim.verdict] = (counts[claim.verdict] || 0) + 1;
      if (kind === "ALL" || claim.verdict === kind) indices.push(index);
    });
    for (const el of filters.children) {
      const key = el.dataset.filter;
      const count = counts[key] || 0;
      el.setAttribute("aria-pressed", String(key === kind));
      el.textContent = (verdicts[key] || "全部") + " " + count;
      el.disabled = key !== "ALL" && !count;
    }
    $("matches").textContent = !keyword ? "" : !indices.length
      ? "没有符合当前条件的声明，请更换关键词或判定。"
      : "匹配原文 " + counts.ALL + " 条，当前筛选 " + indices.length + " 条";
    const pager = $("pager");
    const pages = Math.ceil(indices.length / pageSize);
    pager.replaceChildren();
    pager.hidden = pages <= 1;
    if (pager.hidden) return renderRows(indices);

    const range = node("span", "");
    range.setAttribute("role", "status");
    const controls = node("div", "", "group");
    const previous = node("button", "上一页");
    const next = node("button", "下一页");
    const jump = node("select", "");
    jump.setAttribute("aria-label", "选择声明页码");
    for (let i = 1; i <= pages; i++) jump.add(new Option("第 " + i + " 页", i));
    controls.append(previous, jump, next);
    pager.append(range, controls);

    function go(page) {
      const start = (page - 1) * pageSize;
      const visible = indices.slice(start, start + pageSize);
      jump.value = page;
      // 按键翻到首尾页时，按钮即将禁用。焦点留在页码选择框。
      if (page === 1 && document.activeElement === previous ||
          page === pages && document.activeElement === next) jump.focus({preventScroll: true});
      previous.disabled = page === 1;
      next.disabled = page === pages;
      range.textContent = `当前显示 ${start + 1}–${start + visible.length} / ${indices.length} 条`;
      renderRows(visible);
    }
    previous.onclick = () => go(Number(jump.value) - 1);
    next.onclick = () => go(Number(jump.value) + 1);
    jump.onchange = () => go(Number(jump.value));
    go(1);
  }

  $("lookup").hidden = !searchable;
  if (searchable) {
    search.oninput = () => filter(current);
    clear.onclick = () => {
      search.value = "";
      filter(current);
      search.focus();
    };
    search.onkeydown = event => {
      if (!event.isComposing && event.key === "Escape") {
        event.preventDefault();
        clear.click();
      }
    };
  }
  filters.replaceChildren();
  for (const kind of ["ALL", ...Object.keys(verdicts)]) {
    const button = node("button", "");
    button.dataset.filter = button.dataset.kind = kind;
    button.onclick = () => filter(kind);
    filters.append(button);
  }
  filter("ALL");
}

async function showResult(item, input, signal) {
  if (!validReport(item, input)) throw new Error("核查报告不完整或与提交内容不符，请重新核查。");
  const question = item.report.read_as === "QUESTION";
  const checked = (question || aligned(item)) && await questionDigestsMatch(item.report, signal);
  signal.throwIfAborted();
  if (question && checked === null) throw new Error("无法核对提问指纹，请在支持 Web Crypto 的 HTTPS 或本机页面重试。");
  if (question && !checked) throw new Error("收到的提问指纹与题面不符，请重新核查。");
  const indexed = !question && checked;
  $("page").textContent = item.page;
  $("download").onclick = () => downloadReport(item.page);
  $("model").hidden = !item.model_note;
  $("model").textContent = item.model_note || "";
  $("result-title").textContent = "核查结果";
  $("result-title").append(node("small", question ? "单项提问" : "待核声明 · " + item.report.claims.length + " 条"));
  if (item.report.answer?.evidence.data_source?.startsWith("fixture:")) {
    $("result-title").append(node("small", "合成样例 · 虚构公司与数值"));
  }
  $("review").hidden = !indexed;
  $("full").open = !indexed;
  $("result").hidden = false;
  if (indexed) review(item.report, item.evidence);
  statusLine("");
  if (!question && !indexed) $("action").textContent = "无法确认逐条证据与声明的对应关系，请查看完整报告原文。";
  $("result").focus({preventScroll: true});
  $("result").scrollIntoView({block: "start"});
}

// 仅进度可即时显示。服务端每行以 LF 结束，收到 EOF 后才能确认结果唯一且完整。
async function readReport(response, signal) {
  const invalid = new Error("未收到完整的核查报告，请重试。");
  const type = response.headers.get("Content-Type")?.split(";", 1)[0].trim().toLowerCase();
  if (response.status !== 200 || type !== "application/x-ndjson" || !response.body) {
    if (response.body) void response.body.cancel().catch(() => {});
    throw invalid;
  }
  const reader = response.body
    .pipeThrough(new TextDecoderStream("utf-8", {fatal: true}), {signal})
    .getReader();
  let rest = "";
  let result;
  try {
    while (true) {
      const {done, value} = await reader.read();
      signal.throwIfAborted();
      if (done) break;
      const lines = value.split("\n");
      lines[0] = rest + lines[0];
      rest = lines.pop();
      for (const line of lines) {
        if (result) throw invalid;
        const item = JSON.parse(line);
        if (!item || typeof item !== "object" || Array.isArray(item)) throw invalid;
        if ("progress" in item) {
          if (Object.keys(item).length !== 1 || !present(item.progress)) throw invalid;
          statusLine(item.progress);
        } else {
          result = item;
        }
      }
    }
    if (rest || !result) throw invalid;
    return result;
  } catch {
    void reader.cancel().catch(() => {});
    throw invalid;
  } finally {
    reader.releaseLock();
  }
}

$("query").onsubmit = async event => {
  event.preventDefault();
  if ($("submit").disabled) return;
  clearResult();
  const controller = new AbortController();
  pending = controller;
  const {signal} = controller;
  const timer = setTimeout(() => controller.abort(), 30_000);
  const input = $("text").value;
  updateCount();
  statusLine("正在提交…");
  try {
    const response = await request("/verify/stream", JSON.stringify({text: input}), signal);
    const item = await readReport(response, signal);
    await showResult(item, input, signal);
  } catch (error) {
    if (pending !== controller) return;
    if (signal.aborted) statusLine("核查服务响应超时，请重试。", true);
    else failure(error);
  } finally {
    clearTimeout(timer);
    // 编辑后可以立即重新提交。旧请求清理时不碰新请求的状态。
    if (pending === controller) {
      pending = null;
      updateCount();
    }
  }
};

function downloadReport(page) {
  copySequence++;
  $("action").textContent = "";
  try {
    const link = document.createElement("a");
    // Blob 会把未配对的代理码元静默替换为 U+FFFD，不能按原文交付。
    if (!("download" in link) || typeof URL.revokeObjectURL !== "function" || /[\ud800-\udfff]/u.test(page)) {
      throw new Error();
    }
    const url = URL.createObjectURL(new Blob([page], {type: "text/plain;charset=utf-8"}));
    try {
      link.download = "finaudit-report.txt";
      link.href = url;
      document.body.append(link);
      link.click();
    } finally {
      // 浏览器可能异步打开文件。点击后不推断用户已确认保存。
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      link.remove();
    }
  } catch {
    $("action").textContent = "无法启动下载，请复制完整报告。";
  }
}

async function copy(el, label, status = $("action")) {
  const operation = ++copySequence;
  try {
    await navigator.clipboard.writeText(el.value ?? el.textContent);
    if (operation !== copySequence) return;
    status.textContent = "已复制" + label + "。";
  } catch {
    if (operation !== copySequence) return;
    if (el === $("url")) el.select();
    else {
      if (el === $("page")) $("full").open = true;
      window.getSelection().selectAllChildren(el);
    }
    status.textContent = "无法自动复制。已选中原文，请手动复制。";
  }
}

$("copy").onclick = () => copy($("page"), "完整报告");
$("copyLink").onclick = () => copy($("url"), "复算链接");
$("share").onclick = () => {
  copySequence++;
  const text = $("text").value;
  const bytes = replaySize(text);
  const url = new URL("/", location.origin);
  try {
    if (!bytes) throw new Error();
    url.hash = "bytes=" + bytes + "&text=" + encodeURIComponent(text);
  } catch {
    $("link").hidden = true;
    $("url").value = "";
    $("action").textContent = "原文包含无法写入复算链接的内容。";
    return;
  }
  $("url").value = url.href;
  $("link").hidden = false;
  $("action").textContent = "";
  $("url").select();
};
$("text").oninput = clearResult;
$("text").onkeydown = event => {
  if (!event.isComposing && (event.ctrlKey || event.metaKey) && event.key === "Enter") {
    event.preventDefault();
    $("query").requestSubmit();
  }
};
$("edit").onclick = () => $("text").focus();
$("back").onclick = () => $("claims").querySelector('[aria-pressed="true"]').focus();
$("help").onclick = () => $("guide").showModal();
for (const button of document.querySelectorAll("#clear, .tiles button")) {
  button.onclick = () => {
    $("text").value = button.querySelector("span")?.textContent || "";
    clearResult();
    $("text").focus();
  };
}
window.addEventListener("hashchange", takeFragment);
// 清空片段后，前后两个历史项可能都是 /。此时只有 popstate。
window.addEventListener("popstate", () => {
  if (location.hash) return;
  replayHash = "";
  $("text").value = "";
  if ($("query").hidden) return;
  clearResult();
});
$("auth").addEventListener("submit", coverage);
$("retry").onclick = coverage;
takeFragment();
coverage();
