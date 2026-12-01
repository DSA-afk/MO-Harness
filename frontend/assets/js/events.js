import { showApproval } from "./approvals.js";
import { imageDraft, retainImageDrafts } from "./chat-images.js";
import {
  assistantText, chatErrors, commandOutput, ensureChatTask, finishChatTask, mainChat,
  note, persistChatErrors, reasoningText, renderReplyTiming, restoreChatErrors, settleReplyInk,
  updateReplyTiming, userMessage,
} from "./chat.js";
import { childEvent, childRuns, openChild, registerChild, restoreChildren } from "./children.js";
import { disconnectImageSubmissions, renderResponseStatus, sharedDraft, syncSubmit, trackResponseEvent } from "./composer.js";
import { send } from "./connection.js";
import { $, baseName, el, label } from "./dom.js";
import { fileContent, setTouched, treeLoaded } from "./files.js";
import { syncSelectors } from "./menus.js";
import { disconnectModelCatalogRefresh, modelCatalogRefreshReply, modelSettingsReply, renderChatModelOptions, syncModelCatalog } from "./model-settings.js";
import { workspace } from "./navigation.js";
import { drawOutputs, outputs, recordOutput } from "./outputs.js";
import { restoreFrontendState } from "./reload.js";
import { scene } from "./scene.js";
import { drawAgents, setMcp, setPlan, setTodos, setUsage } from "./session-panels.js";
import {
  DRAFT_SESSION, agents, approvals, autoNamedSessions, composerDrafts, conversation,
  responseStates, sessionStates,
} from "./session-state.js";
import { finishNewSession, renderSessions, restoreComposer, setBusy, switchTo } from "./sessions.js";
import { settleToolActivity, toolFinished, toolStarted } from "./tools.js";
import { publishWorld, worldSnapshot } from "./world.js";

function publishChatState({ error = false } = {}) {
  // 审批和执行状态取当前已选会话的回执；断线或切换过程中不沿用上一会话的灯光。
  if (!worldSnapshot().connection || conversation.snapshot?.tab !== conversation.id) {
    publishWorld("chat", null);
    return;
  }
  const state = approvals.length ? "approval" : error ? "error" : conversation.busy ? "running" : "idle";
  publishWorld("chat", { tab: conversation.id, state });
}

