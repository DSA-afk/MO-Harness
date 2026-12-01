import { token } from "./access.js";
import { renderMessageImages } from "./chat-images.js";
import { $, el, outlineIcon } from "./dom.js";
import { renderMarkdown } from "./markdown.js";
import { jumpToMessage } from "./message-index.js";
import { conversation } from "./session-state.js";
import { settleToolActivity } from "./tools.js";

// 用户接近日志底部时才自动跟随新增内容，阈值保留为 80px。

const mainChat = { log: $("log"), current: null, reasoning: null, tools: new Map() };

function atBottom(view = mainChat) { const l = view.log; return l.scrollHeight - l.scrollTop - l.clientHeight < 80; }
function add(node, view = mainChat) { const stick = atBottom(view); view.log.append(node); if (stick) view.log.scrollTop = view.log.scrollHeight; return node; }

// Notice 不在服务端消息历史内；只在当前浏览器标签保存已收到的错误，供 State 重建显示。
const chatErrorKey = "mo-harness-chat-errors:" + token;
let chatErrors = new Map();
try { chatErrors = new Map(JSON.parse(sessionStorage.getItem(chatErrorKey) || "[]")); } catch (_) {}
function persistChatErrors() {
  try { sessionStorage.setItem(chatErrorKey, JSON.stringify([...chatErrors])); } catch (_) { /* 存储不可用时仍保留内存中的错误。 */ }
}
function chatErrorAnchor() {
  // 完整提问前缀区分重复提问；恢复或压缩后无法匹配时，不把旧错误贴到其他轮次。
  return JSON.stringify([conversation.snapshot?.session_id, ...Array.from($("log").querySelectorAll(":scope > .u"), node => node.textContent)]);
}
function restoreChatErrors() {
  const anchor = chatErrorAnchor(), saved = chatErrors.get(conversation.id);
  if (!Array.isArray(saved)) return;
  saved.filter(item => item.anchor === anchor).forEach(item => {
    note("error", item.text, mainChat, false);
    if (item.ended) note("warn", "本轮结束：出错", mainChat, false);
  });
}

function commandOutput(e) {
  settleReplyInk();
  mainChat.current = null;
  // 只收敛短设置回执，保留原命令/结果原文；错误直接显示，长输出沿用原展示。
  if (!/^\/(model|mode)\s+\S/.test(e.command) || String(e.text).length > 300 || String(e.text).split("\n").length > 3) {
    add(el("pre", "cmdout", `${e.command}\n${e.text}`)); return;
  }
  const problem = /失败|错误|无效|未知|不存在|不可用|error|invalid/i.test(e.text);
  const row = el("details", "setting-receipt" + (problem ? " problem" : "")), summary = el("summary");
  summary.append(outlineIcon(problem ? "M12 5v9M12 18v1" : "m5 12 4 4L19 6"), el("span", null, e.text)); row.append(summary, el("pre", "cmdout", `${e.command}\n${e.text}`)); add(row);
}

// 新用户消息打断当前助手文本和推理块，后续增量创建新的容器。
function userMessage(text, view = mainChat, timing = null, images = []) {
  finishChatTask(view);
  view.current = null; view.reasoning = null; view.task = null; view.toolBatch = null;
  view.timing = makeReplyTiming(timing);
  // 同一条提问的文字与图片共用消息节点，回复回跳仍指向这个问题。
  const question = el("div", "u", text);
  renderMessageImages(question, images);
  add(question, view);
  ensureChatTask(view).question = question;
}
// 一个用户任务有独立的思考入口与时钟；注释节点固定任务开头，不占据可见布局。
function ensureChatTask(view) {
  if (!view.task) view.task = { anchor:add(document.createComment("任务开始"), view), reasoning:null, lastReply:null, finalReply:null, timing:view.timing || null, ended:false };
  return view.task;
}
// 结束快照后若仍有正文／工具到达，撤下旧结束行，直到真正结束时再显示一次。
function continueChatTask(view) {
  const task = ensureChatTask(view);
  if (task.ended) {
    task.ended = false; task.finalReply = null;
    if (task.reasoning) task.reasoning.open = true;
    task.endNode?.remove(); task.endNode = null;
    if (task.lastReply) renderReplyTiming(task.lastReply);
  }
  return task;
}
function finishChatTask(view) {
  const task = view.task; if (!task) return;
  settleReplyInk(view);
  settleToolActivity(view, task.timing?.reason === "cancelled" ? "已停止" : "已结束", task);
  if (!task.ended) {
    task.ended = true;
    // 整轮结束才收起思考；只在结束转换时执行，用户事后展开查看不会被重复刷新关上。
    if (task.reasoning) task.reasoning.open = false;
    // 后面还有工具或结束提示时，前面的正文不是最终回复，不能在它下面插入计时空行。
    task.finalReply = task.lastReply === view.log.lastElementChild ? task.lastReply : null;
  }
  view.toolBatch = null;
  if (task.lastReply) renderReplyTiming(task.lastReply);
  // 没有最终正文时将已知总用时放在任务末尾；未知、生成中及断线记录不补计。
  if (!task.finalReply && task.timing && !task.timing.running && !task.timing.disconnected) {
    if (!task.endNode) task.endNode = add(el("div", "task-end"), view);
    task.endNode.textContent = taskTimeLabel(task.timing);
  }
}

