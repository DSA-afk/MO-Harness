import { token } from "./access.js";
import { el } from "./dom.js";
import { createTaskDetail, formatDuration } from "./background-detail.js";
import { createBackgroundMonitor } from "./background-monitor.js";
import { publishWorld, worldSnapshot } from "./world.js";

// 后台运行在当前工作台挂载一次；局部 ID 查询避免与聊天状态、结果节点冲突。
const root = document.getElementById("background-run");
const composerInput = document.getElementById("input");
const composer = composerInput.closest("form");
const composerHome = composer.parentElement;
const $ = id => root.querySelector("#bg-" + id);
const apiRoot = "/api/background";
let initialized = false, connecting = false;
let context = null, storageKey = "", record = null, task = null;
let resumable = false;
let busy = false, reading = false, timer = null, cursor = 0;
let observing = false, stream = null, retryStreamAt = 0;
let freshRequested = false;
let cancelRequested = false, approvalKey = "", pollError = false;
const seen = new Set(), taskEvents = [], historyEntries = new Map();
let streamReady = false, httpSynced = false;
let artifactLoaded = false, artifactRefreshPending = false;
// 展示、自动查询和可用动作由同一份任务状态决定。
const states = {
  queued: { label: "等待执行", guidance: "确认右侧额度后，可启动任务。", primary: "launch", poll: true, cancel: true },
  running: { label: "正在执行", primary: "pause", poll: true, cancel: true },
  waiting_children: { label: "等待子任务完成", guidance: "子任务返回后，任务会自动继续。", primary: "pause", poll: true, cancel: true },
  waiting_approval: { label: "等待审批", guidance: "请确认待审批的操作，任务才能继续。", primary: "approval-jump", poll: true },
  recovering: { label: "正在核对执行结果", guidance: "系统正在核对上一次执行留下的记录。", poll: true },
  needs_review: { label: "需要人工核对", guidance: "请核对进程和外部影响，记录依据后结案。", primary: "close-review" },
  paused: { label: "本轮已完成，尚未验收", guidance: "本轮输出已保留，可以查看结果或新建任务。", primary: "new", finished: true },
  succeeded: { label: "任务已验收", primary: "new", finished: true },
  failed: { label: "执行失败", primary: "new", finished: true },
  cancelled: { label: "已取消", primary: "new", finished: true },
};
const detailView = createTaskDetail($, states);
const monitorView = createBackgroundMonitor($, api, () => task && record?.taskId
  ? {path: taskPath(), live: !!states[task.status]?.poll} : null);
const primaryIds = ["launch", "pause", "approval-jump", "resume", "close-review", "new"];

function persist() {
  // 在发起写请求之前保存请求身份；网络重试始终复用同一正文和请求键。
  if (record) localStorage.setItem(storageKey, JSON.stringify(record));
  else localStorage.removeItem(storageKey);
}

// 统一附加令牌；写请求失败只报告异常，不能据此认定服务端没有提交。
async function api(path, body, signal) {
  const headers = { Authorization: "Bearer " + token };
  const options = { headers, cache: "no-store", signal };
  if (body !== undefined) {
    options.method = "POST";
    headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const response = await fetch(apiRoot + path, options);
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    const message = response.status === 404
      ? "当前服务尚未加载后台运行入口，请重启工作台后重试。"
      : typeof data?.detail === "string" ? data.detail : "请求失败（HTTP " + response.status + "）";
    throw Object.assign(new Error(message), { status: response.status });
  }
  if (!data) throw new Error("未收到有效回执，请先查询原任务，不要创建另一份提交。");
  return data;
}

function taskPath() {
  return "/sessions/" + encodeURIComponent(record.sessionId) + "/tasks/" + encodeURIComponent(record.taskId);
}

// 正文由聊天区的同一输入框承载。回执未知时只允许重发原快照。
export function composerState() {
  const detail = !!record?.taskId;
  const retry = !!record && !detail;
  return {
    goal: retry ? record.goal : null,
    editable: !record && !busy,
    canSubmit: observing && !!context && !busy && !detail,
    detail, retry,
  };
}

const number = new Intl.NumberFormat("zh-CN");
const timestamp = new Intl.DateTimeFormat("zh-CN", {dateStyle: "short", timeStyle: "short"});
const formatDate = value => Number.isFinite(Date.parse(value)) ? timestamp.format(new Date(value)) : "";
const setText = (node, value) => { if (node.textContent !== value) node.textContent = value; };
const draftMode = () => $("task-form").elements.namedItem("task-acceptance");