/* ---------------- 状态与事件：快照重建页面，增量事件更新局部状态 ---------------- */
function isUserQuestion(message) {
  return message.role === "user" && message.blocks.some(block => block.type === "text" || block.type === "image");
}
// State 是当前标签的完整快照：清理显示缓存后按历史块重建，再恢复侧栏、用量和待审批队列。
// 历史工具块使用 live=false，避免重复计算工具调用、写入文件及实时动画。
function loadState(s) {
  conversation.snapshot = s;
  // 清空会话后的历史不再有原提问，删除对应展示缓存，避免同样的问题重新输入时带出旧错误。
  if (!s.history.some(isUserQuestion)) {
    chatErrors.delete(s.tab); persistChatErrors();
  }
  $("log").replaceChildren(); mainChat.tools.clear(); mainChat.current = null; mainChat.reasoning = null; agents.clear();
  mainChat.task = null; mainChat.toolBatch = null; mainChat.timing = null;
  $("mode").value = s.mode; renderChatModelOptions(s);
  // 会话列表的模型副标题同步已确认快照，避免切换成功后仍显示旧模型。
  const activeTab = conversation.tabs.find((t) => t.id === conversation.id); if (activeTab) activeTab.model = s.model;
  renderSessions();
  const sb = $("sandbox"); sb.className = "usage-foot"; sb.replaceChildren("Shell 沙箱 ", el("b", null, s.sandbox ? "已开启" : "未开启"));
  $("sessinfo").textContent = `${s.cwd}\n会话 ID：${s.session_id}`;
  $("sid").textContent = s.session_id.slice(0, 8); $("cwdname").textContent = baseName(s.cwd);
  turnCount = s.history.filter(isUserQuestion).length - (s.busy ? 1 : 0);
  bumpTurns(s.busy ? 1 : 0);
  // 用户正文是任务边界；工具结果仍是同一任务，不能被当成下一轮用户提问。
  s.history.forEach((m) => {
    if (m.role === "assistant") { ensureChatTask(mainChat); updateReplyTiming(mainChat, m.reply_timing); }
    const questionIndex = m.role === "user" ? m.blocks.findIndex(b => b.type === "text" || b.type === "image") : -1;
    m.blocks.forEach((b, index) => {
      if (index === questionIndex) {
        // 工具结果仍留在原有位置。同一用户消息的图片和文字一起开始一轮。
        const text = m.blocks.filter(block => block.type === "text").map(block => block.text).join("\n\n");
        const images = m.blocks.filter(block => block.type === "image").map(block => block.data_url);
        restoreChatErrors(); userMessage(text, mainChat, null, images);
      }
      if (b.type === "text" && m.role !== "user") { mainChat.current = null; mainChat.reasoning = null; assistantText(b.text); mainChat.current = null; }
      else if (b.type === "thinking" && m.role === "assistant") { mainChat.reasoning = null; reasoningText(b.thinking); }
      else if (b.type === "tool_use") toolStarted(b.id, b.name, b.input, false);
      else if (b.type === "tool_result") toolFinished(b.tool_use_id, b.content, !!b.is_error, false);
    });
  });
  restoreChatErrors();
  updateReplyTiming(mainChat, s.reply_timing);
  if (!s.busy) finishChatTask(mainChat);
  // 空历史由对话区的欢迎层展示；不插入虚构消息或改动会话数据。
  setTouched(s.touched); $("treeroot").replaceChildren(); send({ type: "tree", path: "" });
  setTodos(s.todos); setPlan(s.plan); setMcp(s.mcp); setBusy(s.busy); setUsage(s.usage);
  drawOutputs(); const n = $("vresult").querySelector(".n"); if (n) n.remove();
  if ((outputs.get(conversation.id) || []).length) $("vresult").appendChild(el("span", "n", String(outputs.get(conversation.id).length)));
  approvals.length = 0; s.approvals.forEach((a) => approvals.push(a)); restoreChildren(s); showApproval();
  publishChatState();
  if (scene) { scene.setServers(s.mcp || []); scene.setCore(); }
  // 切回执行中的会话或重连时，快照也能恢复首响应等待；已有正文、工具或审批使用其真实内容。
  const pending = responseStates.get(conversation.id), last = s.history.at(-1);
  if (!pending || !["creating", "sending"].includes(pending.phase) && !(pending.phase === "stopping" && s.busy)) {
    const hasContent = last?.blocks.some(b => b.type === "tool_use" || (last.role === "assistant" && b.type === "text" && b.text));
    if (s.busy && !s.approvals.length && !hasContent) responseStates.set(conversation.id, { phase: "waiting" });
    else responseStates.delete(conversation.id);
  }
  renderResponseStatus();
  $("log").scrollTop = $("log").scrollHeight;
}

let turnCount = 0;
function bumpTurns(by = 1) {
  turnCount += by;
  $("sesslabel").textContent = `${(conversation.snapshot && conversation.snapshot.label) || ""} · ${turnCount} 轮对话`;
  // 桌面标题栏承载当前工作区与会话身份，不向对话区增加全局控制条。
  $("account-workspace").textContent = conversation.snapshot ? baseName(conversation.snapshot.cwd) : "本机工作区";
  $("window-context").textContent = conversation.snapshot ? `${baseName(conversation.snapshot.cwd)} / ${conversation.snapshot.label || "当前会话"}` : "";
  $("window-context").title = conversation.snapshot ? `${conversation.snapshot.cwd} · ${conversation.snapshot.label || "当前会话"}` : "";
}

