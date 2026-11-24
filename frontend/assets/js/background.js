import { token } from "./access.js";

// 后台运行在当前工作台挂载一次；局部 ID 查询避免与聊天状态、结果节点冲突。
const root = document.getElementById("background-run");
const $ = id => root.querySelector("#bg-" + id);
const apiRoot = "/api/background";
let initialized = false, connecting = false;
let context = null, storageKey = "", record = null, task = null;
let resumable = false;
let busy = false, reading = false, timer = null, cursor = 0;
let cancelRequested = false, approvalKey = "", pollError = false;
const seen = new Set();
// 父任务让槽后仍会被子任务唤醒，同一状态定义决定展示、轮询和取消入口。
const states = {
  queued: { label: "已提交，等待执行", poll: true, cancel: true },
  running: { label: "正在执行", poll: true, cancel: true },
  waiting_children: { label: "等待子任务完成", poll: true, cancel: true },
  waiting_approval: { label: "等待审批", poll: true },
  recovering: { label: "正在核对执行结果", poll: true },
  needs_review: { label: "需要人工核对，不能在此重跑" },
  paused: { label: "本轮已结束", finished: true },
  succeeded: { label: "任务已验收", finished: true },
  failed: { label: "执行失败", finished: true },
  cancelled: { label: "取消已完成", finished: true },
};
const eventNames = {
  task_submitted: "任务已提交", task_queued: "任务已入队",
  background_worker_claimed: "Worker 已领取任务",
  background_execution_granted: "执行者已领取",
  background_request_reserved: "已预留模型请求额度",
  background_request_usage: "已记录模型用量",
  background_attention_required: "需要人工关注",
  background_cancel_requested: "已保存取消请求",
  background_cancel_observed: "执行者已观察到取消",
  background_cancel_completed: "取消已完成",
  background_turn_finished: "本轮已结束",
  task_succeeded: "产物验收通过",
  background_acceptance_failed: "产物验收未通过",
  background_execution_stopped: "执行已停止",
  tool_proposed: "工具调用已提出", tool_input_saved: "工具输入已保存",
  tool_policy_checked: "已复核工具权限",
  tool_approval_requested: "已发起工具审批", tool_approval_completed: "工具审批已完成",
  tool_authorized: "工具调用已授权", tool_running: "工具进入执行",
  file_checkpoint_prepared: "文件检查点已准备", file_checkpoint_written: "文件检查点已写入",
  tool_result_saved: "工具结果已保存",
  tool_posttool_started: "后置处理已开始", tool_posttool_completed: "后置处理已完成",
};

function persist() {
  // 在发起写请求之前保存请求身份；网络重试始终复用同一正文和请求键。
  if (record) localStorage.setItem(storageKey, JSON.stringify(record));
  else localStorage.removeItem(storageKey);
}