function updateDraftSettings() {
  const mode = draftMode().value;
  $("acceptance-file").hidden = mode !== "file";
  $("json-artifact").required = mode === "file";
  $("acceptance-advanced").hidden = mode !== "advanced";
  const requests = $("max-requests").valueAsNumber;
  const tokens = $("token-limit").valueAsNumber;
  const timeout = $("timeout").valueAsNumber;
  const tokenText = tokens > 0 ? number.format(tokens >= 10000 && tokens % 1000 === 0 ? tokens / 10000 : tokens)
    + (tokens >= 10000 && tokens % 1000 === 0 ? " 万 Token" : " Token") : "未填写 Token 上限";
  const timeText = timeout > 0 ? formatDuration(timeout) : "未填写时限";
  setText($("token-hint"), tokenText);
  setText($("timeout-hint"), timeText);
  const acceptance = mode === "file" ? ($("json-artifact").value.trim() ? "检查 JSON 文件" : "待填写 JSON 路径")
    : mode === "advanced" && $("acceptance").value.trim() ? "高级验收条件" : "无验收条件";
  setText($("settings-summary"), [requests > 0 ? number.format(requests) + " 次请求" : "未填写请求上限",
    tokenText, timeText, acceptance].join(" · "));
}

function updateGoalToggle() {
  const title = $("task-title");
  const toggle = $("goal-toggle");
  toggle.hidden = toggle.getAttribute("aria-expanded") !== "true" && title.scrollHeight <= title.clientHeight + 1;
}
if (window.ResizeObserver) new ResizeObserver(updateGoalToggle).observe($("task-title"));
$("goal-toggle").onclick = () => {
  const toggle = $("goal-toggle");
  const expanded = toggle.getAttribute("aria-expanded") === "false";
  toggle.setAttribute("aria-expanded", String(expanded));
  $("task-title").classList.toggle("is-expanded", expanded);
  toggle.textContent = expanded ? "收起目标" : "展开目标";
};

function controls() {
  const detail = !!record?.taskId;
  const state = states[task?.status];
  root.dataset.mode = detail ? "detail" : "draft";
  $("detail-header").hidden = !detail;
  // 有任务 ID 只代表能查询，首次快照到达后才能呈现结果与事件的空状态。
  $("run-details").hidden = !detail || !task;
  $("detail-loading").hidden = !detail || !!task || pollError;
  setText($("task-title"), task?.goal || record?.goal || "新建任务");
  $("submit-status").hidden = !record || detail;
  $("inputs").disabled = !context || !!record || busy;
  if (!detail) updateDraftSettings();

  const canCancel = !cancelRequested && !!(state?.cancel || resumable);
  const primary = cancelRequested && state?.cancel ? null : resumable ? "resume" : state?.primary;
  const focusedAction = primaryIds.find(id => $(id) === document.activeElement);
  for (const id of primaryIds) {
    $(id).hidden = id !== primary;
    $(id).disabled = busy || id !== primary || (reading && ["pause", "resume", "close-review", "new"].includes(id));
  }
  $("launch").textContent = record?.launchRequested && task?.status === "queued" ? "再次请求启动" : "启动执行";
  $("cancel").hidden = !canCancel;
  $("cancel").disabled = busy || !canCancel;
  $("new-more").hidden = !task || primary === "new";
  $("new-more").disabled = busy || reading;
  $("history").disabled = busy || reading || (!!record && !detail);
  $("history-more").disabled = busy || reading;
  $("artifacts").disabled = busy || reading;
  $("approval-jump").disabled ||= !$("approvals").firstElementChild;
  if (detail) {
    updateGoalToggle();
    if (focusedAction && $(focusedAction).hidden) (primary ? $(primary) : $("task-title")).focus({preventScroll: true});
  }

  setText($("identity"), record ? "会话：" + (record.sessionId || "尚未确认") + "\n任务：" + (record.taskId || "提交结果待确认") : "");
  setText($("launch-log"), record?.launchLog || "");
  $("launch-diagnostic").hidden = !record?.launchLog;
  if ($("diagnostic-dialog").open) renderDiagnostic();

  const cancelling = cancelRequested && state?.cancel;
  const status = cancelling ? "已请求取消" : resumable ? "任务已暂停" : state?.label || (task ? "任务状态待确认" : "正在读取任务状态");
  const guidance = cancelling ? "正在等待后台执行安全收尾。"
    : resumable ? "进度已保存。恢复到队列后，可以重新启动。"
    : approvalKey ? "请处理下方待审批的操作。"
    : state?.guidance || "";
  $("status-mark").dataset.status = task?.status || "";
  setText($("status"), status);
  setText($("status-detail"), guidance);
  $("status-detail").hidden = !guidance;
  const timings = detailView.timing(task, streamReady && observing);
  const time = timings.completedAt ? "结束于 " + formatDate(timings.completedAt)
    : timings.elapsed != null ? "已用时 " + formatDuration(timings.elapsed) : "";
  setText($("task-time"), time);
  $("task-time").hidden = !time;

  // 仅收到已认证的快照才说明订阅可用；HTTP 成功只能证明本次查询已同步。
  const live = streamReady ? "online" : pollError || (retryStreamAt && state?.poll) ? "offline" : httpSynced ? "synced" : "connecting";
  $("live").dataset.live = live;
  setText($("live"), {online: "实时更新中", offline: "已断线，重试中", synced: "状态已同步", connecting: "正在连接"}[live]);
  $("approvals").querySelectorAll(".actions button").forEach(button => {
    button.disabled = busy || cancelRequested || !["running", "waiting_children", "waiting_approval"].includes(task?.status);
  });
  root.dispatchEvent(new Event("composerstatechange"));
}

