import { token } from "./access.js";

// 后台运行在当前工作台挂载一次；局部 ID 查询避免与聊天状态、结果节点冲突。
const root = document.getElementById("background-run");
const composerInput = document.getElementById("input");
const $ = id => root.querySelector("#bg-" + id);
const apiRoot = "/api/background";
let initialized = false, connecting = false;
let context = null, storageKey = "", record = null, task = null;
let resumable = false;
let busy = false, reading = false, timer = null, cursor = 0;
let observing = false, stream = null, retryStreamAt = 0;
let freshRequested = false;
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
  $("launch").disabled = blocked || task?.status !== "queued" || cancelRequested;
  $("launch").textContent = record?.launchRequested && task?.status === "queued" ? "再次请求启动" : "启动执行";
  $("cancel").disabled = blocked || cancelRequested || !(state?.cancel || resumable);
  $("pause").hidden = !["queued","running","waiting_children"].includes(task?.status);
  $("resume").hidden = !resumable;
  $("close-review").hidden = task?.status !== "needs_review";
  for (const id of ["pause", "resume", "close-review", "artifacts", "history"]) $(id).disabled = blocked || reading;
  $("history").disabled ||= !!record && !record.taskId;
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
  $("meta-requests").textContent = record?.limits?.max_requests ?? (detail ? "未登记" : $("max-requests").value);
  $("meta-tokens").textContent = record?.limits?.token_limit ?? (detail ? "未登记" : $("token-limit").value);
  $("meta-timeout").textContent = record?.limits?.timeout ?? (detail ? "未登记" : $("timeout").value);
  $("launch-log").textContent = record?.launchLog || "";
  $("launch-diagnostic").hidden = !record?.launchLog;
  $("events-empty").hidden = seen.size > 0;
  $("approvals").querySelectorAll("button").forEach(button => {
    button.disabled = blocked || cancelRequested || !["running", "waiting_children", "waiting_approval"].includes(task?.status);
  });
  root.dispatchEvent(new Event("composerstatechange"));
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

function applySnapshot(snapshot) {
    if (snapshot.task.task_id !== record?.taskId || snapshot.task.session_id !== record.sessionId) return;
    task = snapshot.task;
    resumable = snapshot.resumable;
    if (snapshot.limits) record.limits = snapshot.limits;
    $("children").textContent = (snapshot.children || []).map(child =>
      child.task_id + " · " + (states[child.status]?.label || child.status)).join("\n");
    const work = snapshot.work_state;
    const lines = [];
    if (work?.plan) lines.push("任务计划　" + work.plan);
    if (work?.session?.plan) lines.push("会话计划　" + work.session.plan.value);
    const stepLabels = { pending: "待办", running: "进行中", in_progress: "进行中", completed: "已完成",
      succeeded: "已完成", failed: "失败", cancelled: "已取消" };
    for (const step of work?.steps || []) lines.push("步骤　" + (stepLabels[step.status] || step.status) + "　" + step.description);
    for (const todo of work?.session?.todos?.value || []) lines.push("待办　" + (stepLabels[todo.status] || todo.status) + "　" + todo.content);
    for (const call of work?.unresolved_invocations || []) lines.push("调用尚未确认　" + call.tool_name + "　" + call.invocation_id);
    for (const item of work?.unconfirmed_effects || []) lines.push("待核对　" + item.kind + "　" + item.invocation_id);
    $("work-state").textContent = lines.join("\n");
    $("work-state").hidden = !lines.length;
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
        if (event.payload.path) label.textContent += " · " + event.payload.path;
        else if (event.payload.checks) label.textContent += " · " + event.payload.checks.length + " 项检查";
      }
      label.title = event.event_type;
      if (["background_acceptance_failed", "task_succeeded"].includes(event.event_type) && event.payload.checks) {
        const details = document.createElement("details");
        const summary = document.createElement("summary");
        summary.textContent = "查看逐项验收结果";
        details.append(summary);
        for (const check of event.payload.checks) {
          const line = document.createElement("div");
          line.textContent = [check.id, check.required ? "必需" : "可选", check.passed ? "通过" : "未通过",
            check.reason || check.path].filter(Boolean).join(" · ");
          details.append(line);
        }
        label.append(details);
      }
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
    if (pollError) $("error").textContent = "";
    pollError = false;
    controls();
}