// 统一附加令牌；写请求失败只报告异常，不能据此认定服务端没有提交。
async function api(path, body) {
  const headers = { Authorization: "Bearer " + token };
  const options = { headers, cache: "no-store" };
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

// 任务登记后改用摘要和属性行；原表单仅在新建／提交待确认时展示。
function controls() {
  const blocked = busy;
  const detail = !!record?.taskId;
  const state = states[task?.status];
  root.dataset.mode = detail ? "detail" : "draft";
  $("draft-editor").hidden = detail;
  $("run-details").hidden = !detail;
  $("task-title").textContent = task?.goal || record?.goal || "新建任务";
  $("inputs").disabled = !context || !!record || blocked;
  $("submit").disabled = !context || blocked || detail;
  $("submit").textContent = record && !detail ? "重试原提交" : "提交任务";
  $("submit").classList.toggle("primary", !detail);
  $("launch").disabled = blocked || task?.status !== "queued" || cancelRequested;
  $("launch").textContent = record?.launchRequested && task?.status === "queued" ? "再次请求启动" : "启动执行";
  $("cancel").disabled = blocked || cancelRequested || !state?.cancel;
  $("pause").hidden = !["queued","running","waiting_children"].includes(task?.status);
  $("resume").hidden = !resumable;
  $("close-review").hidden = task?.status !== "needs_review";
  for (const id of ["pause", "resume", "close-review", "artifacts", "history"]) $(id).disabled = blocked || reading;
  $("refresh").disabled = blocked || reading || !detail;
  $("new").disabled = blocked || reading || !state?.finished;
  $("new").classList.toggle("primary", !!state?.finished);
  $("identity").textContent = record
    ? "会话：" + (record.sessionId || "尚未确认") + "\n任务：" + (record.taskId || "提交结果待确认")
    : "尚未提交任务";
  const status = cancelRequested && state?.cancel
    ? "取消已请求，等待执行者收尾" : task ? state?.label || task.status
    : detail ? "正在读取任务状态" : record ? "提交结果待确认，可重试原提交" : "尚未提交任务";
  $("status").textContent = status;
  $("status-detail").hidden = task?.status !== "paused";
  // 额度来自原请求快照；新建时读取当前输入，展示切换不重建提交身份。
  $("meta-requests").textContent = record?.limits?.max_requests ?? $("max-requests").value;
  $("meta-tokens").textContent = record?.limits?.token_limit ?? $("token-limit").value;
  $("meta-timeout").textContent = record?.limits?.timeout ?? $("timeout").value;
  $("launch-log").textContent = record?.launchLog || "";
  $("launch-diagnostic").hidden = !record?.launchLog;
  $("events-empty").hidden = seen.size > 0;
  $("approvals").querySelectorAll("button").forEach(button => {
    button.disabled = blocked || cancelRequested || !["running", "waiting_children", "waiting_approval"].includes(task?.status);
  });
}

function showApprovals(questions) {
  // 相同审批不重建 DOM，轮询期间保留键盘焦点；回答始终绑定稳定审批 ID。
  const key = questions.map(q => q.approval_id + ":" + q.input_hash).join("|");
  if (key === approvalKey) return;
  approvalKey = key;
  $("approvals").replaceChildren();
  for (const question of questions) {
    const section = document.createElement("section");
    const title = document.createElement("h3");
    title.textContent = "需要确认：" + question.tool_name;
    const input = document.createElement("pre");
    input.textContent = JSON.stringify(question.tool_input, null, 2);
    const actions = document.createElement("div");
    actions.className = "actions";
    for (const [allowed, label] of [[true, "允许本次"], [false, "拒绝本次"]]) {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = label;
      button.onclick = () => action(async () => {
        await api(taskPath() + "/approvals/" + encodeURIComponent(question.approval_id), { allowed });
        $("notice").textContent = "审批回答已保存，执行器将继续复核当前权限。";
      });
      actions.append(button);
    }
    section.append(title, input, actions);
    $("approvals").append(section);
  }
}

async function refresh() {
  if (busy || reading || !record?.taskId) return;
  clearTimeout(timer);
  reading = true;
  let again = true;
  controls();
  try {
    const snapshot = await api(taskPath() + "/snapshot?after_seq=" + cursor);
    task = snapshot.task;
    resumable = snapshot.resumable;
    $("children").textContent = (snapshot.children || []).map(child =>
      child.task_id + " · " + (states[child.status]?.label || child.status)).join("\n");
    // 终态及待核对状态不再保留“将继续执行”的过程提示，状态以持久事实为准。
    if (states[task.status]?.finished || task.status === "needs_review") $("notice").textContent = "";
    for (const event of snapshot.events) {
      if (seen.has(event.event_id)) continue;
      seen.add(event.event_id);
      // 标签和发生时间分列展示；仍保留每条真实事件、原 seq 和稳定 ID。
      const row = document.createElement("li");
      const label = document.createElement("span");
      label.className = "event-label";
      label.textContent = "#" + event.seq + " · " + (eventNames[event.event_type] || event.event_type);
      // 验收详情使用程序持久化的字段，随原任务事件游标恢复。
      if (event.event_type === "background_paused_at_boundary") {
        label.textContent += " · 已保存本轮进度";
      } else if (event.event_type === "background_acceptance_failed") {
        label.textContent += " · " + event.payload.reason;
      } else if (event.event_type === "task_succeeded") {
        label.textContent += " · " + event.payload.path;
      }
      label.title = event.event_type;
      const time = document.createElement("time");
      time.dateTime = event.occurred_at;
      time.title = event.occurred_at;
      time.textContent = new Date(event.occurred_at).toLocaleString();
      row.append(label, time);
      $("events").append(row);
      if (event.event_type === "background_cancel_requested") cancelRequested = true;
      const result = event.event_type === "background_turn_finished" || event.event_type === "background_execution_stopped"
        ? event.payload : event.payload.result;
      if (typeof result?.text === "string") $("result").textContent = result.text || "本次执行没有返回正文。";
    }
    // 当前页处理完成后才推进游标；刷新页面从零重建，不自动重发写请求。
    cursor = snapshot.next_after_seq;
    showApprovals(snapshot.approvals);
    again = states[task.status]?.poll || snapshot.events.length === 100;
    if (pollError) $("error").textContent = "";
    pollError = false;
  } catch (error) {
    pollError = true;
    $("error").textContent = "查询中断：" + error.message + " 页面会继续尝试查询。";
  } finally {
    reading = false;
    controls();
    if (again) timer = setTimeout(refresh, 1500);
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
    await operation();
  } catch (error) {
    $("error").textContent = error.message;
  } finally {
    busy = false;
    controls();
    await refresh();
  }
}

// 输入只更新本页参数展示，不创建任务或触发模型请求。
$("task-form").addEventListener("input", controls);
$("task-form").onsubmit = event => {
  event.preventDefault();
  action(async () => {
    if (!record) {
      const limits = {
        max_requests: Number($("max-requests").value),
        token_limit: Number($("token-limit").value),
        timeout: Number($("timeout").value),
      };
      if (!$("goal").value.trim() || !Object.values(limits).every(n => Number.isSafeInteger(n) && n > 0)) {
        throw new Error("请填写任务正文和正整数执行限额。");
      }
      record = {
        version: 1, requestKey: crypto.randomUUID(), goal: $("goal").value, limits,
        jsonArtifactPath: $("json-artifact").value.trim() || null,
        allowChildArtifacts: $("child-artifacts").checked,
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
        allow_child_artifacts: record.allowChildArtifacts === true,
        allow_child_artifacts: record.allowChildArtifacts === true,
      });
    } catch (error) {
      // 明确的表单校验拒绝可以更正，网络异常仍复用原请求快照。
      if (error.status === 400) {
        record = null;
        persist();
      }
      throw error;
    }
    record.taskId = submitted.task.task_id;
    persist();
    $("notice").textContent = "任务已保存。确认执行限额后，点击“启动执行”。";
  });
};