function approvalSummary(question) {
  const input = question.tool_input || {};
  const path = input.file_path || input.path;
  switch (question.tool_name) {
    case "Write": return ["写入文件" + (typeof path === "string" ? " " + path : ""), "允许后，工具可以创建或覆盖文件。"];
    case "Edit":
    case "MultiEdit": return ["编辑文件" + (typeof path === "string" ? " " + path : ""), "允许后，工具会修改文件内容。"];
    case "Bash": return [typeof input.command === "string" ? input.command : "运行本地命令", "命令可能修改文件或启动进程，请先核对。"];
    case "Read": return ["读取文件" + (typeof path === "string" ? " " + path : ""), "请确认该文件的内容可以交给任务读取。"];
    default: return [typeof input.description === "string" ? input.description : "请求调用 " + question.tool_name, "请先确认操作影响和输入。"];
  }
}

function showApprovals(questions) {
  // 保留相同审批的 DOM 和键盘位置，回答仍按原审批 ID 提交。
  const key = questions.map(q => q.approval_id + ":" + q.input_hash).join("|");
  if (key === approvalKey) return;
  approvalKey = key;
  const panel = $("approvals");
  const focused = panel.contains(document.activeElement);
  panel.replaceChildren();
  for (const question of questions) {
    const section = el("section", "task-approval");
    const title = el("h3", null, "需要审批 · " + question.tool_name);
    title.tabIndex = -1;
    const [text, risk] = approvalSummary(question);
    const actions = el("div", "actions");
    for (const [allowed, label] of [[true, "允许本次"], [false, "拒绝本次"]]) {
      addButton(actions, label, () => action(async () => {
        await api(taskPath() + "/approvals/" + encodeURIComponent(question.approval_id), { allowed });
        $("notice").textContent = "审批回答已保存。";
      }));
    }
    const input = el("details", "task-disclosure");
    input.append(el("summary", null, "完整输入 JSON"), el("pre", null, JSON.stringify(question.tool_input, null, 2)));
    section.append(title, el("p", "approval-description", text), el("p", "approval-risk", risk), actions, input);
    panel.append(section);
  }
  if (focused) (panel.querySelector("h3") || $("task-title")).focus();
}
$("approval-jump").onclick = () => {
  const title = $("approvals").querySelector("h3");
  if (!title) return;
  title.scrollIntoView({block: "nearest"});
  title.focus({preventScroll: true});
};

function applySnapshot(snapshot, transport) {
  if (snapshot.task.task_id !== record?.taskId || snapshot.task.session_id !== record.sessionId) return;
  if (transport === "socket") streamReady = true;
  if (transport === "http") httpSynced = true;
  const previousStatus = task?.status;
  const historyItem = historyEntries.get(snapshot.task.task_id) || {};
  task = snapshot.task;
  resumable = snapshot.resumable;
  if (snapshot.limits) record.limits = snapshot.limits;
  if (states[task.status]?.finished || task.status === "needs_review" || (previousStatus === "queued" && task.status !== "queued")) {
    $("notice").textContent = "";
  }
  let fileChanged = false;
  for (const event of snapshot.events) {
    if (seen.has(event.event_id)) continue;
    seen.add(event.event_id);
    taskEvents.push(event);
    if (event.event_type === "background_cancel_requested") cancelRequested = true;
    if (event.event_type.startsWith("file_checkpoint_") || event.event_type.startsWith("file_restore_")) fileChanged = true;
    if (["background_turn_finished", "background_execution_stopped"].includes(event.event_type) &&
        typeof event.payload.text === "string") {
      historyItem.result = event.payload.text.trim().split(/\r?\n/, 1)[0].slice(0, 180);
    }
  }
  historyItem.createdAt = task.created_at;
  historyItem.resumable = resumable;
  historyEntries.set(task.task_id, historyItem);
  detailView.apply({...snapshot, limits: snapshot.limits || record.limits}, {events: taskEvents, connected: streamReady || httpSynced});
  // 当前页处理完成后才推进游标，随后自动续取；审批仍使用快照提供的 ID。
  cursor = snapshot.next_after_seq;
  showApprovals(snapshot.approvals);
  if (fileChanged || previousStatus !== task.status || (!artifactLoaded && !artifactReadRecord)) void refreshArtifactList();
  if (worldSnapshot().connection !== false) {
    const state = snapshot.approvals.length || task.status === "waiting_approval" ? "approval"
      : task.status === "failed" ? "error"
      : ["running", "waiting_children", "recovering"].includes(task.status) ? "running" : "idle";
    publishWorld("background", { taskId: task.task_id, state, status: task.status });
  }
  if (pollError) $("error").textContent = "";
  pollError = false;
  controls();
  if (previousStatus !== task.status) monitorView.taskChanged();
}

