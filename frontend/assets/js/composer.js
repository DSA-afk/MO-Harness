import { token } from "./access.js";
import { answer, visibleApproval } from "./approvals.js";
import { composerState, submitGoal } from "./background.js";
import { add, atBottom } from "./chat.js";
import { addChatImages, clearImageDraft, imageDraft, renderImageDraft, setImageDraftError } from "./chat-images.js";
import { closeChild, selectedChild } from "./children.js";
import { reconnecting, send, ws } from "./connection.js";
import { $, el } from "./dom.js";
import { turnCount } from "./events.js";
import { openChoice } from "./menus.js";
import { syncModelSettings } from "./model-settings.js";
import { workspace } from "./navigation.js";
import { DRAFT_SESSION, approvals, composerDrafts, conversation, responseStates, sessionStates } from "./session-state.js";
import { closeTab, nameFromQuestion, newTab, restoreComposer, switchTo } from "./sessions.js";

// 图片请求以服务端接收回执为界，错误和未确认的断线都保留本会话草稿。
const imageSubmissions = new Map();

function supportsChatImages(id) {
  const snapshot = conversation.snapshot?.tab === id ? conversation.snapshot : sessionStates.get(id);
  return snapshot?.image_prompt === true;
}

// 发送即反馈，确认执行后等待首个真实内容；状态与助手正文使用同一阅读轴。
function renderResponseStatus() {
  const status = responseStates.get(conversation.id); let row = $("response-status");
  if (!status) { row?.remove(); syncSubmit(); return; }
  const text = status.phase === "waiting" ? "等待响应" : status.phase === "stopping" ? "正在停止…" : "正在发送…";
  if (!row) {
    row = el("div", "response-status"); row.id = "response-status";
    row.setAttribute("role", "status"); row.setAttribute("aria-live", "polite"); row.setAttribute("aria-atomic", "true");
    const spinner = el("span", "response-spinner"); spinner.setAttribute("aria-hidden", "true");
    row.append(spinner, el("span", null, text)); add(row);
  } else {
    if (row.lastElementChild.textContent !== text) row.lastElementChild.textContent = text;
    if (row !== $("log").lastElementChild) { const stick = atBottom(); $("log").append(row); if (stick) $("log").scrollTop = $("log").scrollHeight; }
  }
  syncSubmit();
}
function sendUserPrompt(text, id = conversation.id, submission = null) {
  const message = { type: "prompt", tab: id, text };
  if (submission) {
    if (!id || id === DRAFT_SESSION || !supportsChatImages(id)) return false;
    message.images = submission.images.map(file => file.dataUrl);
    message.request_id = crypto.randomUUID();
  }
  if (!send(message)) return false;
  if (submission) {
    imageSubmissions.set(id, { ...submission, requestId: message.request_id });
    setImageDraftError(id, "");
  }
  responseStates.set(id, { phase: "sending", command: !submission && text.startsWith("/") ? text : "" });
  if (id === conversation.id) renderResponseStatus(); return true;
}
function disconnectImageSubmissions() {
  // 连接中断时服务端可能已经收到，重连后先核对对话，再由用户决定是否重发。
  for (const id of imageSubmissions.keys()) setImageDraftError(id, "发送结果未确认。请先查看对话，再决定是否重发。");
  imageSubmissions.clear();
}
function requestStop() {
  if (chatUnavailable()) return;
  if (send({ type: "cancel" })) { responseStates.set(conversation.id, { phase: "stopping" }); renderResponseStatus(); }
}
// 后台会话也同步等待状态，但只渲染当前会话；设置回执不能清除另一个正在等待的首问。
function trackResponseEvent(e) {
  const id = e.tab || conversation.id, status = responseStates.get(id);
  const imageSubmission = imageSubmissions.get(id);
  if (e.type === "PromptAccepted" && imageSubmission && imageSubmission.requestId === e.request_id) {
    imageSubmissions.delete(id);
    if (imageDraft(id).files === imageSubmission.images) {
      clearImageDraft(id);
      if (composerDrafts.get(id) === imageSubmission.rawText) composerDrafts.delete(id);
      if (id === conversation.id && workspace !== "tasks" && input.value === imageSubmission.rawText) restoreComposer("");
    }
  } else if (e.type === "Notice" && e.code === "prompt_rejected" && imageSubmission && imageSubmission.requestId === e.request_id) {
    imageSubmissions.delete(id);
    if (id !== conversation.id || workspace !== "chat") setImageDraftError(id, e.text);
  } else if (e.type === "TabClosed") {
    imageSubmissions.delete(id);
    clearImageDraft(id);
  }
  if (e.type === "TurnStarted") responseStates.set(id, { phase: "waiting" });
  else if (["TurnEnded", "TabClosed", "HookBlocked"].includes(e.type)) responseStates.delete(id);
  else if ((["TextDelta", "ReasoningDelta"].includes(e.type) && e.text) || ["ToolStarted", "ApprovalRequest"].includes(e.type)) {
    if (status?.phase !== "stopping") responseStates.delete(id);
  } else if (e.type === "CommandOutput" && status?.command === e.command) responseStates.delete(id);
  // /open 直接返回文件内容，没有 CommandOutput 或 TurnEnded。
  else if (e.type === "FileContent" && /^\/open\s+\S/.test(status?.command || "")) responseStates.delete(id);
  else if (e.tab && e.type === "Notice" && ["error", "warn", "block"].includes(e.level)) responseStates.delete(id);
}

