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

function statusLine(message, error = false) {
  $("status").textContent = message;
  $("status").classList.toggle("error", error);
}

function clearResult() {
  pending?.abort();
  copySequence++;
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
    for (const el of list.children) el.setAttribute("aria-pressed", String(el === button));
    const claim = claims[index];
    $("verdict").replaceChildren("第 " + (index + 1) + " 条", badge(claim.verdict));
    if (synthetic(claim)) $("verdict").append(node("small", "合成样例"));
    $("claim").textContent = claim.text;
    $("inherited").textContent = claim.inherited || "";
    $("reason").textContent = claim.reason;
    $("evidence").textContent = evidence[index] || "";
    $("source").hidden = $("evidence").hidden = !evidence[index];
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

function showResult(item) {
  $("page").textContent = item.page;
  $("model").hidden = !item.model_note;
  $("model").textContent = item.model_note || "";
  $("result").hidden = false;
  const multi = item.report?.claims?.length && Array.isArray(item.evidence);
  $("result-title").textContent = "核查结果";
  if (item.report) $("result-title").append(node("small",
    item.report.read_as === "QUESTION" ? "单项提问" : "待核声明 · " + item.report.claims.length + " 条"));
  $("review").hidden = !multi;
  $("full").open = !multi;
  if (multi) review(item.report, item.evidence);
  statusLine("");
  $("result").focus({preventScroll: true});
  $("result").scrollIntoView({block: "start"});
}

$("query").onsubmit = async event => {
  event.preventDefault();
  if ($("submit").disabled) return;
  clearResult();
  pending = new AbortController();
  const {signal} = pending;
  updateCount();
  statusLine("正在提交…");
  try {
    const response = await request("/verify/stream", JSON.stringify({text: $("text").value}), signal);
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
        if (typeof item.page === "string") return showResult(item);
      }
    }
  } catch (error) {
    if (!signal.aborted) failure(error);
  } finally {
    pending = null;
    updateCount();
  }
};

async function copy(el) {
  const operation = ++copySequence;
  try {
    await navigator.clipboard.writeText(el.value ?? el.textContent);
    if (operation !== copySequence) return;
    $("action").textContent = el === $("url") ? "已复制复算链接。" : "已复制完整报告。";
  } catch {
    if (operation !== copySequence) return;
    if (el === $("url")) el.select();
    else {
      $("full").open = true;
      window.getSelection().selectAllChildren(el);
    }
    $("action").textContent = "无法自动复制。已选中原文，请手动复制。";
  }
}

$("copy").onclick = () => copy($("page"));
$("copyLink").onclick = () => copy($("url"));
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