function disconnectStream() {
  const active = stream;
  stream = null;
  streamReady = httpSynced = false;
  if (active) active.close();
  publishWorld("background", null);
}

function subscribe() {
  if (stream) {
    if (stream.readyState === WebSocket.OPEN) stream.send("refresh");
    return true;
  }
  if (!window.WebSocket || Date.now() < retryStreamAt) return false;
  const url = new URL(apiRoot + taskPath() + "/subscribe", location.href);
  url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
  let active;
  try { active = new WebSocket(url); }
  catch { retryStreamAt = Date.now() + 5000; return false; }
  stream = active;
  // 首帧认证后才接收任务内容。连接失败期间 HTTP 仍从已显示的游标取同一份快照。
  const handshake = setTimeout(() => { if (stream === active) active.close(); }, 5000);
  active.onopen = () => {
    if (stream === active) active.send(JSON.stringify({token, after_seq: cursor}));
  };
  active.onmessage = event => {
    if (stream !== active) return;
    clearTimeout(handshake);
    try { applySnapshot(JSON.parse(event.data), "socket"); }
    catch { active.close(); }
  };
  active.onclose = () => {
    clearTimeout(handshake);
    if (stream !== active) return;
    stream = null;
    streamReady = false;
    publishWorld("background", null);
    retryStreamAt = Date.now() + 5000;
    controls();
    refresh();
  };
  return true;
}

async function refresh() {
  if (!observing || busy || reading || !record?.taskId) return;
  clearTimeout(timer);
  if (subscribe()) return;
  const path = taskPath();
  reading = true;
  let again = true;
  controls();
  try {
    const snapshot = await api(path + "/snapshot?after_seq=" + cursor);
    if (!observing || !record?.taskId || path !== taskPath()) return;
    applySnapshot(snapshot, "http");
    again = states[task.status]?.poll || snapshot.events.length === 100;
  } catch (error) {
    if (!observing || !record?.taskId || path !== taskPath()) return;
    pollError = true;
    httpSynced = false;
    publishWorld("background", null);
    $("error").textContent = "查询中断：" + error.message + " 页面会继续尝试查询。";
  } finally {
    reading = false;
    controls();
    if (observing && record?.taskId && (again || path !== taskPath())) timer = setTimeout(refresh, 1500);
  }
}

// 串行处理本页写操作；可与只读查询并行，最终有效性仍由服务端检查。
async function action(operation) {
  if (busy) return;
  clearTimeout(timer);
  busy = true;
  pollError = false;
  $("error").textContent = "";
  controls();
  try {
    return await operation();
  } catch (error) {
    $("error").textContent = error.message;
  } finally {
    busy = false;
    applyFreshRequest();
    controls();
    await refresh();
  }
}

// 输入只更新本页参数展示，不创建任务或触发模型请求。
$("task-form").addEventListener("input", controls);
$("task-form").onsubmit = event => {
  event.preventDefault();
};

export async function submitGoal(text) {
  if (!composerState().canSubmit || (!record && !text.trim())) return false;
  if (!record && !$("task-form").checkValidity()) {
    $("draft-editor").open = true;
    $("task-form").reportValidity();
    return false;
  }
  const accepted = await action(async () => {
    if (!record) {
      const limits = {
        max_requests: Number($("max-requests").value),
        token_limit: Number($("token-limit").value),
        timeout: Number($("timeout").value),
      };
      if (!Object.values(limits).every(n => Number.isSafeInteger(n) && n > 0)) {
        $("draft-editor").open = true;
        throw new Error("请填写任务正文和正整数执行限额。");
      }
      // 界面选择只决定新请求的验收表示；已有 record 重试不重新读取表单。
      const mode = draftMode().value;
      const spec = mode === "advanced" ? $("acceptance").value.trim() : "";
      const artifact = mode === "file" ? $("json-artifact").value.trim() : "";
      const fields = mode === "file" ? $("json-fields").value.split(/\r?\n/).map(field => field.trim()).filter(Boolean) : [];
      let acceptanceSpec = null;
      if (mode === "file" && !artifact) throw new Error("请填写用于验收的 JSON 文件路径。");
      if (spec) {
        $("draft-editor").open = true;
        try { acceptanceSpec = JSON.parse(spec); }
        catch { throw new Error("验收条件需要有效的 JSON。"); }
        if (!acceptanceSpec || !Array.isArray(acceptanceSpec.checks)) throw new Error("验收条件需要 checks 数组。");
      }
      if (artifact && fields.length) acceptanceSpec = {checks: [{id: "report", kind: "json", path: artifact, fields}]};
      record = {
        version: 1, requestKey: crypto.randomUUID(), goal: text, limits,
        declaredLimits: true, acceptanceSpec,
        jsonArtifactPath: acceptanceSpec ? null : artifact || null,
        allowChildArtifacts: $("child-artifacts").checked,
      };
    }
    persist();
    if (!record.sessionId) {
      const session = await api("/sessions", {});
      record.sessionId = session.session_id;
      persist();
    }
    let submitted;
    try {
      submitted = await api("/sessions/" + encodeURIComponent(record.sessionId) + "/tasks", {
        goal: record.goal, request_key: record.requestKey,
        json_artifact_path: record.jsonArtifactPath ?? null,
        acceptance_spec: record.acceptanceSpec ?? null,
        execution_limits: record.declaredLimits ? record.limits : null,
        allow_child_artifacts: record.allowChildArtifacts === true,
      });
    } catch (error) {
      // 明确的表单校验拒绝可以更正，网络异常仍复用原请求快照。
      if (error.status === 400 || error.status === 422) {
        record = null;
        persist();
        $("draft-editor").open = true;
      }
      throw error;
    }
    record.taskId = submitted.task.task_id;
    persist();
    $("notice").textContent = "任务已保存。确认执行限额后，点击“启动执行”。";
    return true;
  });
  return accepted === true;
}

