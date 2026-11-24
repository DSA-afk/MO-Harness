import { mainChat } from "./chat.js";
import { childRuns, flushChild, selectedChild, syncChildBadge } from "./children.js";
import { input } from "./composer.js";
import { send } from "./connection.js";
import { $, el, outlineIcon } from "./dom.js";
import { activeFile, openFiles, showChange, showFile, unifiedRows } from "./files.js";
import { renderMarkdown } from "./markdown.js";
import { setWorkspace } from "./navigation.js";
import { drawAgents } from "./session-panels.js";
import { approvals } from "./session-state.js";
import { syncTab } from "./sessions.js";

function visibleApproval() {
  // 审批归属由原请求ID决定；切换或关闭子面板不隐藏主输入上方的队首请求。
  return approvals[0] || null;
}

/* ---------------- 审批：主／子智能体统一在主输入框上方停靠操作条 ---------------- */
// 每次只显示队首审批；计划审批不提供 always，修改审批将服务端 diff 展开到代码区。
function showApproval() {
  const dock = $("approval-dock");
  if (selectedChild && childRuns.has(selectedChild)) flushChild(childRuns.get(selectedChild));
  drawAgents(); syncTab();
  $("approval-count").hidden = !approvals.length;
  $("approval-count").textContent = String(approvals.length);
  $("brand").setAttribute("aria-label", approvals.length ? `返回当前对话，${approvals.length} 项操作待确认` : "MO-Harness，返回当前对话");
  childRuns.forEach(syncChildBadge);
  const request = visibleApproval();
  // 关闭后保留旧画面完成退场，但立即 inert；请求 ID 核对继续由 answer 负责。
  if (!request) { dock.hidden = true; dock.inert = true; return; }
  const view = request.agent_run_id ? childRuns.get(request.agent_run_id)?.view : mainChat;
  if (view) {
    // 审批已独立停靠主输入框；显示、刷新或切换队首都不打断所属对话的连续工具组。
    view.log.querySelector(".response-status")?.remove();
  }
  const isPlan = request.tool === "ExitPlanMode", input = request.input || {}, diff = request.diff;
  const card = el("div", "ask"), p = el("p", "approval-heading");
  card.dataset.requestId = request.id;
  const origin = request.agent_run_id ? (childRuns.get(request.agent_run_id)?.agent || "子智能体") + " · " : "";
  p.append(outlineIcon("m12 3 8 3v6c0 5-8 9-8 9s-8-4-8-9V6z"), el("span", null, origin + (isPlan ? "计划待确认" : "需要确认")));
  card.append(p);
  // 不重复命令和原因；完整工具参数仍在原工具记录，修改差异保留显式查看入口。
  if (diff) {
    const preview = el("button", "approval-preview", "查看修改"); preview.type = "button";
    preview.onclick = () => { setWorkspace("files"); showFile("approval:" + request.id); };
    card.append(preview);
    showChange("approval:" + request.id, diff.path, unifiedRows(diff.unified), false);
  }
  const opts = el("div", "opts");
  const btn = (label, key, value, cls) => { const b = el("button", cls || "", label); b.type = "button"; b.setAttribute("aria-keyshortcuts", key.toUpperCase()); b.title = `${label}（${key.toUpperCase()}）`; b.onclick = () => answer(value, request.id); opts.append(b); };
  btn(isPlan ? "批准计划" : "允许一次", "y", "yes", "yes");
  if (!isPlan) btn("本会话允许", "a", "always");
  btn("拒绝", "n", "no", "no");
  card.append(opts);
  if (isPlan && input.plan) {
    const details = el("details", "approval-plan"), plan = el("div");
    renderMarkdown(plan, input.plan); details.append(el("summary", null, "查看计划"), plan); card.append(details);
  }
  dock.replaceChildren(card); dock.hidden = false; dock.inert = false;
}
// 先移除队首和对应预览，再发送原始答案值 yes/always/no，并显示下一项审批。
function answer(value, requestId = approvals[0]?.id) {
  if (!approvals.length || approvals[0].id !== requestId) return; // 已移除按钮不能误答后续请求。
  const restoreFocus = !!document.activeElement.closest(".ask");
  const request = approvals.shift(); if (!request) return;
  openFiles.delete("approval:" + request.id); if (activeFile === "approval:" + request.id) showFile("");
  send({ type: "approval", id: request.id, answer: value }); showApproval();
  if (restoreFocus) (document.querySelector(".approval-dock:not([hidden]) .opts button") || input).focus({preventScroll:true});
}

export {
  answer, showApproval, visibleApproval,
};