// 事件 type 与服务端事件名保持一致；未知类型由 connect() 忽略，不新增协议。
const handlers = {
  State: loadState,
  TurnStarted: (e) => {
    setBusy(true); bumpTurns();
    conversation.turn = { prompt: e.prompt || (e.images?.length ? "图片对话" : ""), tools: 0, errors: 0, files: new Set() };
    userMessage(e.prompt, mainChat, e.reply_timing, e.images);
    drawAgents(); publishChatState();
  },
  TextDelta: (e) => { mainChat.reasoning = null; assistantText(e.text, mainChat, true); },
  ReasoningDelta: (e) => { settleReplyInk(); reasoningText(e.text); },
  ToolStarted: (e) => { settleReplyInk(); toolStarted(e.tool_use_id, e.name, e.input, true); },
  ToolFinished: (e) => toolFinished(e.tool_use_id, e.content, e.is_error, true),
  HookBlocked: (e) => note("block", `[${e.event} Hook 已拦截] ${e.reason}`),
  Notice: (e) => {
    // 创建拒绝只返回原请求连接。撤下发送状态，保留输入供用户修正后重试。
    if (conversation.pendingCreation && !e.tab && (e.code === "tab_new_rejected" || /max_tabs|目录不存在/.test(e.text))) {
      conversation.pendingCreation = null;
      responseStates.delete(DRAFT_SESSION);
    }
    syncSubmit(); note(e.level, e.text);
    if (e.level === "error") publishChatState({ error: true });
  },
  UsageUpdated: setUsage,
  TodosUpdated: (e) => setTodos(e.todos),
  PlanProposed: (e) => setPlan(e.plan),
  FilesTouched: (e) => setTouched(e.paths),
  SubagentStarted: registerChild,
  SubagentEvent: childEvent,
  SubagentFinished: childEvent,
  Compacted: (e) => note("info", `历史已压缩（${label(e.trigger)}）：${e.messages_before} 条消息合并为一份摘要`),
  Tree: treeLoaded,
  FileContent: fileContent,
  PlanResolved: (e) => note("info", e.approved ? "计划已批准" : "计划已拒绝"),
  ModeChanged: (e) => { $("mode").value = e.mode; if (conversation.snapshot) conversation.snapshot.mode = e.mode; if (scene) scene.setCore(); },
  ModelChanged: (e) => { $("model").value = e.model; if (conversation.snapshot) conversation.snapshot.model = e.model; syncSelectors(); if (scene) scene.setCore(); },
  // TurnEnded 结束流式容器并记录结果；非 done 原因追加提示，保留原版结束顺序。
  TurnEnded: (e) => { updateReplyTiming(mainChat, e.reply_timing); setBusy(false); mainChat.current = null; mainChat.reasoning = null; if (e.reason !== "done") note("warn", `本轮结束：${label(e.reason)}`); finishChatTask(mainChat); recordOutput(e); drawAgents(); publishChatState({ error: e.reason === "error" }); },
  ApprovalRequest: (e) => { settleReplyInk(); approvals.push(e); showApproval(); publishChatState(); if (e.agent_run_id && workspace === "chat" && approvals[0] === e) openChild(e.agent_run_id); },
  ApprovalResolved: (e) => { const i = approvals.findIndex((a) => a.id === e.id); if (i >= 0) { approvals.splice(i, 1); showApproval(); publishChatState(); } },
  CommandOutput: commandOutput,
  Tabs: (e) => {
    // 服务端按创建先后返回列表；页面统一最新在前，行操作和 Alt+数字共用此顺序。
    conversation.tabs = [...e.tabs].reverse(); renderSessions();
    retainImageDrafts([DRAFT_SESSION, ...e.tabs.map(tab => tab.id)]);
    const selected = conversation.tabs.find(t => t.id === conversation.id);
    if (selected && conversation.snapshot?.tab === conversation.id) { conversation.snapshot.label = selected.label; bumpTurns(0); }
    if (e.active && conversation.pendingCreation) {
      conversation.pendingCreation.target = e.active;
      if (sessionStates.has(e.active)) finishNewSession();
      else send({ type: "state", tab: e.active });
    } else if (e.active && conversation.id !== DRAFT_SESSION) switchTo(e.active, null, true);
  },
  TabClosed: (e) => { outputs.delete(e.tab); composerDrafts.delete(e.tab); sessionStates.delete(e.tab); autoNamedSessions.delete(e.tab); chatErrors.delete(e.tab); persistChatErrors(); if (e.tab === conversation.id) switchTo((conversation.tabs.find((t) => t.id !== e.tab) || {}).id || "", null, true); },
};

