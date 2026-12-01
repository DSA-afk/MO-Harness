import { $, clock, el, label } from "./dom.js";
import { openFile, setView } from "./files.js";
import { renderMarkdown } from "./markdown.js";
import { setWorkspace } from "./navigation.js";
import { conversation } from "./session-state.js";

const outputs = new Map();     // 按标签 ID 保存结果卡片列表，最新结果排在前面

/* ---------------- 结果记录：每个结束的轮次留下结果卡片 ---------------- */
// 每轮整理提示词、工具数、错误数、写入文件和回答正文；每个标签最多保存 30 张结果卡片。
function recordOutput(e) {
  // 页面接入前已经开始的轮次没有对应 TurnStarted，使用历史中最后一条用户输入。
  if (!conversation.turn) {
    const asked = [...document.querySelectorAll("#log .u")].pop();
    const prompt = asked?.textContent || (asked?.querySelector(".message-images") ? "图片对话" : "");
    conversation.turn = { prompt, tools: null, errors: 0, files: new Set() };
  }
  const text = (e.text || "").trim();
  const first = (text.split(/\n/).find((l) => l.trim()) || "").replace(/^[#*\s]+|\*+$/g, "").replace(/`/g, "");
  const tag = e.reason === "done" ? (conversation.turn.errors ? "kill" : "pass") : "kill";
  const card = { tab: conversation.id, time: clock("Europe/Oslo"), prompt: conversation.turn.prompt, verdict: first || `本轮结束：${label(e.reason)}`,
    tag, label: e.reason === "done" ? (conversation.turn.errors ? "已完成，存在错误" : "已完成") : label(e.reason),
    tools: conversation.turn.tools, errors: conversation.turn.errors, files: [...conversation.turn.files], text };
  const list = outputs.get(conversation.id) || []; list.unshift(card); outputs.set(conversation.id, list.slice(0, 30));
  drawOutputs(); conversation.turn = null;
  const n = $("vresult").querySelector(".n") || $("vresult").appendChild(el("span", "n"));
  n.textContent = String(list.length);
}
// 结果按当前标签取出；点击或 Enter 打开对应卡片，空列表显示提示。
function drawOutputs() {
  const list = outputs.get(conversation.id) || [], ul = $("outputs"); ul.replaceChildren();
  list.forEach((o) => {
    const li = el("li", "click"); li.tabIndex = 0; li.setAttribute("role", "button");
    li.append(el("span", `vt verdict-tag ${o.tag}`, o.tag === "pass" ? "完成" : o.errors ? "异常" : "停止"), el("span", null, o.verdict), el("small", null, o.time));
    li.onclick = () => openOutput(o); li.onkeydown = (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); openOutput(o); } };
    ul.append(li);
  });
  if (!list.length) ul.append(el("li", "empty", "暂无结果"));
  $("outcount").textContent = `${list.length} 项结果`;
}
// 卡片字段和文件按钮从结果对象生成；打开文件仍走服务端请求，完整正文使用安全 Markdown。
function openOutput(o) {
  const box = $("result"); box.replaceChildren();
  const kicker = el("div", "kicker"); kicker.append(el("span", `verdict-tag ${o.tag}`, o.label), el("span", null, `${o.time} 奥斯陆时间`));
  const ul = el("ul");
  const row = (k, v) => { const li = el("li"); li.append(el("b", null, k), el("span", null, v)); ul.append(li); };
  row("任务", o.prompt.length > 160 ? o.prompt.slice(0, 160) + "…" : o.prompt);
  row("工具调用", o.tools === null ? "未统计：任务在页面连接前已开始" : `${o.tools}${o.errors ? `，失败 ${o.errors} 次` : ""}`);
  row("文件", o.files.length ? `已写入 ${o.files.length} 个` : "未写入文件");
  const files = el("div", "files");
  o.files.forEach((p) => { const b = el("button", null, p); b.type = "button"; b.onclick = () => openFile(p); files.append(b); });
  box.append(el("h3", null, o.verdict), kicker, ul);
  if (o.files.length) box.append(files);
  if (o.text && o.text.replace(/`/g, "").trim() !== o.verdict) { const full = el("div", "full"); renderMarkdown(full, o.text); box.append(full); }
  setView("result");
  setWorkspace("files");
}

export {
  drawOutputs, openOutput, outputs, recordOutput,
};