$("launch").onclick = () => action(async () => {
  // 旧任务可能在另一个客户端提交且从未启动。没有历史预算时由操作者明确给出首次限额。
  if (!record.limits) {
    const limits = {};
    for (const [field, label] of [["max_requests","最多模型请求"], ["token_limit","Token 额度"], ["timeout","时限（秒）"]]) {
      const answer = window.prompt("此旧任务尚未登记执行额度。请输入" + label);
      if (answer === null) return;
      const n = Number(answer);
      if (!Number.isSafeInteger(n) || n <= 0) throw new Error("执行额度须为正整数。");
      limits[field] = n;
    }
    record.limits = limits;
    persist();
  }
  const receipt = await api(taskPath() + "/start", record.limits);
  record.launchRequested = true;
  record.launchLog = receipt.log;
  persist();
  if (task?.status === "queued") $("notice").textContent = "已请求启动，等待后台开始执行。";
});
$("cancel").onclick = () => action(async () => {
  $("more-panel").open = false;
  moreTrigger.focus();
  record.cancelKey ||= crypto.randomUUID();
  persist();
  await api(taskPath() + "/cancel", { request_key: record.cancelKey });
  cancelRequested = true;
  $("notice").textContent = "取消请求已保存。";
});
function newTask() {
  if (busy || reading || !clearObservation()) return;
  root.closest(".chat").scrollTop = 0;
  composerInput.focus();
}
$("new").onclick = newTask;
$("new-more").onclick = newTask;

function clearObservation() {
  // 这里只清除浏览器正在查看的引用，历史记录仍由服务端保存。
  try { localStorage.removeItem(storageKey); }
  catch (error) { $("error").textContent = error.message; return false; }
  clearTimeout(timer);
  disconnectStream();
  retryStreamAt = 0;
  record = task = null;
  cursor = 0;
  cancelRequested = false;
  approvalKey = "";
  seen.clear();
  taskEvents.length = 0;
  detailView.reset();
  monitorView.resetTask();
  $("approvals").replaceChildren();
  $("notice").textContent = "";
  $("error").textContent = "";
  $("task-form").reset();
  $("draft-editor").open = false;
  $("more-panel").open = false;
  $("goal-toggle").setAttribute("aria-expanded", "false");
  $("goal-toggle").textContent = "展开目标";
  $("task-title").classList.remove("is-expanded");
  resumable = false;
  artifactLoaded = false;
  artifactFingerprint = "";
  $("files").replaceChildren();
  $("file-count").hidden = true;
  $("artifacts").hidden = true;
  artifactRefreshPending = false;
  controls();
  return true;
}

function addButton(parent, text, fn) {
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = text;
  button.onclick = fn;
  parent.append(button);
  return button;
}

const dialogOpeners = new WeakMap();
const moreTrigger = $("more-panel").querySelector("summary");

function openTaskDialog(id, opener) {
  const dialog = $(id);
  if (dialog.open) return false;
  if ($("more-panel").contains(opener)) {
    $("more-panel").open = false;
    opener = moreTrigger;
  }
  dialogOpeners.set(dialog, opener);
  dialog.showModal();
  return true;
}

for (const id of ["history-dialog", "diagnostic-dialog"]) {
  const dialog = $(id);
  dialog.querySelector(".task-dialog-close").onclick = () => dialog.close();
  dialog.addEventListener("close", () => {
    const opener = dialogOpeners.get(dialog);
    if (observing && opener?.getClientRects().length) opener.focus();
  });
}