$("launch").onclick = () => action(async () => {
  const receipt = await api(taskPath() + "/start", record.limits);
  record.launchRequested = true;
  record.launchLog = receipt.log;
  persist();
  $("notice").textContent = "启动请求已发出；是否领取成功，以持久状态和事件为准。";
});
$("cancel").onclick = () => action(async () => {
  record.cancelKey ||= crypto.randomUUID();
  persist();
  await api(taskPath() + "/cancel", { request_key: record.cancelKey });
  cancelRequested = true;
  $("notice").textContent = "取消请求已保存，正在等待执行者核对并收尾。";
});
$("refresh").onclick = () => { $("error").textContent = ""; refresh(); };
$("new").onclick = () => {
  if (busy || reading || !states[task?.status]?.finished) return;
  clearObservation();
  $("goal").focus();
};

function clearObservation() {
  clearTimeout(timer);
  // 只清除本页当前引用，不删除服务端任务、事件、转录或产物。
  try { localStorage.removeItem(storageKey); }
  catch (error) { $("error").textContent = error.message; return; }
  record = task = null;
  cursor = 0;
  cancelRequested = false;
  approvalKey = "";
  seen.clear();
  $("approvals").replaceChildren();
  $("events").replaceChildren();
  $("result").textContent = "执行结果将在这里显示。";
  $("notice").textContent = "";
  $("error").textContent = "";
  $("task-form").reset();
  $("draft-editor").open = true;
  controls();
  resumable = false;
  $("files").replaceChildren();
  $("children").textContent = "";
  $("history-list").hidden = true;
  controls();
}

