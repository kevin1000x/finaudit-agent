"use strict";

const $ = id => document.getElementById(id);
const verdicts = {
  INCONSISTENT: "不一致", AMBIGUOUS_BASIS: "口径未声明",
  NOT_COVERED: "核不了", NOT_CHECKABLE: "不是可核声明", CONSISTENT: "一致",
};
let maxBytes;
let catalog;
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
  copySequence++;
  copyEvidence.onclick = null;
  evidenceBar.hidden = true;
  $("link").hidden = $("result").hidden = true;
  $("url").value = "";
  for (const id of ["page", "filters", "claims", "action", "evidence", "reason", "claim", "inherited", "model"]) {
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

// 复算链接只预填。即使配置了模型，也必须由用户主动提交。
function prefill() {
  if ($("query").hidden) return;
  const shared = new URLSearchParams(location.hash.slice(1)).get("text");
  if (shared === null) return;
  history.replaceState(null, "", "/");
  $("text").value = shared;
  clearResult();
  if (!$("submit").disabled) statusLine("已从链接填入原文。请检查后再提交复算。");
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
  if (response.status === 401) {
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

// 目录仅供选择问法。绝不在打开、搜索或关闭对话框时提交用户输入。
function renderMetrics(entries) {
  const list = $("metrics");
  const term = $("find").value.trim().toLowerCase();
  list.replaceChildren();
  for (const {name, id, aliases, version} of entries) {
    if (![name, id, ...aliases].some(s => s.toLowerCase().includes(term))) continue;
    const button = node("button", "");
    button.append(node("strong", name), node("small", "v" + version));
    const other = aliases.filter(alias => alias !== name);
    if (other.length) button.append(node("span", other.join(" · ")));
    button.onclick = () => {
      $("picker").close();
      $("text").value = $("company").value + name + "是多少？";
      clearResult();
      $("text").focus();
    };
    list.append(button);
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

// 同一公司年度同一指标的执行指纹可以相同，还要核对题面和附录中的提问指纹。
function matchesAnswer(answer, asked, page) {
  function matches(label, value) {
    if (typeof value !== "string" || !/^[0-9a-f]{64}$/.test(value)) return false;
    const heading = "\n      " + label + "\n      ↳ ";
    const at = page.indexOf(heading);
    return at >= 0 && at === page.lastIndexOf(heading) && page.startsWith(value + "\n", at + heading.length);
  }
  return (answer.question === asked || answer.question === asked.replace(/[ \n]+/g, " ")) &&
    matches("这次提问的指纹", answer.question_sha256) &&
    matches("这次执行的指纹", answer.evidence.execution_hash);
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

  function filter(kind) {
    for (const el of filters.children) el.setAttribute("aria-pressed", String(el.dataset.filter === kind));
    list.replaceChildren();
    const priority = kind === "ALL" ? Object.keys(verdicts).find(k => report.counts[k]) : kind;
    const first = claims.findIndex(claim => claim.verdict === priority);
    claims.forEach((claim, index) => {
      if (kind !== "ALL" && claim.verdict !== kind) return;
      const button = node("button", "");
      button.setAttribute("aria-controls", "detail");
      button.setAttribute("aria-pressed", "false");
      button.append(node("small", String(index + 1).padStart(2, "0")), badge(claim.verdict));
      if (synthetic(claim)) button.append(node("small", "合成样例"));
      button.append(node("span", claim.text, "snippet"));
      button.onclick = () => select(index, button, true);
      list.append(button);
      if (index === first) select(index, button, false);
    });
    const selected = list.querySelector('[aria-pressed="true"]');
    list.scrollTop = Math.max(0, selected.offsetTop + selected.offsetHeight - list.clientHeight);
  }

  filters.replaceChildren();
  for (const [kind, title] of Object.entries({ALL: "全部", ...verdicts})) {
    const count = kind === "ALL" ? claims.length : report.counts[kind];
    const button = node("button", title + " " + count);
    button.disabled = !count;
    button.dataset.filter = button.dataset.kind = kind;
    button.onclick = () => filter(kind);
    filters.append(button);
  }
  filter("ALL");
}

function showResult(item, input) {
  if (!validReport(item, input)) throw new Error("核查报告不完整或与提交内容不符，请重新核查。");
  const question = item.report.read_as === "QUESTION";
  const indexed = !question && aligned(item);
  $("page").textContent = item.page;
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

$("query").onsubmit = async event => {
  event.preventDefault();
  if ($("submit").disabled) return;
  clearResult();
  pending = new AbortController();
  const {signal} = pending;
  const input = $("text").value;
  updateCount();
  statusLine("正在提交…");
  try {
    const response = await request("/verify/stream", JSON.stringify({text: input}), signal);
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    let rest = "";
    while (!signal.aborted) {
      const {done, value} = await reader.read();
      if (signal.aborted) return;
      if (done) throw new Error("连接中断，没有收到完整证据页。");
      const lines = (rest + value).split("\n");
      rest = lines.pop();
      for (const line of lines) {
        const item = JSON.parse(line);
        if (item.progress) statusLine(item.progress);
        if (typeof item.page === "string") return showResult(item, input);
      }
    }
  } catch (error) {
    if (!signal.aborted) failure(error);
  } finally {
    pending = null;
    updateCount();
  }
};

async function copy(el, label) {
  const operation = ++copySequence;
  try {
    await navigator.clipboard.writeText(el.value ?? el.textContent);
    if (operation !== copySequence) return;
    $("action").textContent = "已复制" + label + "。";
  } catch {
    if (operation !== copySequence) return;
    if (el === $("url")) el.select();
    else {
      if (el === $("page")) $("full").open = true;
      window.getSelection().selectAllChildren(el);
    }
    $("action").textContent = "无法自动复制。已选中原文，请手动复制。";
  }
}

$("copy").onclick = () => copy($("page"), "完整报告");
$("copyLink").onclick = () => copy($("url"), "复算链接");
$("share").onclick = () => {
  copySequence++;
  const url = new URL("/", location.origin);
  url.hash = new URLSearchParams({text: $("text").value});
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
window.addEventListener("hashchange", prefill);
$("auth").addEventListener("submit", coverage);
$("retry").onclick = coverage;
coverage();
