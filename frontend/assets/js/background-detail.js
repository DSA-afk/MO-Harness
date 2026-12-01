import { el, fmt } from "./dom.js";
import { renderMarkdown } from "./markdown.js";

const eventNames = {
  task_submitted: "任务已提交",
  task_queued: "任务已入队",
  background_worker_claimed: "开始执行",
  background_execution_granted: "开始执行",
  background_continued: "接续执行",
  background_review_resumed: "接续执行",
  background_paused_before_claim: "执行前已暂停",
  background_pause_requested: "已请求暂停",
  background_paused_at_boundary: "已暂停并保存进度",
  background_resume_queued: "已恢复到队列",
  background_waiting_children: "等待子任务",
  background_child_ready: "子任务结果已返回",
  background_child_needs_review: "子任务需要人工核对",
  background_attention_required: "需要人工关注",
  background_recovery_required: "正在核对执行结果",
  background_needs_review: "需要人工核对",
  background_review_closed: "人工核对已结案",
  background_cancel_requested: "已请求取消",
  background_cancel_observed: "正在处理取消请求",
  background_cancel_completed: "取消已完成",
  background_turn_finished: "本轮已完成",
  task_succeeded: "产物验收通过",
  task_failed: "执行失败",
  background_acceptance_failed: "产物验收未通过",
  background_execution_stopped: "执行已停止",
  managed_agent_started: "子任务开始执行",
  file_checkpoint_prepared: "已记录写入前的文件",
  file_checkpoint_written: "已确认文件写入",
  tool_proposed: "准备调用",
  tool_input_saved: "已保存输入",
  tool_policy_checked: "已检查权限",
  tool_approval_requested: "等待审批",
  tool_approval_completed: "审批已回答",
  tool_approval_invalidated: "审批已失效",
  tool_authorized: "已授权",
  tool_rejected: "调用已拒绝",
  tool_running: "开始执行",
  tool_result_saved: "结果已保存",
  tool_posttool_started: "开始处理工具结果",
  tool_posttool_completed: "已处理工具结果",
  tool_cancelled_while_child_waiting: "等待中的调用已取消",
  background_request_reserved: "已预留模型请求额度",
  background_request_usage: "已记录模型用量",
  background_model_request: "已记录模型请求过程",
  background_resource_sample: "已记录资源用量",
  background_hook_started: "已启动辅助检查",
  background_hook_returned: "辅助检查已返回",
  background_control: "已登记任务操作",
  attempt_registered: "已登记一次执行",
};
const internalTypes = new Set([
  "attempt_registered", "background_request_reserved", "background_request_usage",
  "background_model_request", "background_resource_sample", "background_control",
  "background_hook_started", "background_hook_returned",
]);
const claimTypes = new Set(["background_worker_claimed", "background_continued",
  "background_review_resumed", "background_execution_granted"]);
const failureReasons = {
  error: "执行过程中发生错误。",
  timeout: "执行超过总时限。",
  budget: "执行所需额度不足。",
  max_requests: "已达到模型请求上限。",
  stop_blocks_exhausted: "已达到自动修正次数上限。",
  cancelled: "执行已取消。",
  fork_snapshot_rejected: "子任务无法使用指定的会话快照。",
};
const stepStates = {
  pending: ["待办", "queued"],
  running: ["进行中", "running"],
  in_progress: ["进行中", "running"],
  succeeded: ["已完成", "succeeded"],
  completed: ["已完成", "succeeded"],
  failed: ["失败", "failed"],
  cancelled: ["已取消", "cancelled"],
};
const terminalTimings = new Set(["succeeded", "failed", "cancelled", "paused", "needs_review"]);
const childRoles = { review: "复核", coordinator: "协调", writer: "产物编写" };

export function formatDuration(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return "";
  const minutes = Math.floor(seconds / 60);
  const rest = Math.floor(seconds % 60);
  return minutes ? minutes + " 分钟" + (rest ? " " + rest + " 秒" : "") : rest + " 秒";
}

function mark(status) {
  const node = el("span", "state-mark");
  node.dataset.status = status;
  node.setAttribute("aria-hidden", "true");
  return node;
}

function eventTime(event, base) {
  const node = el("time", "event-time");
  const stamp = Date.parse(event.occurred_at);
  if (!Number.isFinite(stamp)) return node;
  node.dateTime = event.occurred_at;
  node.title = new Date(stamp).toLocaleString();
  const seconds = Math.floor((stamp - base) / 1000);
  node.textContent = Number.isFinite(seconds) && seconds >= 0
    ? "+" + Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0")
    : new Date(stamp).toLocaleTimeString();
  return node;
}

