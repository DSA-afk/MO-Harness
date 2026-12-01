import { showApproval } from "./approvals.js";
import { imageDraft, moveImageDraft } from "./chat-images.js";
import { resetChildView } from "./children.js";
import { hideMenu, input, renderResponseStatus, sendUserPrompt, syncSubmit } from "./composer.js";
import { send, ws } from "./connection.js";
import { $, el, outlineIcon } from "./dom.js";
import { bumpTurns, loadState, publishChatState } from "./events.js";
import { resetFileView } from "./files.js";
import { choice, choiceAnchor, closeChoice, openChoice } from "./menus.js";
import { beginNewEntry, setWorkspace, workspace } from "./navigation.js";
import { scene } from "./scene.js";
import {
  DRAFT_SESSION, approvals, autoNamedSessions, composerDrafts, conversation,
  responseStates, sessionStates,
} from "./session-state.js";

// 将当前页面 busy 和待审批状态同步到本地标签摘要；有变化才重绘标签。
function syncTab() {
  const t = conversation.tabs.find((x) => x.id === conversation.id); if (!t) return;
  const waiting = approvals.length > 0;
  if (t.busy !== conversation.busy || t.waiting !== waiting) { t.busy = conversation.busy; t.waiting = waiting; renderSessions(); }
}
// 忙碌状态联动停止按钮、品牌动画和场景，实际取消仍需发送 cancel。
function setBusy(value) { conversation.busy = value; syncTab(); syncSubmit(); $("stop").hidden = !value; $("brand").classList.toggle("busy", value); if (scene) scene.setCore(); }