document.addEventListener("click", event => {
  if ($("more-panel").open && !$("more-panel").contains(event.target)) $("more-panel").open = false;
});
$("more-panel").addEventListener("keydown", event => {
  if (event.key !== "Escape" || !$("more-panel").open) return;
  event.stopPropagation();
  $("more-panel").open = false;
  moreTrigger.focus();
});
function renderDiagnostic() {
  const state = task ? {status: task.status, version: task.version} : {};
  const details = {...state, ...detailView.diagnostics()};
  for (const [key, value] of Object.entries(details)) if (value == null || (Array.isArray(value) && !value.length)) delete details[key];
  setText($("diagnostic-extra"), Object.keys(details).length ? JSON.stringify(details, null, 2) : "");
  $("diagnostic-extra").hidden = !$("diagnostic-extra").textContent;
}
$("diagnostic").onclick = event => {
  $("copy-status").textContent = "";
  renderDiagnostic();
  openTaskDialog("diagnostic-dialog", event.currentTarget);
};
$("copy-diagnostic").onclick = async () => {
  const fields = [$("identity"), $("launch-log"), $("diagnostic-extra")];
  const content = fields.map(node => node.textContent).filter(Boolean).join("\n\n");
  try {
    await navigator.clipboard.writeText(content);
    $("copy-status").textContent = "已复制";
  } catch {
    const range = document.createRange();
    range.selectNodeContents($("diagnostic-extra").hidden ? $("identity") : $("diagnostic-dialog").querySelector(".task-diagnostic"));
    const selection = getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    $("copy-status").textContent = "自动复制不可用，可以手动复制所选内容。";
  }
};

async function historyPage(offset, moveFocus = false) {
  const panel = $("history-list");
  panel.replaceChildren(el("p", "empty-note", "正在读取历史任务…"));
  let data;
  try { data = await api("/tasks?offset=" + offset); }
  catch (error) {
    panel.replaceChildren(el("p", "task-failure", error.message));
    const retry = addButton(panel, "重新读取", () => historyPage(offset, true));
    if (moveFocus && $("history-dialog").open) retry.focus();
    return;
  }
  if (!$("history-dialog").open) return;
  panel.replaceChildren();
  for (const item of data.tasks) {
    const button = addButton(panel, "", () => {
      if (busy || reading || (record && !record.taskId)) return;
      if (!record && composerInput.value.trim() && !window.confirm("放弃当前草稿并打开历史任务？")) return;
      const discardGoal = !record && composerInput.value.trim();
      if (!clearObservation()) return;
      if (discardGoal) {
        composerInput.value = "";
        composerInput.dispatchEvent(new Event("input"));
      }
      dialogOpeners.delete($("history-dialog"));
      $("history-dialog").close();
      record = {version: 1, historical: true, taskId: item.task_id, sessionId: item.session_id,
                goal: item.goal, limits: null};
      persist();
      controls();
      $("task-title").focus();
      refresh();
    });
    button.className = "history-item";
    const mark = el("span", "state-mark");
    mark.dataset.status = item.status;
    mark.setAttribute("aria-hidden", "true");
    const metadata = historyEntries.get(item.task_id);
    const text = el("span", "history-main");
    const goal = el("span", "history-goal", item.goal);
    goal.title = item.goal;
    const historyStatus = item.status === "paused" && metadata?.resumable !== false
      ? (metadata?.resumable ? "任务已暂停" : "尚未验收") : states[item.status]?.label;
    text.append(goal, el("span", "history-meta", historyStatus || "状态待确认"));
    if (metadata?.result) text.append(el("span", "history-result", metadata.result));
    button.append(mark, text);
    if (metadata?.createdAt) {
      const time = el("time", "history-time", formatDate(metadata.createdAt));
      time.dateTime = metadata.createdAt;
      button.append(time);
    }
  }
  if (!data.tasks.length) panel.append(el("p", "empty-note", "暂无历史任务"));
  if (offset > 0 || data.more) {
    const pages = el("div", "task-dialog-actions");
    if (offset > 0) addButton(pages, "上一页", () => historyPage(offset - 50, true));
    if (data.more) addButton(pages, "下一页", () => historyPage(offset + 50, true));
    panel.append(pages);
  }
  if (moveFocus) panel.querySelector("button")?.focus();
}

for (const id of ["history", "history-more"]) {
  $(id).onclick = event => {
    if (openTaskDialog("history-dialog", event.currentTarget)) void historyPage(0);
  };
}

for (const [id, command] of [["pause", "pause"], ["resume", "resume"], ["close-review", "close_review"]]) {
  $(id).onclick = () => action(async () => {
    const note = command === "close_review" ? window.prompt("确认已核对进程及外部影响，并将任务结束为失败。请输入核对依据。") : "";
    if (command === "close_review" && !note?.trim()) return;
    const identity = [command, task.version, note];
    if (JSON.stringify(record.control?.identity) !== JSON.stringify(identity))
      record.control = {identity, key: crypto.randomUUID()};
    persist();
    await api(taskPath() + "/control/" + command, {request_key: record.control.key, version: task.version, note});
    $("notice").textContent = command === "resume" ? "已恢复到队列，可点击启动执行。" : "控制请求已保存。";
  });
}