function eventRow(event, base, taskStatus, internal) {
  const row = el("li");
  const body = el("div", "event-content");
  const payload = event.payload;
  const kind = event.event_type;
  let text = eventNames[kind] || "已记录后台事件";
  if (internal && kind === "background_execution_granted") text = "已核对执行额度";
  if (kind === "background_acceptance_failed" && payload.reason) text += " · " + payload.reason;
  if (kind === "task_succeeded") {
    if (payload.path) text += " · " + payload.path;
    else if (Array.isArray(payload.checks)) text += " · " + payload.checks.length + " 项检查";
  }
  if (kind === "tool_approval_completed" && typeof payload.allowed === "boolean") {
    text = payload.allowed ? "已允许本次调用" : "已拒绝本次调用";
  }
  if (kind === "tool_result_saved" && payload.status === "failed") text = "失败结果已保存";
  if (["background_acceptance_failed", "task_failed", "tool_rejected"].includes(kind)
    || (kind === "background_execution_stopped" && taskStatus === "failed")
    || (kind === "tool_result_saved" && payload.status === "failed")) row.dataset.tone = "error";
  if (["background_waiting_children", "background_attention_required", "background_needs_review",
    "background_child_needs_review", "tool_approval_requested"].includes(kind)) row.dataset.tone = "waiting";
  const label = el("span", "event-label", text);
  if (internal) label.title = kind;
  body.append(eventTime(event, base), label);
  row.append(body);
  if (["background_acceptance_failed", "task_succeeded"].includes(kind) && Array.isArray(payload.checks)) {
    const checks = el("details", "event-checks");
    checks.append(el("summary", null, "查看逐项验收结果"));
    for (const check of payload.checks) {
      const outcome = check.passed === true ? "通过" : check.passed === false ? "未通过" : "未确认";
      checks.append(el("div", null, [check.id, check.required ? "必需" : "可选", outcome,
        check.reason || check.path].filter(Boolean).join(" · ")));
    }
    row.append(checks);
  }
  return row;
}

function toolGroup(event, base, container) {
  const row = el("li"), details = el("details", "event-group");
  const summary = el("summary");
  const label = el("span", "event-label");
  const children = el("ol", "event-micro-list");
  summary.append(eventTime(event, base), label);
  details.append(summary, children);
  row.append(details);
  container.append(row);
  return { row, label, children, name: "", stage: "准备调用" };
}

function updateTool(group, event, base, taskStatus) {
  const { event_type: kind, payload } = event;
  if (payload.tool_name) group.name = payload.tool_name;
  // “开始执行”只是进入工具执行阶段。收到持久结果后才显示“已执行”。
  if (kind === "tool_approval_requested") group.stage = "等待审批";
  if (["tool_approval_completed", "tool_approval_invalidated"].includes(kind)) group.stage = "审批已结束";
  if (kind === "tool_authorized") { group.authorized = true; group.stage = "已授权"; }
  if (kind === "tool_running") { group.started = true; group.stage = "执行中"; }
  if (kind === "tool_rejected") { group.stage = "调用已拒绝"; group.failed = true; }
  if (kind === "tool_cancelled_while_child_waiting") group.stage = "调用已取消";
  if (kind === "tool_result_saved") {
    group.failed = payload.status === "failed";
    group.stage = (group.started ? (group.failed ? "执行失败 → " : "已执行 → ") : "")
      + (group.failed && !group.started ? "失败结果已保存" : "结果已保存");
  }
  group.row.dataset.tone = group.failed ? "error" : group.stage === "等待审批" ? "waiting" : "";
  const authorized = group.authorized && group.stage !== "已授权" ? "已授权 → " : "";
  group.label.textContent = (group.name ? "调用 " + group.name : "工具调用") + "：" + authorized + group.stage;
  group.children.append(eventRow(event, base, taskStatus, false));
}

function renderWork(node, work) {
  const blocks = [];
  for (const [title, plan] of [["任务计划", work?.plan], ["执行计划", work?.session?.plan?.value]]) {
    if (typeof plan !== "string" || !plan.trim()) continue;
    const prose = el("div", "task-plan");
    renderMarkdown(prose, plan);
    blocks.push(el("h4", "task-plan-title", title), prose);
  }
  for (const [title, steps, key] of [
    ["步骤", work?.steps, "description"], ["待办", work?.session?.todos?.value, "content"],
  ]) {
    if (!Array.isArray(steps) || !steps.length) continue;
    const list = el("ul", "task-steps");
    for (const item of steps) {
      const [label, status] = stepStates[item.status] || ["状态未确认", "queued"];
      const row = el("li", "task-step");
      row.append(mark(status), el("span", "step-description", item[key]), el("span", "step-status", label));
      list.append(row);
    }
    blocks.push(el("h4", "task-plan-title", title), list);
  }
  const heading = el("header", "task-section-head");
  heading.append(el("h3", null, "计划与步骤"));
  node.replaceChildren(...(blocks.length ? [heading, ...blocks] : []));
  node.hidden = !blocks.length;
}

