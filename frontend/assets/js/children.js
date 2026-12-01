import { showApproval } from "./approvals.js";
import {
  add, assistantText, finishChatTask, mainChat, makeReplyTiming, note, reasoningText,
  updateReplyTiming, userMessage,
} from "./chat.js";
import { $, el, label, outlineIcon } from "./dom.js";
import { drawAgents } from "./session-panels.js";
import { agents, approvals, conversation } from "./session-state.js";
import { toolFinished, toolStarted } from "./tools.js";

/* ---------------- 子智能体：以独立聊天视图复用主会话渲染器 ---------------- */
const childRuns = new Map(), childSelection = new Map();
let selectedChild = "";
const childDivider = $("child-divider"), childWorkspace = $("chat-workspace");
let childSplit = .35, childDragId = null;
// 将主面板比例转换成 Grid 权重；只改变当前页面布局，不写入会话或工具状态。
function setChildSplit(fraction = childSplit) {
  // 手柄入场时尚未达到最终宽度，约束始终按目标的 12px 计算。
  const available = childWorkspace.clientWidth - 12;
  if (!childDivider.getClientRects().length || available <= 0) return;
  const min = 300 / available, max = 1 - 340 / available;
  if (min > max) return;
  childSplit = Math.max(min, Math.min(max, fraction));
  childWorkspace.style.setProperty("--main-chat-share", `${childSplit * 100}fr`);
  childWorkspace.style.setProperty("--child-chat-share", `${(1 - childSplit) * 100}fr`);
  childDivider.setAttribute("aria-valuemin", String(Math.round(min * 100)));
  childDivider.setAttribute("aria-valuemax", String(Math.round(max * 100)));
  childDivider.setAttribute("aria-valuenow", String(Math.round(childSplit * 100)));
}
// 释放、取消、关闭面板或切到窄布局都结束拖拽，避免光标和禁止选中文本的样式残留。
function endChildResize() {
  const pointerId = childDragId; childDragId = null;
  document.body.classList.remove("child-resizing");
  if (pointerId !== null && childDivider.hasPointerCapture(pointerId)) childDivider.releasePointerCapture(pointerId);
}
childDivider.addEventListener("pointerdown", (event) => {
  if (event.button !== 0 || !event.isPrimary) return;
  event.preventDefault(); childDragId = event.pointerId;
  childDivider.setPointerCapture(event.pointerId); childDivider.focus({preventScroll:true});
  document.body.classList.add("child-resizing");
});
childDivider.addEventListener("pointermove", (event) => {
  if (childDragId !== event.pointerId) return;
  const bounds = childWorkspace.getBoundingClientRect(), width = childDivider.offsetWidth;
  // 指针对应分隔条中心；扣除手柄列后再计算左右阅读区比例。
  setChildSplit((event.clientX - bounds.left - width / 2) / (bounds.width - width));
});
["pointerup", "pointercancel", "lostpointercapture"].forEach(type => childDivider.addEventListener(type, endChildResize));
childDivider.addEventListener("keydown", (event) => {
  const fraction = ({ArrowLeft:childSplit - .02, ArrowRight:childSplit + .02, Home:0, End:1})[event.key];
  if (fraction === undefined) return;
  event.preventDefault(); setChildSplit(fraction);
});
childDivider.addEventListener("dblclick", () => setChildSplit(.35));
new ResizeObserver(() => {
  if (!childDivider.getClientRects().length) endChildResize();
  else setChildSplit();
}).observe(childWorkspace);
const agentIcon = "M12 3v4M5 7h14v13H5zM8 12h2m4 0h2M9 16h6";
function childStatus(run) {
  if (approvals.some(a => a.agent_run_id === run.run_id)) return "等待确认";
  return ({working:"正在工作",done:"已完成",cancelled:"已停止",error:"执行失败"})[run.status] || label(run.status);
}
function syncChildBadge(run) {
  if (!run.badge) return;
  const status = childStatus(run), selected = selectedChild === run.run_id;
  run.badge.querySelector("span").textContent = status;
  run.badge.setAttribute("aria-expanded", String(selected));
  run.badge.setAttribute("aria-label", `${run.agent}，${status}，查看子会话`);
  // 窄窗口会收起主日志，打开的子会话仍在自己的标题中显示同一状态。
  const heading = $("child-status");
  if (selected && heading.textContent !== status) heading.textContent = status;
}
function registerChild(data) {
  if (!data.run_id) return;
  const run = { ...data, status: data.status || "working", events: [...(data.events || [])], rendered: 0 };
  const log = el("div", "log"); log.setAttribute("role", "log"); log.setAttribute("aria-label", "子智能体对话记录"); log.setAttribute("aria-live", "polite");
  run.view = { log, current:null, reasoning:null, tools:new Map(), timing:makeReplyTiming(data.reply_timing) };
  const badge = el("button", "agent-link"); badge.type = "button"; badge.setAttribute("aria-controls", "child-chat");
  const chevron = outlineIcon("m9 6 6 6-6 6"); chevron.classList.add("agent-chevron");
  badge.append(outlineIcon(agentIcon), el("strong", null, run.agent), el("span"), chevron);
  badge.onclick = (event) => selectedChild === run.run_id ? closeChild() : openChild(run.run_id, event.detail === 0);
  run.badge = badge; childRuns.set(run.run_id, run);
  // 保留原 Task 工具节点与结果数据，用名字入口替代重复的 Task 摘要。
  const task = mainChat.tools.get(run.tool_use_id);
  if (task) { task.card.hidden = true; task.card.after(badge); }
  else add(badge);
  mainChat.current = null; mainChat.reasoning = null; mainChat.toolBatch = null; syncChildBadge(run);
  agents.set(run.run_id, { state: run.status === "working" ? "working" : "done", note: run.agent }); drawAgents();
}
function renderChildEvent(run, e) {
  const view = run.view;
  if (e.type === "TextDelta") { view.reasoning = null; assistantText(e.text, view); }
  else if (e.type === "ReasoningDelta") reasoningText(e.text, view);
  else if (e.type === "ToolStarted") toolStarted(e.tool_use_id, e.name, e.input, false, view);
  else if (e.type === "ToolFinished") toolFinished(e.tool_use_id, e.content, e.is_error, false, view);
  else if (e.type === "Notice") note(e.level, e.text, view);
  else if (e.type === "HookBlocked") note("block", `[${e.event} Hook 已拦截] ${e.reason}`, view);
  else if (e.type === "TurnEnded") {
    view.current = null; view.reasoning = null;
    if (e.reason !== "done") note("warn", e.reason === "cancelled" ? "已停止" : "本轮结束：" + label(e.reason), view);
  }
  // TurnStarted 的 prompt 已由首条任务气泡展示，不重复追加。
}
function flushChild(run) {
  if (!run.seeded) { userMessage(run.prompt, run.view, run.view.timing); run.seeded = true; }
  run.view.log.querySelector(".response-status")?.remove();
  while (run.rendered < run.events.length) renderChildEvent(run, run.events[run.rendered++]);
  if (run.status !== "working") finishChatTask(run.view);
  if (run.status === "working" && !approvals.some(a => a.agent_run_id === run.run_id)) {
    const status = el("div", "response-status"); status.setAttribute("role", "status");
    const spinner = el("span", "response-spinner"); spinner.setAttribute("aria-hidden", "true");
    const last = run.events.at(-1);
    status.append(spinner, el("span", null, last?.type === "ToolStarted" ? "正在执行工具" : "等待响应")); add(status, run.view);
  }
}
function openChild(id, focus = false) {
  const run = childRuns.get(id); if (!run) return;
  selectedChild = id; childSelection.set(conversation.id, id);
  const oldLog = $("child-log"); oldLog.removeAttribute("id"); run.view.log.id = "child-log"; oldLog.replaceWith(run.view.log);
  $("child-name").textContent = run.agent; $("child-model").textContent = run.model;
  $("child-chat").hidden = false; $("child-chat").inert = false; $("chat-workspace").classList.add("has-child");
  setChildSplit();
  flushChild(run); childRuns.forEach(syncChildBadge); showApproval();
  // 键盘进入时提供返回焦点；鼠标或审批到达时不抢焦点，也不强行显示关闭按钮焦点框。
  if (focus) $("close-child").focus({preventScroll:true});
}
function closeChild(restoreFocus = true) {
  endChildResize();
  const run = childRuns.get(selectedChild); selectedChild = ""; childSelection.delete(conversation.id);
  $("child-chat").hidden = true; $("child-chat").inert = true; $("chat-workspace").classList.remove("has-child");
  childRuns.forEach(syncChildBadge); showApproval();
  if (restoreFocus) run?.badge.focus({preventScroll:true});
}
$("close-child").onclick = () => closeChild();
function childEvent(e) {
  const run = childRuns.get(e.run_id); if (!run) return;
  if (e.type === "SubagentEvent") run.events.push(e.event);
  else { run.status = e.reason; run.tool_calls = e.tool_calls; updateReplyTiming(run.view, e.reply_timing); agents.set(run.run_id, {state:"done",note:run.agent}); drawAgents(); }
  syncChildBadge(run);
  if (selectedChild === run.run_id) flushChild(run);
}
// 切换会话或恢复快照前，结束拖动并清空当前展示，保留各会话的选择记录。
function resetChildView() {
  endChildResize();
  selectedChild = ""; childRuns.clear();
  $("child-chat").hidden = true; $("child-chat").inert = true; $("chat-workspace").classList.remove("has-child");
}

function restoreChildren(s) {
  const wanted = childSelection.get(conversation.id);
  resetChildView();
  (s.subagents || []).forEach(registerChild);
  if (wanted && childRuns.has(wanted)) openChild(wanted);
}

export {
  childEvent, childRuns, closeChild, resetChildView, flushChild, openChild,
  registerChild, restoreChildren, selectedChild, syncChildBadge,
};