let reconnectImageDraft = false;

function receiveEvent(e) {
  if (e.type === "ModelSettings") { modelSettingsReply(e); return; }
  if (e.type === "ModelCatalog") { syncModelCatalog(e.models, e.chat_models); syncSubmit(); return; }
  if (e.type === "ModelCatalogRefresh") { modelCatalogRefreshReply(e); return; }
  trackResponseEvent(e);
  if (e.type === "State") {
    publishWorld("connection", true);
    sessionStates.set(e.tab, e);
    // 断线期间服务端可能刷新目录。草稿从底层会话的最新快照恢复候选项。
    if (conversation.id === DRAFT_SESSION && e.tab === conversation.draft?.baseTab) {
      syncModelCatalog(e.models, e.chat_models);
      syncSubmit();
    }
    if (conversation.pendingCreation?.target === e.tab) { finishNewSession(); return; }
    if (!conversation.id) {
      conversation.id = e.tab || "";
      if (reconnectImageDraft && workspace !== "tasks") restoreComposer(composerDrafts.get(conversation.id) || "");
      reconnectImageDraft = false;
      renderSessions();
    }
  }
  const draftFile = conversation.id === DRAFT_SESSION && e.tab === conversation.draft?.baseTab && ["Tree", "FileContent"].includes(e.type);
  if (e.tab && e.tab !== conversation.id && e.type !== "TabClosed" && !draftFile) return;
  // 在错误渲染前移除等待行，保留相邻错误与结束提示原有的合并逻辑。
  if (!responseStates.has(conversation.id)) $("response-status")?.remove();
  const handler = handlers[e.type]; if (handler) handler(e);
  // 初始所有State先于Tabs到达，恢复时只选择本次服务确认仍然存在的会话。
  if (e.type === "Tabs") restoreFrontendState();
  renderResponseStatus();
}

function handleDisconnect() {
  disconnectModelCatalogRefresh();
  disconnectImageSubmissions();
  const draft = imageDraft(conversation.id);
  if (conversation.id && conversation.id !== DRAFT_SESSION && (draft.reading || draft.files.length)) {
    composerDrafts.set(conversation.id, sharedDraft());
    reconnectImageDraft = true;
  }
  settleReplyInk();
  publishWorld("connection", false);
  publishWorld("chat", null);
  publishWorld("background", null);
  // 无法获知远端结束时不继续假计时；重连State会恢复服务端真实耗时。
  const views = [mainChat, ...Array.from(childRuns.values(), run => run.view)];
  views.forEach(view => { settleToolActivity(view, "连接中断"); if (view.timing?.running) { view.timing.disconnected = true; view.log.querySelectorAll(".a").forEach(renderReplyTiming); } });
  const wasWaiting = responseStates.has(conversation.id); responseStates.clear(); renderResponseStatus();
  if (wasWaiting && !conversation.pendingCreation) note("warn", "连接中断，正在重新连接。");
  // 创建结果不明确时不自动重放问题，也不猜测其他新会话的归属。
  if (conversation.pendingCreation) {
    const { text, submission } = conversation.pendingCreation;
    composerDrafts.set(DRAFT_SESSION, submission ? submission.rawText : text);
    conversation.pendingCreation = null;
    if (conversation.id === DRAFT_SESSION) note("warn", "连接中断，问题已保留，请确认后重新发送。");
  }
  syncSubmit();
}

export {
  bumpTurns, handleDisconnect, loadState, publishChatState, receiveEvent, turnCount,
};