function renderChildren(node, children, roles, states) {
  if (!children.length) {
    node.replaceChildren(el("p", "empty-note", "本任务暂无子任务。"));
    return;
  }
  const list = el("ul", "task-children");
  children.forEach((child, index) => {
    const row = el("li", "task-child");
    // 根快照只列出子任务身份及状态。没有目标时保留列表位置与事件里已知的角色。
    const role = childRoles[roles.get(child.task_id)];
    const name = child.goal || "子任务 " + (index + 1) + (role ? " · " + role : "");
    const label = child.status === "paused" ? "已暂停" : states[child.status]?.label || "状态未确认";
    row.append(mark(child.status), el("span", "child-name", name), el("span", "child-status", label));
    list.append(row);
  });
  node.replaceChildren(list);
}

function renderUsage(node, limits, values, note) {
  const list = el("div", "usage-rows");
  for (const [label, key, used, id, format] of [
    ["模型请求", "max_requests", values.requests, "bg-meta-requests", fmt],
    ["Token", "token_limit", values.tokens, "bg-meta-tokens", fmt],
    ["用时", "timeout", values.elapsed, "bg-meta-timeout", formatDuration],
  ]) {
    const limit = Number.isFinite(limits?.[key]) ? limits[key] : null;
    const row = el("div", "usage-row");
    const value = el("span", "usage-value");
    if (used !== null) value.append(format(used) + (limit !== null ? " / " : ""));
    if (limit !== null) {
      if (used === null) value.append("上限 ");
      const ceiling = el("span", null, format(limit));
      ceiling.id = id;
      value.append(ceiling);
    } else if (used === null) value.append("暂无记录");
    row.append(el("span", "usage-label", label), value);
    if (limit > 0 && used !== null) {
      const bar = el("progress");
      bar.max = limit;
      bar.value = Math.min(used, limit);
      bar.setAttribute("aria-label", label + "额度用量");
      row.append(bar);
    }
    list.append(row);
  }
  node.replaceChildren(list, ...(note ? [el("p", "empty-note usage-note", note)] : []));
}