/* ---------------- 输入区：斜杠菜单、Enter 发送和快捷键 ---------------- */
// 斜杠命令名保持与终端及服务端一致；这里只提供补全和中文说明。
const SLASH = [["plan", "编写或查看计划"], ["tasks", "任务列表"], ["agents", "已加载的子 Agent"], ["context", "查看上下文用量"],
  ["compact", "压缩历史记录"], ["usage", "本次会话的 Token 用量"], ["files", "文件树"], ["open", "打开文件预览"],
  ["mcp", "MCP 服务与工具"], ["jev", "查看 Jev 决策记录"], ["mode", "操作确认 / 自动编辑 / 规划"], ["model", "切换模型"],
  ["models", "查看模型列表"], ["think", "显示或隐藏思考过程"], ["permissions", "文件、Shell 与网络权限"], ["hooks", "已注册的 Hook"],
  ["skills", "已加载的 Skill"], ["memory", "记忆文件"], ["resume", "查看可恢复的会话"], ["init", "生成项目说明"],
  ["commands", "自定义命令列表"], ["clear", "清空对话历史"], ["help", "命令帮助"]];
const input = $("input"), menu = $("menu"); let sel = 0, shown = [];
const sendButton = $("form").querySelector(".send-button");
const addImageButton = $("add-chat-images"), imagePicker = $("chat-image-picker");
let pickerTab = "";

addImageButton.onclick = () => {
  pickerTab = conversation.id;
  imagePicker.click();
};
imagePicker.onchange = () => {
  const files = Array.from(imagePicker.files), tab = pickerTab;
  imagePicker.value = ""; pickerTab = "";
  if (tab === conversation.id && workspace === "chat" && !addImageButton.disabled) addChatImages(tab, files, drawMenu);
};
input.addEventListener("paste", event => {
  if (workspace !== "chat" || addImageButton.disabled) return;
  const files = Array.from(event.clipboardData?.files ?? []);
  if (!files.length) return; // 普通文字粘贴保留浏览器原有行为。
  event.preventDefault();
  addChatImages(conversation.id, files, drawMenu);
});
// 重试只能提交冻结的原文。暂存用户正在编辑的文字，离开重试时还给同一输入框。
let draftBeforeRetry = null;
function sharedDraft() {
  return draftBeforeRetry ?? input.value;
}
// 命令入口复用既有斜杠命令，只填写输入，不执行；保留用户已有草稿作为参数。
$("command-trigger").onclick = () => openChoice($("command-trigger"), "选择命令", SLASH.map(([command, detail]) => ({
  label: "/" + command, detail,
  action: () => {
    const draft = input.value.replace(/^\/\S*\s*/, "");
    input.value = "/" + command + " " + draft; input.dispatchEvent(new Event("input", { bubbles: true })); input.focus();
    input.setSelectionRange(input.value.length, input.value.length);
  }
})));
// 连接和当前会话快照分别确认。切换过程中仍可编辑草稿，等新快照到达再发送。
function chatUnavailable() {
  if (!token) return "缺少访问凭证，请从工作台启动地址重新打开。";
  if (ws?.readyState !== WebSocket.OPEN) return reconnecting ? "连接已断开，正在重连。可以继续编辑草稿。" : "正在连接工作台…";
  if (!conversation.id || conversation.snapshot?.tab !== conversation.id) return "正在加载会话…";
  return "";
}