const artifactStates = {
  prepared: "写入尚未确认", written: "已写入", restoring: "回退待核对",
  restored: "已回退", failed: "操作失败",
};
let artifactFingerprint = "", artifactReadRecord = null;

async function refreshArtifactList(force = false) {
  if (!record?.taskId) return;
  const currentRecord = record;
  const base = taskPath();
  if (artifactReadRecord === currentRecord) { artifactRefreshPending = true; return; }
  artifactReadRecord = currentRecord;
  if (!artifactLoaded) $("files").replaceChildren(el("p", "empty-note", "正在读取文件…"));
  try {
    const {artifacts} = await api(base + "/artifacts");
    if (record !== currentRecord) return;
    artifactLoaded = true;
    const finished = !!states[task?.status]?.finished;
    // 文件名取同一调用 ID 的真实检查点事件，旧记录没有路径时再由预览确认。
    const paths = artifacts.map(file => detailView.artifactPath(file.invocation_id));
    const fingerprint = JSON.stringify([artifacts, paths, finished]);
    $("file-count").textContent = String(artifacts.length);
    $("file-count").hidden = false;
    $("artifacts").hidden = true;
    if (!force && fingerprint === artifactFingerprint) return;
    artifactFingerprint = fingerprint;
    renderArtifactList(base, artifacts, paths, finished);
  } catch (error) {
    if (record !== currentRecord) return;
    if (!artifactLoaded) $("files").replaceChildren(el("p", "empty-note", "暂时无法读取文件和回退点。"));
    $("artifacts").hidden = false;
    if (force) $("error").textContent = error.message;
  } finally {
    if (artifactReadRecord === currentRecord) {
      artifactReadRecord = null;
      if (artifactRefreshPending) {
        artifactRefreshPending = false;
        void refreshArtifactList();
      }
    }
  }
}

function renderArtifactList(base, artifacts, paths, finished) {
  const panel = $("files");
  panel.replaceChildren();
  if (!artifacts.length) {
    panel.append(el("p", "empty-note", "本任务没有受控文件写入"));
    return;
  }
  const selection = new Set();
  artifacts.forEach((file, index) => {
    const group = el("div", "task-file");
    const pathLabel = paths[index];
    const fileName = pathLabel ? pathLabel.split(/[\\/]/).pop() : "文件检查点";
    const title = el("strong", "task-file-name", fileName);
    title.title = pathLabel || "";
    const state = el("span", "task-file-state", artifactStates[file.state] || "状态待确认");
    const row = el("div", "task-file-actions");
    group.append(title, state, row);
    panel.append(group);
    if (artifacts.length > 1 && finished) {
      const label = el("label", "child-artifacts"), box = el("input");
      box.type = "checkbox";
      box.onchange = () => box.checked ? selection.add(file.invocation_id) : selection.delete(file.invocation_id);
      label.append(box, "加入回退清单");
      group.append(label);
    }
    // 回退前先从服务端取得当前状态，提交时仍由原接口复核哈希和权限。
    const path = base + "/rewinds/" + encodeURIComponent(file.invocation_id);
    addButton(row, "预览 " + fileName, () => action(async () => {
      const preview = await api(path + "/preview", {});
      const summary = el("p", null, preview.relative_path + " · " + (preview.can_restore ? "可回退" : "当前不可回退"));
      summary.tabIndex = -1;
      row.replaceChildren(summary);
      summary.focus();
      if (preview.state === "restoring" && finished) {
        for (const [state, matches, label] of [["restored", preview.matches_before, "确认已回退"],
                                               ["written", preview.matches_current, "确认仍为写后内容"]]) {
          if (matches) addButton(row, label, () => action(async () => {
            const note = window.prompt("请记录现场核对依据。此操作只登记确认结论。");
            if (!note?.trim()) return;
            const result = await api(path + "/reconcile", {started_seq: preview.restore_started_seq, observed: state, note});
            $("notice").textContent = result.relative_path + " · " + (artifactStates[result.state] || "已保存核对结果");
            await refreshArtifactList();
          }));
        }
      }
      if (preview.can_restore && finished) addButton(row, "回退此文件", () => action(async () => {
        if (!window.confirm("将 " + preview.relative_path + " 恢复到这次写入前的状态？")) return;
        const result = await api(path, {});
        $("notice").textContent = result.relative_path + " · " + (artifactStates[result.state] || "回退结果已记录");
        await refreshArtifactList();
      }));
    }));
  });
  if (artifacts.length > 1 && finished) addButton(panel, "预览并回退所选文件", () => action(async () => {
    if (!selection.size) throw new Error("请先选择需要回退的写入。");
    const body = {invocation_ids: [...selection]};
    const list = await api(base + "/rewind-selection/preview", body);
    const paths = list.map(item => item.relative_path + " · " + (artifactStates[item.state] || "回退状态待确认"));
    if (!window.confirm("按以下顺序逐项回退，遇到冲突时停止：\n" + paths.join("\n"))) return;
    const results = await api(base + "/rewind-selection", body);
    $("notice").textContent = results.map(item => item.relative_path + " · " + (artifactStates[item.state] || "回退结果已记录")).join("\n");
    await refreshArtifactList();
  }));
}
$("artifacts").onclick = () => refreshArtifactList(true);