export function createTaskDetail($, states) {
  let renderedEvents = 0, firstStarted = null, latestTime = null, firstSeq = null;
  let lastResult = null, manualClosure = null, workKey = "", childKey = "", work = null, children = [];
  const groups = new Map(), roles = new Map(), paths = new Map(), reservations = new Map(), settlements = new Map();
  const claims = new Set(), internalEvents = [];
  const all = el("details", "event-all"), internal = el("ol", "event-list event-internal-list");
  const pageNote = el("p", "empty-note event-page-note");
  pageNote.setAttribute("role", "status");
  all.append(el("summary", null, "显示全部事件"), internal);
  all.hidden = pageNote.hidden = true;
  $("events").after(pageNote, all);

  function timing(task, connected) {
    const stoppedAt = terminalTimings.has(task?.status) && Number.isFinite(Date.parse(task.updated_at))
      ? task.updated_at : null;
    const end = stoppedAt ? Date.parse(stoppedAt) : connected ? Date.now() : latestTime;
    const elapsed = firstStarted !== null && end !== null && end >= firstStarted
      ? Math.floor((end - firstStarted) / 1000) : null;
    return { elapsed, completedAt: task?.status === "needs_review" ? null : stoppedAt };
  }

  function apply(snapshot, { events, connected }) {
    const { task, limits } = snapshot;
    work = snapshot.work_state;
    children = snapshot.children || [];
    const base = Date.parse(task.created_at || events[0]?.occurred_at);
    const before = lastResult;
    for (const event of events.slice(renderedEvents)) {
      const { event_type: kind, payload, attempt_id: attempt } = event;
      firstSeq ??= event.seq;
      const stamp = Date.parse(event.occurred_at);
      if (Number.isFinite(stamp)) latestTime = Math.max(latestTime ?? stamp, stamp);
      if (["background_turn_finished", "background_execution_stopped"].includes(kind)) lastResult = payload;
      else if (payload.result && typeof payload.result.text === "string") lastResult = payload.result;
      if (kind === "background_review_closed") manualClosure = payload.note || "";
      if (kind === "managed_agent_started" && payload.child_task_id) roles.set(payload.child_task_id, payload.subagent_type);
      if (kind === "file_checkpoint_prepared" && payload.path) paths.set(payload.invocation_id, payload.path);
      if (["background_request_reserved", "background_request_usage"].includes(kind)) {
        // 依赖任务自己的持久账本事件配对。未结算的预留不能当作真实 Token。
        const key = JSON.stringify([attempt, payload.request_number]);
        if (kind === "background_request_reserved") reservations.set(key, payload.request_number);
        else settlements.set(key, payload.tokens);
      }
      if (claimTypes.has(kind) && Number.isFinite(stamp)) firstStarted ??= stamp;
      if (attempt && claimTypes.has(kind)) {
        // 领取和同一执行尝试的授权共用一条过程记录，原始回执仍保留。
        if (claims.has(attempt)) {
          internalEvents.push(event);
          internal.append(eventRow(event, base, task.status, true));
          continue;
        }
        claims.add(attempt);
      }
      if (kind.startsWith("tool_") && payload.invocation_id) {
        const key = payload.invocation_id;
        if (!groups.has(key)) groups.set(key, toolGroup(event, base, $("events")));
        updateTool(groups.get(key), event, base, task.status);
      } else if (internalTypes.has(kind) || !Object.hasOwn(eventNames, kind)) {
        internalEvents.push(event);
        internal.append(eventRow(event, base, task.status, true));
      } else {
        $("events").append(eventRow(event, base, task.status, false));
      }
    }
    renderedEvents = events.length;
    const paging = snapshot.events.length === 100;
    const pageText = paging ? "正在补读后续事件…" : renderedEvents > 100 ? fmt(renderedEvents) + " 条记录已加载" : "";
    if (pageNote.textContent !== pageText) pageNote.textContent = pageText;
    pageNote.hidden = !pageText;
    $("events-empty").hidden = renderedEvents > 0;
    all.hidden = !internal.children.length;

    const text = lastResult?.text;
    if (typeof text === "string" && text.trim()) {
      if (before !== lastResult) renderMarkdown($("result"), text);
    } else {
      // 快照确认了任务状态，再区分尚未执行、等待结果和已结束但无正文。
      const empty = lastResult || states[task.status]?.finished ? "本次执行没有返回正文。"
        : task.status === "queued" ? "任务尚未开始执行。" : "暂未收到结果，可查看下方执行过程。";
      if ($("result").textContent !== empty) $("result").textContent = empty;
    }
    const failure = manualClosure !== null ? "任务经人工核对后已结案为失败。"
      : failureReasons[lastResult?.reason] || (paging ? "正在读取执行记录…" : "任务执行失败，未收到具体原因。");
    $("failure").hidden = task.status !== "failed";
    if (task.status === "failed") $("failure").textContent = failure;

    const nextWork = JSON.stringify([work?.plan, work?.steps, work?.session]);
    if (workKey !== nextWork) { renderWork($("work-state"), work); workKey = nextWork; }
    const nextChildren = JSON.stringify([children, [...roles]]);
    if (childKey !== nextChildren) { renderChildren($("children"), children, roles, states); childKey = nextChildren; }

    const complete = firstSeq === 1 && !paging && !children.length;
    const requests = complete && [...reservations.values()].every(n => Number.isSafeInteger(n) && n > 0)
      && [...settlements.keys()].every(key => reservations.has(key)) ? reservations.size : null;
    const tokens = requests !== null && requests === settlements.size
      && [...settlements.values()].every(n => Number.isSafeInteger(n) && n >= 0)
      ? [...settlements.values()].reduce((total, n) => total + n, 0) : null;
    const note = children.length ? "当前快照未包含子任务的用量，暂时无法汇总。"
      : requests !== null && tokens === null ? "有请求的 Token 用量尚未确认。" : "";
    renderUsage($("usage"), limits, { requests, tokens, elapsed: timing(task, connected).elapsed }, note);
  }

  function reset() {
    renderedEvents = 0;
    firstStarted = latestTime = firstSeq = lastResult = manualClosure = work = null;
    workKey = childKey = "";
    children = [];
    [groups, roles, paths, reservations, settlements, claims].forEach(items => items.clear());
    internalEvents.length = 0;
    internal.replaceChildren();
    all.open = false;
    all.hidden = pageNote.hidden = true;
    pageNote.textContent = "";
    $("events").replaceChildren();
    $("events-empty").hidden = false;
    $("result").textContent = "暂无结果";
    $("failure").textContent = "";
    $("failure").hidden = true;
    $("work-state").replaceChildren();
    $("work-state").hidden = true;
    $("children").replaceChildren();
    $("usage").replaceChildren();
  }

  return {
    apply, reset, timing,
    artifactPath: id => paths.get(id),
    diagnostics: () => ({
      reason: lastResult?.reason,
      review_note: manualClosure || undefined,
      unresolved_invocations: work?.unresolved_invocations,
      unconfirmed_effects: work?.unconfirmed_effects,
      pending_approvals: work?.pending_approvals,
      children,
      internal_events: internalEvents.map(({ seq, event_type, attempt_id }) => ({ seq, event_type, attempt_id })),
    }),
  };
}
