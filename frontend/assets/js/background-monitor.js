import { el } from "./dom.js";

const number = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 3 });
const clock = new Intl.DateTimeFormat("zh-CN", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit" });
const healthLabels = { ready: "监控正常", degraded: "运行降级", unavailable: "不可接单", disabled: "后台运行未启用" };
const healthReasons = {
  background_disabled: "后台运行尚未启用。",
  database_unreadable: "无法读取任务数据库。",
  database_not_writable: "任务数据库当前无法写入。",
  queue_full: "提交队列已满。",
  monitor_incomplete: "部分监控数据尚未采集。",
};
const processLabels = { running: "运行中", exited: "已退出", failed: "异常退出", interrupted: "已中断", lost: "失联", unknown: "未知" };
const slotRoles = { root: "根任务", child: "子任务", workflow_pair: "并行流程" };
const stateLabels = {
  queued: "排队", running: "执行", waiting_children: "等待子任务", waiting_approval: "等待审批",
  recovering: "恢复中", needs_review: "待核对", paused: "暂停", succeeded: "成功", failed: "失败", cancelled: "已取消",
};
const stages = {
  queue: "排队", model: "模型响应", tool: "本地工具", approval: "审批等待", hook: "Hook",
  mcp: "MCP", child_wait: "子任务等待", cleanup: "收尾", context: "上下文准备", compaction: "上下文压缩",
  storage: "存储", acceptance: "验收",
};
const phaseLabels = { request: "请求", call: "调用", discovery: "发现", wait: "等待", handoff: "交接", inline: "内联" };
const spanLabels = { complete: "起止齐全", incomplete: "边界不完整", running: "进行中", active: "进行中", finished: "已结束", cancelled: "已取消" };
const cancelLabels = {
  not_requested: "无取消请求", not_observed: "等待 Worker 确认", requested: "已请求", observed: "Worker 已确认",
  stopped: "执行已停止", completed: "执行已停止", incomplete: "边界不完整", unknown: "未知",
};

// 空值表示没有可信采样；0 仍代表已观测到的零值。
const quantity = (value, unit = "") => Number.isFinite(value) ? number.format(value) + unit : "未知";
const seconds = value => value > 0 && value < 0.001 ? "< 0.001 秒" : quantity(value, " 秒");
const ratio = (value, total) => Number.isFinite(value) && Number.isFinite(total)
  ? quantity(value) + " / " + quantity(total) : "未知";
const bytes = value => Number.isFinite(value) ? quantity(value / (1024 ** 2), " MiB") : "未知";
const rate = value => Number.isFinite(value) ? quantity(value * 100, "%") : "未知";
const yesNo = value => value === true ? "是" : value === false ? "否" : "未知";
const date = value => {
  const stamp = typeof value === "string" ? Date.parse(value) : Number.isFinite(value) ? value * 1000 : NaN;
  return Number.isFinite(stamp) ? clock.format(new Date(stamp)) : "未知";
};

function metrics(title, rows) {
  const section = el("section", "harness-metric-group");
  const list = el("dl", "harness-metric-list");
  for (const [label, value] of rows) {
    const row = el("div");
    row.append(el("dt", null, label), el("dd", null, value));
    list.append(row);
  }
  section.append(el("h4", null, title), list);
  return section;
}

// 表格提供可聚焦的横向滚动和完整数值，窄屏仍能读取每一列。
function table(title, labels, rows) {
  const scroll = el("div", "harness-table-scroll");
  scroll.tabIndex = 0;
  scroll.setAttribute("role", "region");
  scroll.setAttribute("aria-label", title);
  const data = el("table", "harness-data-table");
  const header = el("thead"), headerRow = el("tr"), body = el("tbody");
  for (const label of labels) {
    const cell = el("th", null, label);
    cell.scope = "col";
    headerRow.append(cell);
  }
  header.append(headerRow);
  for (const row of rows) {
    const line = el("tr");
    const name = el("th", null, row[0]);
    name.scope = "row";
    line.append(name, ...row.slice(1).map(value => el("td", null, value)));
    body.append(line);
  }
  data.append(el("caption", null, title), header, body);
  scroll.append(data);
  return scroll;
}

// 更新活动表格时保留当前的滚动位置和键盘焦点。
function replaceReadouts(container, ...nodes) {
  const prior = new Map([...container.querySelectorAll(".harness-table-scroll")].map(node => [node.getAttribute("aria-label"), {
    left: node.scrollLeft, top: node.scrollTop, focus: node === document.activeElement,
  }]));
  const summaryFocused = container.querySelector("details>summary") === document.activeElement;
  container.replaceChildren(...nodes);
  for (const node of container.querySelectorAll(".harness-table-scroll")) {
    const old = prior.get(node.getAttribute("aria-label"));
    if (!old) continue;
    if (old.focus) node.focus({ preventScroll: true });
    node.scrollTo(old.left, old.top);
  }
  if (summaryFocused) container.querySelector("details>summary")?.focus({ preventScroll: true });
}

function renderOverview(container, snapshot) {
  const { queue, slots, storage, projection, transport, recovery, processes, alerts, health } = snapshot;
  const groups = el("div", "harness-monitor-groups");
  const states = Object.entries(queue?.states || {})
    .filter(([, count]) => Number.isFinite(count) && count > 0)
    .map(([state, count]) => (stateLabels[state] || state) + " " + quantity(count));
  const writes = storage?.writes;
  groups.append(
    metrics("接单与执行", [
      ["可接受任务", yesNo(health?.accepting_tasks)], ["可启动执行", yesNo(health?.execution_available)],
      ["全局队列深度", quantity(queue?.depth)], ["最老等待", queue?.depth === 0 ? "无排队任务" : seconds(queue?.oldest_wait_seconds)],
      ["排队时长覆盖", ratio(queue?.age_known, queue?.depth)],
      ["队列容量", quantity(queue?.admission_capacity)], ["执行槽占用", ratio(slots?.occupied, slots?.capacity)],
      ["活动 Worker", quantity(slots?.active_workers)], ["过期租约", quantity(slots?.expired_leases)],
      ["截止超时", quantity(slots?.deadline_exceeded)], ["待核对执行", quantity(slots?.uncertain)],
    ]),
    metrics("SQLite 与事件投影", [
      ["可读", yesNo(storage?.readable)], ["可写", yesNo(storage?.writable)],
      ["写入平均耗时 · 近 5 分钟", seconds(writes?.average_seconds)],
      ["写入错误率 · 近 5 分钟", rate(writes?.error_rate)], ["失败 / 观测写入", ratio(writes?.failed, writes?.attempts)],
      ["获取写锁 / 提交平均耗时", `${seconds(writes?.average_begin_seconds)} / ${seconds(writes?.average_commit_seconds)}`],
      ["待投影事件", quantity(projection?.pending)], ["最老事件等待", seconds(projection?.oldest_pending_seconds)],
      ["失败待投影", quantity(projection?.failed_pending)], ["已投影样本", quantity(projection?.delivered_count)],
      ["平均 / 最长投影延迟", `${seconds(projection?.delivery_delay_avg_seconds)} / ${seconds(projection?.delivery_delay_max_seconds)}`],
      ["投影延迟覆盖", ratio(projection?.delay_known, projection?.delivered_count)],
      ["Web 待发送事件", quantity(transport?.queued_messages)],
      ["单连接最大积压", quantity(transport?.max_pending_per_connection)],
    ])
  );
  const nodes = [];
  if (Array.isArray(alerts) && alerts.length) {
    const list = el("ul", "harness-alerts");
    list.setAttribute("aria-label", "监控告警");
    for (const alert of alerts) {
      const critical = alert.level === "critical";
      const item = el("li");
      item.dataset.level = critical ? "critical" : "warning";
      item.append(el("strong", null, critical ? "严重" : "警告"), el("span", null, alert.message || alert.code));
      list.append(item);
    }
    nodes.push(list);
  }
  nodes.push(groups);
  if (states.length) nodes.push(el("p", "empty-note harness-monitor-note", "任务状态 " + states.join(" · ")));
  if (Array.isArray(slots?.layout) && slots.layout.length) nodes.push(table("占用的执行槽", ["槽位", "角色", "状态", "租约剩余", "执行限时剩余"],
    slots.layout.map(slot => [quantity(slot.slot), slotRoles[slot.role] || "未知",
      slot.invalid_lease ? "租约无效" : slot.lease_expired ? "租约过期" : slot.deadline_exceeded ? "执行超时" : slot.uncertain ? "待核对"
        : slot.status === "active" ? "有效" : "已阻塞",
      seconds(slot.lease_remaining_seconds), seconds(slot.deadline_remaining_seconds),
    ])));
  nodes.push(metrics("恢复与异常退出 · 近 1 小时", [
    ["需要恢复", quantity(recovery?.required_count)], ["进入人工核对", quantity(recovery?.review_count)],
    ["已人工结案", quantity(recovery?.reviewed_count)], ["Worker 异常退出", quantity(recovery?.abnormal_worker_exit_count)],
  ]));
  const processRows = [];
  if (processes?.web) processRows.push(["Web", processes.web]);
  for (const [label, rows] of [["Supervisor", processes?.supervisors], ["Worker", processes?.workers]]) {
    if (!Array.isArray(rows)) continue;
    for (const process of rows) processRows.push([Number.isFinite(process.pid) ? `${label} ${process.pid}` : label, process]);
  }
  if (processRows.length) nodes.push(table("进程资源与退出", ["进程", "状态", "最近采样", "CPU", "RSS", "退出码"], processRows.map(([name, process]) => [
    name, processLabels[process.status] || "未知", date(process.sampled_at), quantity(process.cpu_percent, "%"),
    bytes(process.rss_bytes), quantity(process.exit_code),
  ])));
  replaceReadouts(container, ...nodes);
}

function renderTrends(container, snapshot) {
  const samples = Array.isArray(snapshot.trends) ? snapshot.trends : [];
  const recovery = Array.isArray(snapshot.recovery?.buckets) ? snapshot.recovery.buckets : [];
  const nodes = [samples.length ? table("近 24 小时 · 5 分钟采样点", ["采样时间", "排队", "占用槽", "过期租约", "需要恢复", "待投影",
    "SQLite 平均写入耗时", "SQLite 错误率", "Web CPU", "Web RSS", "Supervisor CPU", "Supervisor RSS"],
    [...samples].sort((a, b) => Date.parse(b.sampled_at) - Date.parse(a.sampled_at)).map(row => [
      date(row.sampled_at), quantity(row.queue_depth), quantity(row.slots_occupied), quantity(row.expired_leases),
      quantity(row.recovery_required), quantity(row.projection_pending), seconds(row.sqlite_write_avg_seconds), rate(row.sqlite_error_rate),
      quantity(row.web_cpu_percent, "%"), bytes(row.web_rss_bytes), quantity(row.supervisor_cpu_percent, "%"), bytes(row.supervisor_rss_bytes),
    ])) : el("p", "empty-note", "暂无持久采样点。")];
  if (recovery.length) nodes.push(table("近 1 小时 · 每 10 分钟的恢复事件", ["区间起点", "需要恢复", "待核对", "已人工结案", "Worker 异常退出"],
    [...recovery].reverse().map(row => [date(row.start_at), quantity(row.required), quantity(row.needs_review),
      quantity(row.reviewed), quantity(row.abnormal_worker_exits),
    ])));
  replaceReadouts(container, ...nodes);
}

function renderTiming(container, timing) {
  const { cancel, stages: measured, execution, spans, span_count: spanCount } = timing;
  const nodes = [metrics("执行窗口", [
    ["执行墙钟", seconds(execution?.window_seconds)], ["已分解时间", seconds(execution?.covered_seconds)],
    ["阶段重叠", seconds(execution?.overlap_seconds)], ["尚未归因", seconds(execution?.unclassified_seconds)],
  ])];
  if (cancel && !["not_requested", "not_applicable"].includes(cancel.status)) nodes.push(metrics("取消分段", [
    ["状态", cancelLabels[cancel.status] || "未知"], ["请求到 Worker 确认", seconds(cancel.request_to_observed_seconds)],
    ["Worker 确认到停止", seconds(cancel.observed_to_stopped_seconds)], ["请求到停止", seconds(cancel.request_to_stopped_seconds)],
  ]));
  nodes.push(el("p", "empty-note harness-monitor-note", "同一阶段合并重叠区间，阶段之间仍可能同时发生。执行墙钟从 Worker 领取开始，排队单独计量。"));
  const labels = Object.keys(stages).filter(key => key in (measured || {}) || !["storage", "context", "compaction", "acceptance"].includes(key));
  nodes.push(table("各阶段耗时与采集覆盖", ["阶段", "已知耗时", "完整区间", "未闭合区间"], labels.map(key => {
    const value = measured?.[key];
    return [stages[key], seconds(value?.seconds), quantity(value?.complete), quantity(value?.incomplete)];
  })));
  if (Array.isArray(spans) && spans.length) {
    const details = el("details", "harness-monitor-trends");
    details.open = !!container.querySelector("details")?.open;
    const summary = spanCount > spans.length ? "逐段记录 · 最近 " + quantity(spans.length) + " / " + quantity(spanCount) : "逐段记录";
    details.append(el("summary", null, summary), table("阶段记录", ["阶段", "环节", "开始时间", "结束时间", "墙钟耗时", "直接计时", "状态", "证据"], spans.map(span => [
      stages[span.kind] || span.kind || "未知", phaseLabels[span.phase] || span.phase || "未知",
      date(span.started_at), date(span.ended_at), seconds(span.seconds), seconds(span.activity_seconds),
      spanLabels[span.status] || span.status || "未知", (span.evidence_event_ids || []).join(" · ") || "未知",
    ])));
    nodes.push(details);
  }
  replaceReadouts(container, ...nodes);
}

export function createBackgroundMonitor($, api, currentTask) {
  const overview = $("harness-monitor"), timing = $("harness-timing"), trends = $("monitor-trends");
  let active = false, snapshot = null, overviewRequest = null, timingRequest = null, overviewTimer, timingTimer;
  const setText = (id, message) => { if ($(id).textContent !== message) $(id).textContent = message; };

  // 离开视图或切换任务时中止读取，避免旧响应写入新任务。
  function stopTiming() {
    clearTimeout(timingTimer);
    timingRequest?.abort();
    timingRequest = null;
  }

  async function refreshOverview() {
    if (!active || overviewRequest) return;
    clearTimeout(overviewTimer);
    const request = overviewRequest = new AbortController();
    $("monitor-refresh").disabled = true;
    if (!snapshot) setText("monitor-message", "正在读取监控…");
    try {
      const data = await api("/monitor", undefined, request.signal);
      if (request.signal.aborted) return;
      snapshot = data;
      const state = data.health?.state;
      $("monitor-state").dataset.health = state || "unknown";
      setText("monitor-state", healthLabels[state] || "状态未知");
      setText("monitor-updated", data.sampled_at ? "最近采样 " + date(data.sampled_at) : "采样时间未知");
      setText("monitor-message", healthReasons[data.health?.reason] || "");
      renderOverview($("monitor-content"), data);
      if (trends.open) renderTrends($("monitor-trend-content"), data);
    } catch (error) {
      if (request.signal.aborted) return;
      $("monitor-state").dataset.health = "unknown";
      setText("monitor-state", "监控暂不可读");
      setText("monitor-message", snapshot ? "刷新失败，正在显示上次采样。" : error.message);
    } finally {
      if (request === overviewRequest) {
        overviewRequest = null;
        $("monitor-refresh").disabled = false;
        if (active && overview.open) overviewTimer = setTimeout(refreshOverview, 10000);
      }
    }
  }

  async function refreshTiming() {
    const task = currentTask();
    if (!active || !timing.open || !task || timingRequest) return;
    clearTimeout(timingTimer);
    const request = timingRequest = new AbortController();
    if (!$("timing-content").childElementCount) setText("timing-message", "正在读取任务报告…");
    try {
      const data = await api(task.path + "/report", undefined, request.signal);
      if (request.signal.aborted || currentTask()?.path !== task.path) return;
      const measured = (data.report || data).harness_timing;
      setText("timing-message", measured ? "" : "本次未采集阶段耗时。");
      if (measured) renderTiming($("timing-content"), measured);
      else $("timing-content").replaceChildren();
    } catch (error) {
      if (!request.signal.aborted) setText("timing-message", $("timing-content").childElementCount
        ? "刷新失败，正在显示上次报告。" : error.message);
    } finally {
      if (request === timingRequest) {
        timingRequest = null;
        if (active && timing.open && currentTask()?.live) timingTimer = setTimeout(refreshTiming, 5000);
      }
    }
  }

  overview.addEventListener("toggle", () => overview.open ? refreshOverview() : clearTimeout(overviewTimer));
  trends.addEventListener("toggle", () => { if (trends.open && snapshot) renderTrends($("monitor-trend-content"), snapshot); });
  timing.addEventListener("toggle", () => timing.open ? refreshTiming() : stopTiming());
  $("monitor-refresh").onclick = refreshOverview;
  return {
    open() { active = true; void refreshOverview(); void refreshTiming(); },
    close() {
      active = false;
      clearTimeout(overviewTimer);
      overviewRequest?.abort();
      overviewRequest = null;
      $("monitor-refresh").disabled = false;
      stopTiming();
    },
    resetTask() {
      stopTiming();
      timing.open = false;
      setText("timing-message", "");
      $("timing-content").replaceChildren();
    },
    taskChanged() { if (timing.open) { stopTiming(); void refreshTiming(); } },
  };
}