// 工具、审批、出错或收尾后结束正文提示，下一次真实增量才恢复。
function settleReplyInk(view = mainChat) {
  view.task?.lastReply?.classList.remove("reply-receiving");
}

// 累积原始正文后重新渲染安全 Markdown，用户原本位于底部时才滚动跟随。
function assistantText(text, view = mainChat, live = false) {
  if (!text) return;
  const task = continueChatTask(view); view.toolBatch = null;
  if (!view.current) {
    const row = el("div", "a"), body = el("div", "assistant-body"), actions = el("div", "reply-actions");
    const copy = el("button", "reply-copy"); copy.type = "button"; copy.setAttribute("aria-label", "复制回复"); copy.title = "复制回复";
    const icon = outlineIcon("M9 8h11v13H9zM5 16H3V3h12v2"); copy.append(icon);
    const feedback = el("span", "reply-copy-feedback"); feedback.setAttribute("role", "status"); copy.append(feedback);
    copy.onclick = async () => {
      // 复制该段回复的原始 Markdown，不包含思考、工具、耗时或按钮文字。
      try { await navigator.clipboard.writeText(row.dataset.raw); feedback.textContent = "已复制"; }
      catch (_) {
        const range = document.createRange(); range.selectNodeContents(body);
        const selection = window.getSelection(); selection.removeAllRanges(); selection.addRange(range);
        feedback.textContent = "已选中，请手动复制";
      }
      row.classList.add("copy-feedback"); clearTimeout(row.copyFeedbackTimer);
      row.copyFeedbackTimer = setTimeout(() => { feedback.textContent = ""; row.classList.remove("copy-feedback"); }, 2200);
    };
    actions.append(copy);
    if (view === mainChat && task.question) {
      const origin = el("button", "reply-copy reply-origin"); origin.type = "button";
      origin.setAttribute("aria-label", "返回本轮提问"); origin.title = "返回本轮提问";
      origin.append(outlineIcon("m9 6-5 5 5 5M4 11h12a4 4 0 0 1 4 4v3"));
      origin.onclick = () => jumpToMessage(task.question, true);
      actions.append(origin); row.classList.add("has-origin");
    }
    if (live) {
      const ink = outlineIcon("M9 8V6a3 3 0 0 1 6 0v2M7 8h10l-1 10H8zM7 19h10m-5-8v4");
      ink.classList.add("reply-ink"); row.append(ink);
    }
    row.append(body, actions);
    const previous = task.lastReply; task.lastReply = row; row.taskRecord = task;
    if (previous) renderReplyTiming(previous);
    view.current = add(row, view); view.current.dataset.raw = "";
  }
  view.current.dataset.raw += text;
  if (live) view.current.classList.add("reply-receiving");
  const stick = atBottom(view), scrollTop = view.log.scrollTop;
  renderMarkdown(view.current.querySelector(".assistant-body"), view.current.dataset.raw); renderReplyTiming(view.current);
  // 原本在底部才跟随新内容；手动阅读上文时保留位置，主／子会话使用相同规则。
  view.log.scrollTop = stick ? view.log.scrollHeight : scrollTop;
}
// 只使用服务端的整轮时钟；不把每段正文或每个工具当成独立任务。
function makeReplyTiming(data) {
  return data && Number.isFinite(data.elapsed_ms) ? {...data, disconnected:false, receivedAt:performance.now()} : null;
}
function updateReplyTiming(view, data) {
  const next = makeReplyTiming(data); if (!next) return;
  if (view.timing) Object.assign(view.timing, next); else view.timing = next;
  if (view.task) {
    view.task.timing = view.timing;
    if (next.running) continueChatTask(view);
    if (view.task.ended) finishChatTask(view);
    else if (view.task.lastReply) renderReplyTiming(view.task.lastReply);
  }
}
function elapsedLabel(ms) {
  const seconds = Math.max(0, Math.floor(ms / 1000));
  if (seconds < 60) return `${seconds} 秒`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`;
  return `${Math.floor(seconds / 3600)} 小时 ${Math.floor(seconds % 3600 / 60)} 分`;
}
function renderReplyTiming(row) {
  const task = row.taskRecord, clock = task?.timing;
  const final = !!task?.ended && task.finalReply === row && !clock?.running && !clock?.disconnected;
  row.classList.toggle("task-final", final);
  let target = row.querySelector(".reply-elapsed");
  if (!final || !clock || clock.running || clock.disconnected) { target?.remove(); return; }
  if (!target) { target = el("span", "reply-elapsed"); row.querySelector(".reply-actions").append(target); }
  target.textContent = taskTimeLabel(clock);
  target.title = "本任务从开始处理到最终回复结束，包含思考、工具执行和等待批准";
}
function taskTimeLabel(clock) {
  const prefix = clock.reason === "cancelled" ? "已停止 · 总用时" : clock.reason && clock.reason !== "done" ? "已结束 · 总用时" : "总用时";
  return `${prefix} ${elapsedLabel(clock.elapsed_ms)}`;
}
// 后续推理片段继续汇入任务开头，首次默认展开；尊重用户手动收起，只展示事件提供的内容。
function reasoningText(text, view = mainChat) {
  if (!text) return;
  const task = continueChatTask(view), stick = atBottom(view);
  if (!task.reasoning) {
    task.reasoning = el("details", "think"); task.reasoning.open = true; task.anchor.after(task.reasoning);
    const summary = el("summary"); summary.append(el("span", null, "思考过程"), outlineIcon("m9 6 6 6-6 6"));
    task.reasoning.append(summary, el("pre"));
  }
  const pre = task.reasoning.querySelector("pre");
  if (view.reasoning !== task.reasoning && pre.textContent) pre.textContent += "\n\n";
  view.reasoning = task.reasoning;
  pre.textContent += text;
  pre.scrollTop = pre.scrollHeight;
  if (stick) view.log.scrollTop = view.log.scrollHeight;
}

function note(level, text, view = mainChat, remember = true) {
  settleReplyInk(view);
  view.current = null; view.toolBatch = null;
  if (remember && view === mainChat && level === "error" && $("log").querySelector(".u")) {
    const saved = chatErrors.get(conversation.id) || [];
    saved.push({anchor:chatErrorAnchor(), text:String(text), ended:false});
    chatErrors.set(conversation.id, saved); persistChatErrors();
  }
  // 结束事件仍按原顺序到达，仅把相邻错误反馈合并呈现，原文完整保留。
  const previous = view.log.lastElementChild;
  if (level === "warn" && text === "本轮结束：出错" && previous?.classList.contains("error-notice")) {
    // 结束事件保留在同一条错误的详情内，默认界面不重复宣告失败。
    if (remember && view === mainChat) {
      const saved = chatErrors.get(conversation.id)?.at(-1);
      if (saved?.anchor === chatErrorAnchor()) { saved.ended = true; persistChatErrors(); }
    }
    (previous.querySelector("details") || previous).append(el("p", "error-ended", text)); return;
  }
  if (level !== "error") { add(el("div", "sys " + level, text), view); return; }
  const raw = String(text), accountIssue = /["']code["']\s*:\s*["']Arrearage["']/i.test(raw);
  const card = el("section", "sys error error-notice"), heading = el("div", "error-heading");
  heading.append(outlineIcon("M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18ZM12 8v5m0 3h.01"), el("strong", null, accountIssue ? "模型服务商账户不可用" : "本次请求未完成"));
  const guidance = accountIssue ? "服务商返回了账户欠费错误。请检查该服务商账户状态，或选择其他已配置模型后重试。"
    : raw.length <= 180 && /[\u4e00-\u9fff]/.test(raw) && !/[{}]/.test(raw) ? raw : "请根据下方技术详情检查当前模型配置或连接状态，再决定是否重试。";
  // 默认只显示状态与详情入口；诊断说明、服务端原文均保留在可展开内容中。
  const details = el("details"), summary = el("summary", null, "查看详情");
  details.append(summary, el("p", "error-guidance", guidance), el("pre", null, raw)); card.append(heading, details); add(card, view);
}

export {
  add, assistantText, atBottom, chatErrors, commandOutput, continueChatTask,
  ensureChatTask, finishChatTask, mainChat, makeReplyTiming, note, persistChatErrors,
  reasoningText, renderReplyTiming, restoreChatErrors, updateReplyTiming, userMessage,
  settleReplyInk,
};
