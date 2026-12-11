"use strict";

const $ = id => document.getElementById(id);
const statusLine = message => { $("status").textContent = message; };

// 链接只预填。即使模型可用，也要等读者主动提交。
function prefill() {
  const shared = new URLSearchParams(location.hash.slice(1)).get("text");
  if (shared === null) return;
  history.replaceState(null, "", "/");
  clearResult();
  $("text").value = shared;
  statusLine("已从链接填入原文。请检查后再提交复算。");
}
window.addEventListener("hashchange", prefill);

async function request(path, body) {
  const headers = {};
  const key = $("key").value.trim();
  if (key) headers["X-Finaudit-Token"] = key;
  if (body) headers["Content-Type"] = "application/json";
  const response = await fetch(path, {
    method: body ? "POST" : "GET", headers, body,
    credentials: "omit", redirect: "error",
  });
  if (response.status === 401) {
    $("auth").hidden = false;
    $("coverage").hidden = $("query").hidden = true;
    $("key").focus();
  }
  if (!response.ok) throw new Error((await response.json()).detail);
  return response;
}

async function coverage(event) {
  event?.preventDefault();
  try {
    const data = await (await request("/coverage")).json();
    $("real").replaceChildren();
    $("synthetic").replaceChildren();
    for (const row of data.rows) {
      const kind = row.nature === "real" ? "real" : "synthetic";
      const label = document.createElement("span");
      label.textContent = [kind === "real" ? row.short_name : "合成", row.stock_code,
        row.fiscal_year + " 年"].join(" ");
      $(kind).append(label);
    }
    $("notice").textContent = data.notice;
    $("auth").hidden = true;
    $("coverage").hidden = $("query").hidden = false;
    statusLine("");
    prefill();
  } catch (error) {
    statusLine(error.message);
  }
}

$("auth").addEventListener("submit", coverage);
coverage();

function clearResult() {
  $("link").hidden = $("result").hidden = true;
  $("url").value = "";
  statusLine("");
}

$("example").onclick = () => {
  clearResult();
  $("text").value = "贵州茅台 2023 年净利率 50.6%，贵州茅台 2023 年归母净利率 50.6%。";
  $("text").focus();
};
$("text").oninput = clearResult;

$("query").onsubmit = async event => {
  event.preventDefault();
  clearResult();
  const text = $("text").value;
  $("text").readOnly = $("example").disabled = $("submit").disabled = true;
  statusLine("正在提交…");
  try {
    const response = await request("/verify/stream", JSON.stringify({text}));
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    let pending = "";
    while (true) {
      const {done, value} = await reader.read();
      if (done) throw new Error("连接中断，没有收到完整证据页。");
      const lines = (pending + value).split("\n");
      pending = lines.pop();
      for (const line of lines) {
        if (text !== $("text").value) return; // 请求期间打开了另一条复算链接
        const item = JSON.parse(line);
        if (item.progress) statusLine(item.progress);
        if (typeof item.page !== "string") continue;
        $("page").textContent = item.page;
        $("model").hidden = !item.model_note;
        $("model").textContent = item.model_note;
        $("result").hidden = false;
        statusLine("核查结束，请对照下方原始证据。");
        return;
      }
    }
  } catch (error) {
    statusLine(error.message);
  } finally {
    $("text").readOnly = $("example").disabled = $("submit").disabled = false;
  }
};

$("share").onclick = () => {
  const url = new URL("/", location.origin);
  url.hash = new URLSearchParams({text: $("text").value});
  $("url").value = url.href;
  $("link").hidden = false;
  $("url").select();
};