// 恢复原引用后只读状态和事件，不自动提交、启动或回答审批。
async function boot(enable = false) {
  if (connecting) return;
  const moveFocus = $("availability").contains(document.activeElement);
  connecting = true;
  $("retry").disabled = true;
  $("enable").disabled = true;
  $("enable").textContent = enable ? "正在启用…" : "启用后台运行";
  $("availability-title").textContent = enable ? "正在启用后台运行" : "正在连接后台运行";
  $("availability-message").textContent = "";
  controls();
  try {
    if (!token) throw new Error("缺少访问凭证，请从当前 Web 工作台打开后台任务。");
    const current = await api(enable ? "/enable" : "/context", enable ? {} : undefined);
    if (current.enabled === false) {
      context = null;
      controls();
      $("availability").hidden = false;
      $("workspace").hidden = true;
      root.dataset.ready = "disabled";
      $("availability-title").textContent = "后台运行尚未启用";
      $("enable").hidden = false;
      $("retry").hidden = true;
      return;
    }
    context = current;
    $("context-cwd").textContent = context.cwd;
    $("context-cwd").title = context.cwd;
    $("context-model").textContent = context.model_id;
    // 库、工作目录及模型分别参与本地引用范围，防止换库后误套另一条任务。
    storageKey = "mo-background:" + JSON.stringify([context.database_key, context.cwd, context.model_id]);
    record = JSON.parse(localStorage.getItem(storageKey) || "null");
    if (record) {
      if (record.version !== 1 || (!record.requestKey && !(record.historical && record.taskId)) || !record.goal || (!record.limits && !record.historical)) {
        throw new Error("本地任务引用无效，未自动创建或执行任务。");
      }
      $("json-artifact").value = record.jsonArtifactPath ?? "";
      $("acceptance").value = record.acceptanceSpec ? JSON.stringify(record.acceptanceSpec, null, 2) : "";
      draftMode().value = record.acceptanceSpec ? "advanced" : record.jsonArtifactPath ? "file" : "none";
      $("child-artifacts").checked = record.allowChildArtifacts === true;
      if (record.limits) {
        $("max-requests").value = record.limits.max_requests;
        $("token-limit").value = record.limits.token_limit;
        $("timeout").value = record.limits.timeout;
      }
    }
    $("availability").hidden = true;
    $("workspace").hidden = false;
    $("enable").hidden = true;
    $("retry").hidden = true;
    root.dataset.ready = "ready";
    applyFreshRequest();
    controls();
    await refresh();
    if (observing && moveFocus && !record) composerInput.focus();
  } catch (error) {
    context = null;
    controls();
    $("availability").hidden = false;
    $("workspace").hidden = true;
    root.dataset.ready = "unavailable";
    $("availability-title").textContent = enable ? "后台运行启用未确认" : "暂时无法连接后台运行";
    $("availability-message").textContent = error.message;
    $("enable").hidden = !enable || error.status === 404;
    $("retry").hidden = false;
  } finally {
    connecting = false;
    $("retry").disabled = false;
    $("enable").disabled = false;
    $("enable").textContent = "启用后台运行";
  }
}
$("retry").onclick = () => boot();
$("enable").onclick = () => boot(true);
// 首次进入模块只读取上下文及原任务；切换会话、文件或扩展不会重建或启动执行器。
// 等待原操作的回执再切换身份。尚无回执的提交必须保留，原已登记任务仍可从历史中打开。
function applyFreshRequest() {
  if (!freshRequested || !observing || !context || busy) return;
  freshRequested = false;
  if (!record || record.taskId) clearObservation();
}

export function open({fresh = false} = {}) {
  observing = true;
  monitorView.open();
  $("composer-slot").append(composer);
  if (fresh && !(record && !record.taskId)) freshRequested = true;
  if (!initialized) { initialized = true; boot(); }
  else {
    applyFreshRequest();
    controls();
    refresh();
  }
}

export function close() {
  observing = false;
  monitorView.close();
  $("history-dialog").close();
  $("diagnostic-dialog").close();
  $("more-panel").open = false;
  composerHome.append(composer);
  clearTimeout(timer);
  disconnectStream();
}

export function canReload() {
  // 工作台热刷新不能打断写请求、待回答审批，或丢失尚未提交的表单编辑。
  const edited = !record && ((observing && !!composerInput.value) || [...$("task-form").querySelectorAll("input,textarea")].some(node =>
    ["checkbox", "radio"].includes(node.type) ? node.checked !== node.defaultChecked : node.value !== node.defaultValue
  ));
  return !connecting && !busy && !approvalKey && !edited;
}