function disconnectStream() {
  const active = stream;
  stream = null;
  if (active) active.close();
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
    try { applySnapshot(JSON.parse(event.data)); }
    catch { active.close(); }
  };
  active.onclose = () => {
    clearTimeout(handshake);
    if (stream !== active) return;
    stream = null;
    retryStreamAt = Date.now() + 5000;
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
    applySnapshot(snapshot);
    again = states[task.status]?.poll || snapshot.events.length === 100;
  } catch (error) {
    if (!observing || !record?.taskId || path !== taskPath()) return;
    pollError = true;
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
      const spec = $("acceptance").value.trim();
      if (spec) $("draft-editor").open = true;
      if (spec && $("json-artifact").value.trim()) throw new Error("请选择单一 JSON 路径或多项验收条件。");
      let acceptanceSpec = null;
      if (spec) {
        try { acceptanceSpec = JSON.parse(spec); }
        catch { throw new Error("验收条件需要有效的 JSON。"); }
        if (!acceptanceSpec || !Array.isArray(acceptanceSpec.checks)) throw new Error("验收条件需要 checks 数组。");
      }
      record = {
        version: 1, requestKey: crypto.randomUUID(), goal: text, limits,
        declaredLimits: true, acceptanceSpec,
        jsonArtifactPath: $("json-artifact").value.trim() || null,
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
  composerInput.focus();
};

function clearObservation() {
  clearTimeout(timer);
  disconnectStream();
  retryStreamAt = 0;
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
  $("draft-editor").open = false;
  resumable = false;
  $("files").replaceChildren();
  $("children").textContent = "";
  $("work-state").hidden = true;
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
      if (busy || reading || (record && !record.taskId)) return;
      if (!record && composerInput.value.trim()) {
        if (!window.confirm("放弃当前草稿并打开历史任务？")) return;
        composerInput.value = "";
        composerInput.dispatchEvent(new Event("input"));
      }
      clearObservation();
      record = {version: 1, historical: true, taskId: item.task_id, sessionId: item.session_id,
                goal: item.goal, limits: null};
      persist();
      controls();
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
  const base = taskPath();
  const {artifacts} = await api(base + "/artifacts");
  const panel = $("files");
  panel.replaceChildren();
  if (!artifacts.length) panel.textContent = "当前任务没有受控文件写入。";
  const selection = new Set();
  for (const file of artifacts) {
    const group = document.createElement("div");
    const row = document.createElement("div");
    panel.append(group);
    if (artifacts.length > 1 && states[task.status]?.finished) {
      const label = document.createElement("label"), box = document.createElement("input");
      box.type = "checkbox";
      box.onchange = () => box.checked ? selection.add(file.invocation_id) : selection.delete(file.invocation_id);
      label.append(box, "加入回退清单"); group.append(label);
    }
    group.append(row);
    // 先按调用 ID 取得当前证据；执行前再次在服务端核验权限及磁盘哈希。
    const path = base + "/rewinds/" + encodeURIComponent(file.invocation_id);
    addButton(row, "预览 " + file.invocation_id, () => action(async () => {
      const preview = await api(path + "/preview", {});
      row.textContent = preview.relative_path + " · " + (preview.can_restore ? "可回退" : "当前不可回退");
      if (preview.state === "restoring" && states[task.status]?.finished) {
        for (const [state, matches, label] of [["restored", preview.matches_before, "确认已回退"],
                                               ["written", preview.matches_current, "确认仍为写后内容"]]) {
          if (matches) addButton(row, label, () => action(async () => {
            const note = window.prompt("请记录现场核对依据。此操作只登记确认结论。");
            if (!note?.trim()) return;
            const result = await api(path + "/reconcile", {started_seq: preview.restore_started_seq, observed: state, note});
            row.textContent = result.relative_path + " · " + result.state;
          }));
        }
      }
      if (preview.can_restore && states[task.status]?.finished) addButton(row, "回退此文件", () => action(async () => {
        if (!window.confirm("将 " + preview.relative_path + " 恢复到这次写入前的状态？")) return;
        const restored = await api(path, {});
        row.textContent = restored.relative_path + " · " + restored.state;
      }));
    }));
  }
  if (artifacts.length > 1 && states[task.status]?.finished) addButton(panel, "预览并回退所选文件", () => action(async () => {
    if (!selection.size) throw new Error("请先选择需要回退的写入。");
    const body = {invocation_ids: [...selection]};
    const list = await api(base + "/rewind-selection/preview", body);
    const paths = list.map(item => item.relative_path + " · " + item.state);
    if (!window.confirm("按以下顺序逐项回退，遇到冲突时停止：\n" + paths.join("\n"))) return;
    const results = await api(base + "/rewind-selection", body);
    panel.textContent = results.map(item => item.relative_path + " · " + item.state).join("\n");
  }));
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
      if (record.version !== 1 || (!record.requestKey && !(record.historical && record.taskId)) || !record.goal || (!record.limits && !record.historical)) {
        throw new Error("本地任务引用无效，未自动创建或执行任务。");
      }
      $("json-artifact").value = record.jsonArtifactPath ?? "";
      $("acceptance").value = record.acceptanceSpec ? JSON.stringify(record.acceptanceSpec, null, 2) : "";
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
  clearTimeout(timer);
  disconnectStream();
}

export function canReload() {
  // 工作台热刷新不能打断写请求、待回答审批，或丢失尚未提交的表单编辑。
  const edited = !record && ((observing && !!composerInput.value) || [...$("task-form").querySelectorAll("input,textarea")].some(node =>
    node.type === "checkbox" ? node.checked !== node.defaultChecked : node.value !== node.defaultValue
  ));
  return !connecting && !busy && !approvalKey && !edited;
}