function addButton(parent, text, fn) {
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = text;
  button.onclick = fn;
  parent.append(button);
  return button;
}

async function historyPage(offset) {
  const data = await api("/tasks?offset=" + offset);
  const panel = $("history-list");
  panel.replaceChildren();
  panel.hidden = false;
  for (const item of data.tasks) {
    addButton(panel, item.goal + " · " + (states[item.status]?.label || item.status), () => {
      if (busy || reading) return;
      clearObservation();
      record = {version: 1, historical: true, taskId: item.task_id, sessionId: item.session_id,
                goal: item.goal, limits: {max_requests: Number($("max-requests").value),
                token_limit: Number($("token-limit").value), timeout: Number($("timeout").value)}};
      persist();
      refresh();
    });
  }
  if (!data.tasks.length) panel.textContent = "暂无历史任务";
  if (offset > 0) addButton(panel, "上一页", () => action(() => historyPage(offset - 50)));
  if (data.more) addButton(panel, "下一页", () => action(() => historyPage(offset + 50)));
}

$("history").onclick = () => action(() => historyPage(0));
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

$("artifacts").onclick = () => action(async () => {
  const {artifacts} = await api(taskPath() + "/artifacts");
  const panel = $("files");
  panel.replaceChildren();
  if (!artifacts.length) panel.textContent = "当前任务没有受控文件写入。";
  for (const file of artifacts) {
    const row = document.createElement("div");
    panel.append(row);
    // 先按调用 ID 取得当前证据；执行前再次在服务端核验权限及磁盘哈希。
    const path = taskPath() + "/rewinds/" + encodeURIComponent(file.invocation_id);
    addButton(row, "预览 " + file.invocation_id, () => action(async () => {
      const preview = await api(path + "/preview", {});
      row.textContent = preview.relative_path + " · " + (preview.can_restore ? "可回退" : "当前不可回退");
      if (preview.can_restore && states[task.status]?.finished) addButton(row, "回退此文件", () => action(async () => {
        if (!window.confirm("将 " + preview.relative_path + " 恢复到这次写入前的状态？")) return;
        const restored = await api(path, {});
        row.textContent = restored.relative_path + " · " + restored.state;
      }));
    }));
  }
});

// 恢复原引用后只读状态和事件，不自动提交、启动或回答审批。
async function boot(enable = false) {
  if (connecting) return;
  const moveFocus = $("availability").contains(document.activeElement);
  connecting = true;
  $("retry").disabled = true;
  $("enable").disabled = true;
  $("enable").textContent = enable ? "正在启用…" : "启用后台运行";
  $("availability-title").textContent = enable ? "正在启用后台运行" : "正在连接后台运行";
  $("availability-message").textContent = enable ? "正在准备当前工作区的任务存储。" : "正在读取工作目录、模型和任务库。";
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
      $("availability-message").textContent = "启用后即可创建和独立执行任务。任务、事件和结果保存在当前工作区。";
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
      if (record.version !== 1 || (!record.requestKey && !(record.historical && record.taskId)) || !record.goal || !record.limits) {
        throw new Error("本地任务引用无效，未自动创建或执行任务。");
      }
      $("goal").value = record.goal;
      $("json-artifact").value = record.jsonArtifactPath ?? "";
      $("child-artifacts").checked = record.allowChildArtifacts === true;
      $("child-artifacts").checked = record.allowChildArtifacts === true;
      $("max-requests").value = record.limits.max_requests;
      $("token-limit").value = record.limits.token_limit;
      $("timeout").value = record.limits.timeout;
    }
    $("availability").hidden = true;
    $("workspace").hidden = false;
    $("enable").hidden = true;
    $("retry").hidden = true;
    root.dataset.ready = "ready";
    controls();
    await refresh();
    if (moveFocus && !record) $("goal").focus();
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
export function open() {
  if (!initialized) { initialized = true; boot(); }
}

export function canReload() {
  // 工作台热刷新不能打断写请求、待回答审批，或丢失尚未提交的表单编辑。
  const edited = !record && [...$("task-form").querySelectorAll("input,textarea")].some(node => node.value !== node.defaultValue);
  return !connecting && !busy && !approvalKey && !edited;
}