// 空输入使用明确的不可发送状态；命令补全与手动输入共用同一次同步。
function syncSubmit() {
  const creating = conversation.id === DRAFT_SESSION && !!conversation.pendingCreation;
  const task = workspace === "tasks" ? composerState() : null;
  const sessionProblem = task ? "" : chatUnavailable();
  const missingDraftModel = !task && conversation.id === DRAFT_SESSION && !conversation.draft?.model;
  const unavailable = sessionProblem || (missingDraftModel ? "请选择可用模型后发送。" : "");
  const draft = imageDraft(conversation.id);
  const imagesSupported = supportsChatImages(conversation.id);
  if (task?.retry) {
    draftBeforeRetry ??= input.value;
    input.value = task.goal;
  } else if (draftBeforeRetry !== null) {
    input.value = draftBeforeRetry;
    draftBeforeRetry = null;
  }
  const waiting = task ? !task.editable && !task.canSubmit && !task.detail : creating || conversation.busy || responseStates.has(conversation.id);
  $("form").hidden = !!task?.detail;
  input.readOnly = task ? !task.editable : creating;
  input.placeholder = task ? "描述要在后台完成的任务…" : draft.files.length ? "输入关于图片的问题（可选）" : "描述目标，或输入 / 查看命令";
  input.setAttribute("aria-label", task ? "任务描述" : "输入消息");
  const availability = $("composer-availability");
  availability.hidden = !unavailable;
  if (availability.textContent !== unavailable) availability.textContent = unavailable;
  if (unavailable) input.setAttribute("aria-describedby", availability.id);
  else input.removeAttribute("aria-describedby");
  // 只有对话使用命令补全；任务正文（包括斜杠）通过后台 HTTP 接口原样登记。
  if (task) {
    input.removeAttribute("role");
    for (const name of ["aria-autocomplete", "aria-haspopup", "aria-controls", "aria-expanded", "aria-activedescendant"]) input.removeAttribute(name);
  } else {
    input.setAttribute("role", "combobox");
    input.setAttribute("aria-autocomplete", "list");
    input.setAttribute("aria-haspopup", "listbox");
    input.setAttribute("aria-controls", "menu");
    input.setAttribute("aria-expanded", String(!menu.hidden));
  }
  const label = task ? task.retry ? "重试原提交" : "提交任务" : "发送消息";
  sendButton.setAttribute("aria-label", label);
  sendButton.title = label + "（Enter）";
  sendButton.disabled = task ? !input.value.trim() || !task.canSubmit
    : (!input.value.trim() && !draft.files.length) || waiting || !!unavailable || draft.reading
      || (draft.files.length > 0 && !imagesSupported);
  const showImages = workspace === "chat";
  const canEditImages = showImages && !sessionProblem && !waiting && !draft.reading;
  addImageButton.dataset.tooltip = conversation.snapshot?.tab === conversation.id && !imagesSupported
    ? "重新启动工作台以启用图片输入" : "添加图片（最多 4 张，共 5 MiB）";
  renderImageDraft(conversation.id, showImages, canEditImages, imagesSupported, drawMenu);
  $("form").setAttribute("aria-busy", String(waiting));
  $("entry-task").disabled = creating;
  $("model-trigger").disabled = !!sessionProblem || creating || !$("model").options.length; $("mode-trigger").disabled = !!sessionProblem || creating;
  $("stop").disabled = !!sessionProblem;
  $("model-settings-trigger").disabled = !conversation.snapshot || creating;
  syncModelSettings();
  $("command-trigger").disabled = creating || (!task && (draft.files.length > 0 || draft.reading));
}
$("background-run").addEventListener("composerstatechange", () => {
  if (workspace === "tasks") syncSubmit();
});