/* ---------------- 会话标签：展示列表、切换会话、新建及关闭请求 ---------------- */
// 标签优先显示等待审批，再显示执行中；只有多个标签时才提供关闭按钮。
function renderSessions() {
  const bar = $("stabs"), scrollTop = bar.scrollTop;
  const menuOpen = choice.matches(":popover-open") && bar.contains(choiceAnchor);
  const focused = menuOpen ? choiceAnchor : document.activeElement;
  const focusedSession = bar.contains(focused) ? focused.closest(".session-row")?.dataset.sessionId : null;
  if (menuOpen) closeChoice(false);
  bar.replaceChildren();
  // 数量来自实际会话列表；列表收起时仍同步，后续展开不依赖重新请求。
  $("recent-count").textContent = String(conversation.tabs.length);
  if (!conversation.tabs.length) bar.append(el("p", "empty", "暂无会话"));
  conversation.tabs.forEach((t, i) => {
    const row = el("div", "session-row"), b = el("button", "stab"); b.type = "button";
    row.dataset.sessionId = t.id;
    b.setAttribute("role", "tab"); b.setAttribute("aria-selected", String(t.id === conversation.id)); b.setAttribute("aria-controls", "chat-workspace");
    b.tabIndex = t.id === conversation.id || (i === 0 && !conversation.tabs.some(tab => tab.id === conversation.id)) ? 0 : -1;
    b.title = `${t.label} · ${t.model}` + (i < 9 ? ` · Alt+${i + 1}` : "");
    const color = t.waiting ? "var(--gold)" : t.busy ? "var(--cyan)" : "var(--faint)";
    const dot = el("span", "dot"); dot.style.background = color;
    b.append(dot, el("span", null, t.label));
    if (t.waiting || t.busy) b.append(el("span", "badge" + (t.waiting ? " waiting" : ""), t.waiting ? "待确认" : "执行中"));
    b.append(el("span", "fold", t.model));
    // 只切换右侧会话，保持侧边栏的展开偏好和列表位置。
    b.onclick = () => { setWorkspace("chat"); switchTo(t.id); $("input").focus(); };
    // 方向键只浏览会话列表，Enter/Space 沿用按钮的切换行为，不意外清空当前草稿。
    b.onkeydown = (event) => {
      const buttons = [...bar.querySelectorAll(".stab")]; let next = i;
      if (event.key === "ArrowDown") next = (i + 1) % buttons.length;
      else if (event.key === "ArrowUp") next = (i - 1 + buttons.length) % buttons.length;
      else if (event.key === "Home") next = 0;
      else if (event.key === "End") next = buttons.length - 1;
      else return;
      event.preventDefault(); buttons.forEach((button, index) => { button.tabIndex = index === next ? 0 : -1; }); buttons[next].focus();
    };
    row.append(b);
    if (conversation.tabs.length > 1) {
      const x = el("button", "session-close"); x.append(outlineIcon("M4 12h1M11.5 12h1M19 12h1")); x.type = "button"; x.id = "session-actions-" + i;
      x.setAttribute("aria-label", "会话操作：" + t.label); x.setAttribute("aria-haspopup", "menu"); x.setAttribute("aria-expanded", "false"); x.setAttribute("aria-controls", "choice-popover");
      x.onclick = () => openChoice(x, "会话操作", [{ label: "关闭会话", danger: true, action: () => closeTab(t.id) }]); row.append(x);
    }
    bar.append(row);
  });
  // 会话状态刷新会重建列表，按运行身份恢复键盘焦点和阅读位置。
  if (focusedSession && bar.getClientRects().length && !bar.inert) {
    const row = [...bar.children].find(item => item.dataset.sessionId === focusedSession);
    const button = (focused.classList.contains("session-close") && row?.querySelector(".session-close"))
      || row?.querySelector(".stab") || bar.querySelector('.stab[tabindex="0"]');
    if (button?.classList.contains("stab")) bar.querySelectorAll(".stab").forEach(item => { item.tabIndex = item === button ? 0 : -1; });
    (button || $("recent-toggle")).focus({ preventScroll: true });
  }
  bar.scrollTop = scrollTop;
}
// 切换标签清空文件查看缓存并请求新 State；服务端会话不会因浏览器切换而停止。
function switchTo(id, snapshot = null, keepTaskView = false) {
  // 服务端重连／关闭聊天页会更新当前聊天身份，不能把独立任务挤出共用输入区。
  const inTask = keepTaskView && workspace === "tasks";
  if (!id || id === conversation.id) { renderSessions(); return; }
  if (!inTask) {
    setWorkspace("chat");
    composerDrafts.set(conversation.id, input.value);
  }
  // 新 State 到达前撤下旧审批，避免在新会话 ID 下回答上一个会话的请求。
  approvals.length = 0;
  resetChildView();
  showApproval();
  conversation.id = id; resetFileView(); renderSessions();
  publishChatState();
  if (snapshot) loadState(snapshot); else send({ type: "state" });
  if (!inTask) restoreComposer(composerDrafts.get(id) || "");
  renderResponseStatus();
}
function restoreComposer(text) {
  input.value = text; input.style.height = "auto";
  input.style.height = Math.min(180, input.scrollHeight) + "px"; hideMenu(); syncSubmit();
}
function newTab() {
  beginNewEntry();
  if (!conversation.snapshot) return; // 初始快照未到达时没有可用模型和工作区，不提前创建服务端会话。
  if (conversation.id === DRAFT_SESSION) { input.focus(); return; }
  // 快速切换后快照可能尚未返回，不把上一会话的模型／目录当作新选择。
  const source = conversation.snapshot.tab === conversation.id ? conversation.snapshot : sessionStates.get(conversation.id);
  if (!conversation.draft && !source) return;
  composerDrafts.set(conversation.id, input.value);
  if (!conversation.draft) {
    const chatModels = source.chat_models ?? source.models;
    // 先保留仍可选的旧模型。旧模型已退出目录时，新草稿取首个免费候选。
    const model = chatModels.includes(source.model) ? source.model : chatModels[0] ?? "";
    conversation.draft = { baseTab: conversation.id, model, mode: source.mode, cwd: source.cwd,
      models: source.models, chat_models: chatModels };
  }
  conversation.id = DRAFT_SESSION; resetFileView();
  // 只重置显示状态，原会话及后台运行不受影响；草稿没有侧栏会话条目。
  loadState({ ...conversation.snapshot, ...conversation.draft, tab: DRAFT_SESSION, session_id: "", label: "新会话", history: [], subagents: [], reply_timing:null, busy: false, todos: [], plan: "", touched: [], approvals: [], usage: {} });
  conversation.turn = null; restoreComposer(composerDrafts.get(DRAFT_SESSION) || ""); input.focus();
}
// 标题只取首条问题压缩空白后的前18个Unicode字符，完整原文仍作为prompt发送。
function questionTitle(text) {
  const chars = Array.from(text.replace(/\s+/gu, " ").trim());
  return chars.slice(0, 18).join("") + (chars.length > 18 ? "…" : "");
}
function nameFromQuestion(id, text) {
  if (autoNamedSessions.has(id)) return;
  const title = questionTitle(text); if (!title || !send({ type: "tab_rename", tab: id, label: title })) return;
  autoNamedSessions.add(id);
  const tab = conversation.tabs.find(t => t.id === id); if (tab) tab.label = title;
  if (conversation.id === id && conversation.snapshot) { conversation.snapshot.label = title; bumpTurns(0); }
  renderSessions();
}
function finishNewSession() {
  const request = conversation.pendingCreation, snapshot = request && sessionStates.get(request.target);
  if (!request || !snapshot || !ws || ws.readyState !== 1) return;
  // active仅由服务端回复创建请求的连接。先绑定真实ID，再发送模式、标题和原问题。
  const activate = conversation.id === DRAFT_SESSION;
  conversation.pendingCreation = null;
  // 创建成功后把图片草稿交给真实会话。若首条图片发送被拒，用户在该会话内重试。
  if (request.submission) {
    moveImageDraft(DRAFT_SESSION, request.target);
    composerDrafts.set(request.target, request.submission.rawText);
  }
  if (activate) switchTo(request.target, snapshot);
  composerDrafts.delete(DRAFT_SESSION); conversation.draft = null;
  responseStates.delete(DRAFT_SESSION);
  nameFromQuestion(request.target, request.text || "图片对话");
  if (snapshot.mode !== request.mode) send({ type: "prompt", tab: request.target, text: "/mode " + request.mode });
  sendUserPrompt(request.text, request.target, request.submission);
  if (activate && !request.submission) restoreComposer(""); else syncSubmit();
}
function closeTab(id) {
  const tab = conversation.tabs.find(entry => entry.id === id);
  if (!tab) return;
  const draft = id === conversation.id && workspace !== "tasks" ? input.value : composerDrafts.get(id);
  const images = imageDraft(id);
  const consequences = [];
  // 服务端关闭会话时会取消当前轮次，本地草稿也会在关闭回执后清理。
  if (tab.busy || tab.waiting) consequences.push("当前执行和待确认操作会结束。");
  if (draft?.trim() || images.reading || images.files.length) consequences.push("未发送的草稿会丢失。");
  if (consequences.length && !window.confirm(`关闭「${tab.label}」？\n${consequences.join("\n")}`)) return;
  send({ type: "tab_close", tab: id });
}

export {
  closeTab, finishNewSession, nameFromQuestion, newTab, renderSessions, restoreComposer,
  setBusy, switchTo, syncTab,
};