function placeCommandMenu() {
  if (menu.hidden) return;
  const r = $("form").querySelector(".field").getBoundingClientRect(), above = r.top - 20, below = innerHeight - r.bottom - 20;
  const openBelow = above < 200 && below > above;
  // fixed 菜单脱离工作区滚动裁切；位置以实际输入容器为锚点。
  menu.style.width = Math.min(360, r.width, innerWidth - 24) + "px";
  menu.style.left = Math.max(12, Math.min(r.left, innerWidth - menu.offsetWidth - 12)) + "px";
  menu.style.bottom = "auto";
  menu.style.maxHeight = Math.max(0, Math.min(innerWidth <= 720 ? 220 : 244, openBelow ? below : above)) + "px";
  menu.style.top = Math.max(12, openBelow ? r.bottom + 8 : r.top - menu.offsetHeight - 8) + "px";
}
window.addEventListener("resize", placeCommandMenu);
// 仅当输入以 / 开头且没有空白时显示前缀匹配菜单；选择条目只补全输入。
function drawMenu() {
  if (workspace === "tasks") { hideMenu(); syncSubmit(); return; }
  syncSubmit();
  if (imageDraft(conversation.id).files.length) { hideMenu(); return; }
  const v = input.value; if (!v.startsWith("/") || /\s/.test(v)) { hideMenu(); return; }
  const q = v.slice(1).toLowerCase(); shown = SLASH.filter(([c]) => c.startsWith(q)); sel = Math.min(sel, Math.max(0, shown.length - 1));
  menu.hidden = !shown.length; input.setAttribute("aria-expanded", String(!!shown.length));
  if (!shown.length) { input.removeAttribute("aria-activedescendant"); return; }
  menu.replaceChildren();
  shown.forEach(([c, d], i) => {
    const row = el("div", i === sel ? "sel" : ""); row.id = "command-option-" + i; row.setAttribute("role", "option"); row.setAttribute("aria-selected", String(i === sel));
    row.append(el("b", null, "/" + c), el("span", null, d));
    row.onmousedown = (ev) => { ev.preventDefault(); input.value = "/" + c + " "; input.dispatchEvent(new Event("input", { bubbles: true })); input.focus(); }; menu.append(row);
  });
  input.setAttribute("aria-activedescendant", "command-option-" + sel);
  placeCommandMenu();
  // 只滚动候选列表，避免方向键浏览命令时移动对话阅读区。
  const selected = menu.children[sel];
  if (selected.offsetTop < menu.scrollTop) menu.scrollTop = selected.offsetTop;
  else if (selected.offsetTop + selected.offsetHeight > menu.scrollTop + menu.clientHeight) {
    menu.scrollTop = selected.offsetTop + selected.offsetHeight - menu.clientHeight;
  }
}
function hideMenu() { menu.hidden = true; input.setAttribute("aria-expanded", "false"); input.removeAttribute("aria-activedescendant"); }
// 对话可以发送文字、图片或两者。图片草稿等服务端接收再清空。
$("form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (workspace === "tasks") {
    const text = input.value, sessionId = conversation.id;
    const accepted = await submitGoal(text);
    // 收到登记回执才清除已提交的文字；迟到回执不覆盖后来切换的会话或新草稿。
    if (accepted && workspace === "tasks" && conversation.id === sessionId) {
      if (input.value === text) restoreComposer("");
      // 表单在详情中收起；焦点从提交处移到任务标题，留在其他控件上的焦点保持原位。
      if (composerState().detail && (document.activeElement === document.body || $("form").contains(document.activeElement))) {
        $("bg-task-title").focus();
      }
    }
    return;
  }
  const rawText = input.value, text = rawText.trim(), draft = imageDraft(conversation.id);
  if ((!text && !draft.files.length) || draft.reading || conversation.busy || responseStates.has(conversation.id) || (conversation.id === DRAFT_SESSION && conversation.pendingCreation)) return;
  // 旧工作台服务可以热更新前端，但未声明图片能力前不能把图片当纯文本请求发出。
  if (draft.files.length && !supportsChatImages(conversation.id)) return;
  if (chatUnavailable()) { syncSubmit(); return; }
  const submission = draft.files.length ? { rawText, images: draft.files } : null;
  if (conversation.id === DRAFT_SESSION) {
    if (!conversation.draft?.model) return;
    conversation.pendingCreation = { text, submission, mode: conversation.draft.mode, target: "" };
    responseStates.set(DRAFT_SESSION, { phase: "creating" }); renderResponseStatus();
    composerDrafts.set(DRAFT_SESSION, submission ? rawText : text); syncSubmit(); hideMenu();
    send({ type: "tab_new", model: conversation.draft.model, cwd: conversation.draft.cwd }); return;
  }
  if (conversation.snapshot?.tab === conversation.id && !conversation.busy && turnCount === 0 && /^会话 \d+$/.test(conversation.snapshot.label)) nameFromQuestion(conversation.id, text || "图片对话");
  if (sendUserPrompt(text, conversation.id, submission) && !submission) { composerDrafts.delete(conversation.id); restoreComposer(""); }
});
// 菜单优先处理方向键、Tab 和 Esc；Enter 发送，Shift+Enter 换行，输入法组合期间不提交。
input.addEventListener("keydown", (event) => {
  if (!menu.hidden && (event.key === "ArrowDown" || event.key === "ArrowUp")) { event.preventDefault(); sel = (sel + (event.key === "ArrowDown" ? 1 : -1) + shown.length) % shown.length; drawMenu(); return; }
  if (!menu.hidden && event.key === "Tab") { event.preventDefault(); input.value = "/" + shown[sel][0] + " "; drawMenu(); return; }
  if (event.key === "Escape" && !menu.hidden) { event.stopPropagation(); hideMenu(); return; }
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    if (!menu.hidden && shown[sel] && input.value.trim().length < shown[sel][0].length + 1) input.value = "/" + shown[sel][0];
    $("form").requestSubmit();
  }
});
input.addEventListener("input", () => { input.style.height = "auto"; input.style.height = Math.min(180, input.scrollHeight) + "px"; sel = 0; drawMenu(); });
// 停止发 cancel；模型和模式选择复用 prompt 中的终端命令语义。
$("stop").addEventListener("click", requestStop);
$("model").addEventListener("change", (event) => {
  if (chatUnavailable()) return;
  if (conversation.id === DRAFT_SESSION) { conversation.draft.model = event.target.value; conversation.snapshot.model = event.target.value; }
  else send({ type: "prompt", text: "/model " + event.target.value });
});
$("mode").addEventListener("change", (event) => {
  if (chatUnavailable()) return;
  if (conversation.id === DRAFT_SESSION) { conversation.draft.mode = event.target.value; conversation.snapshot.mode = event.target.value; }
  else send({ type: "prompt", text: "/mode " + event.target.value });
});
// 有待审批且输入框未在编辑非空内容时启用 y/n/a；计划审批禁止 always 快捷键。
document.addEventListener("keydown", (event) => {
  const typing = event.target === input && input.value !== "";
  if (event.key === "Escape" && selectedChild && workspace === "chat") { event.preventDefault(); closeChild(); return; }
  if (workspace === "chat" && visibleApproval() && !typing && !event.ctrlKey && !event.altKey && !event.metaKey) {
    const isPlan = approvals[0].tool === "ExitPlanMode";
    if (event.key === "y") { event.preventDefault(); answer("yes"); return; }
    if (event.key === "n") { event.preventDefault(); answer("no"); return; }
    if (event.key === "a" && !isPlan) { event.preventDefault(); answer("always"); return; }
  }
  if (event.key === "Escape" && workspace === "chat" && conversation.busy) requestStop();
  // Ctrl（浏览器占用 Ctrl+T/W 时可用 Alt）配合 T 新建、W 关闭、1..9 切换。
  if (!(event.ctrlKey || event.altKey) || event.shiftKey) return;
  const key = event.key.toLowerCase();
  if (key === "t") { event.preventDefault(); newTab(); }
  else if (key === "w") { event.preventDefault(); if (conversation.tabs.length > 1) closeTab(conversation.id); }
  else if (/^[1-9]$/.test(key) && conversation.tabs[Number(key) - 1]) { event.preventDefault(); switchTo(conversation.tabs[Number(key) - 1].id); }
});

export {
  disconnectImageSubmissions, hideMenu, input, renderResponseStatus, sendUserPrompt, sharedDraft, syncSubmit, trackResponseEvent,
};
