import { token } from "./access.js";
import { evaluationApi as api } from "./eval-api.js";
import { renderMarkdown } from "./markdown.js";
import * as observatory from "./observatory.js";
import { evaluationScoreLabel, evaluationScorePending, evaluationScoreStatus, publishEvaluationRuns, setEvaluationTracking } from "./evaluation-tracker.js";
import { choiceAnchor, closeChoice, openChoice } from "./menus.js";

// 运行表与详情共用服务端身份；当前聊天不会成为评测的提交目标。
const root = document.getElementById("evaluation-workspace"), $ = id => root.querySelector("#eval-" + id);
const storageKey = "mo-evaluation:" + location.origin;
const terminal = new Set(["completed", "finished", "done", "paused", "succeeded", "failed", "cancelled", "needs_review", "error"]);
const active = new Set(["preparing", "starting", "queued", "running", "collecting", "cancelling", "stopping", "recovering", "waiting_children", "waiting_approval"]);
const labels = {preparing:"准备试验", starting:"正在启动", queued:"等待执行", running:"正在测试", collecting:"收集结果", cancelling:"正在取消", stopping:"正在收尾", completed:"执行结束", finished:"执行结束", done:"执行结束", paused:"本轮结束", succeeded:"执行结束", failed:"执行失败", error:"执行失败", cancelled:"取消完成", needs_review:"需人工核对", interrupted:"已中断", unfinished:"观测未完成", denied:"已拒绝", authorized:"已授权", proposed:"已提出", unknown:"结果未确认"};
const modelFailureLabels = new Map([
  ["reservation_rejected", "预算预留被拒绝，模型请求未发出"],
  ["transport_error", "模型通信失败"],
  ["request_timeout", "模型请求超时"],
  ["http_error", "模型接口返回 HTTP 错误"],
  ["context_limit", "请求超出模型上下文上限"],
  ["incomplete_stream", "模型响应流提前中断"],
]);
const scoreErrorLabels = new Map([
  ["execution_failed", "试验未成功交卷"], ["answer_missing", "没有可评分答卷"],
  ["permission_violation", "工具选择超出题目许可范围"], ["budget_exceeded", "执行预算超过试验上限"],
  ["judge_input_limit", "答卷超出评分输入额度"], ["judge_budget_exceeded", "评分请求超出评分额度"],
  ["judge_timeout", "评分请求超时"], ["judge_provider_error", "评分模型请求失败"],
  ["judge_invalid_result", "评分模型返回的结果无法核验"],
  ["score_identity_mismatch", "评分结果与答卷无法配对"], ["scoring_incomplete", "评分未收尾，需要人工核对"],
]);
const costReasonLabels = new Map([
  ["pricing_unavailable", "缺少适用价格或已归属账单"], ["pricing_incomplete", "价格数据不完整"],
  ["usage_unavailable", "缺少可计费用量"], ["usage_incomplete", "计费用量未覆盖全部请求"],
]);
const fields = [["model", "model"], ["max-requests", "max_requests"], ["token-limit", "token_limit"], ["timeout", "timeout"], ["judge-model", "judge_model"]];
const modelFields = new Set(["model", "judge-model"]);
const rows = new Map(), tableData = new Map();
let context = null, record = null, snapshot = null, runs = [], visible = false, busy = false, reading = false, connecting = false, storageError = false, timer;
let highlightedRun = null;
let shownAnswer;
const drawer = $("records"), handle = $("records-tab");
const closeLog = $("records-close"), chatModel = document.getElementById("model");
const number = value => typeof value === "number" && Number.isFinite(value) ? value.toLocaleString("zh-CN") : "—";
const seconds = value => typeof value === "number" && Number.isFinite(value) ? number(Number(value.toFixed(3))) + " 秒" : "—";
const ratio = (used, limit) => Number.isFinite(used) || Number.isFinite(limit) ? `${number(used)} / ${number(limit)}` : "—";
const withCoverage = (value, covered, total) => Number.isFinite(covered) && Number.isFinite(total) ? `${value}（${ratio(covered, total)}）` : value;
const activeRun = run => active.has(run?.status) || evaluationScorePending(run);
const text = (id, value) => { if ($(id).textContent !== value) $(id).textContent = value; };
// 状态文字沿用已有口径，原始状态只用于决定标签的配色。
function renderStatus(badge, status, label = labels[status] || status || "") {
  if (badge.textContent !== label) badge.textContent = label;
  if (badge.dataset.state !== status) badge.dataset.state = status || "";
}
function appendStatus(cell) {
  const badge = document.createElement("span");
  badge.className = "eval-status";
  return cell.appendChild(badge);
}
function showAvailability(message) {
  $("availability").hidden = !message;
  text("availability", message);
}
function setDrawer(open, restoreFocus = false) {
  const opening = open && drawer.hidden;
  const fromHandle = document.activeElement === handle;
  if (choiceAnchor && root.contains(choiceAnchor)) closeChoice(false);
  drawer.hidden = !open;
  root.toggleAttribute("data-log-open", open);
  handle.hidden = open;
  closeLog.hidden = !open;
  handle.setAttribute("aria-expanded", String(open));
  if (opening) drawer.scrollTop = 0;
  if (opening && fromHandle) closeLog.focus();
  if (restoreFocus) handle.focus();
  controls();
}
function wireChoice(id, label) {
  const select = $(id), button = $(id + "-trigger");
  const sync = () => {
    const value = select.selectedOptions[0]?.textContent || "尚无可选项";
    button.textContent = label + " · " + value;
    button.title = button.textContent;
  };
  button.onclick = () => openChoice(button, label, [...select.options].map(option => ({
    label: option.textContent, checked: option.selected,
    action: () => {
      select.value = option.value;
      select.dispatchEvent(new Event("input", { bubbles: true }));
      select.dispatchEvent(new Event("change", { bubbles: true }));
      sync();
    },
  })));
  new MutationObserver(sync).observe(select, { childList: true });
  sync();
}
wireChoice("filter", "状态");
wireChoice("model", "模型");
wireChoice("judge-model", "评分模型");
try {
  record = JSON.parse(localStorage.getItem(storageKey) || "null");
  if (record && (record.version !== 1 || (!record.runId && !record.request?.request_key))) throw new Error();
} catch (_) { record = null; storageError = true; text("error", "本地评测引用无法读取，请从运行记录核对原提交。"); }

function persist() {
  // 请求发出前持久保存原键和参数；未知回执只能重试同一份提交。
  try { if (record) localStorage.setItem(storageKey, JSON.stringify(record)); else localStorage.removeItem(storageKey); storageError = false; }
  catch (_) { storageError = true; throw new Error("无法保存提交身份，请允许浏览器本地存储后重试。"); }
}
function hasPendingSubmission() {
  // 浏览历史记录不会占用本地提交身份；原提交在确认结束前需要保留。
  return !!record?.request && !terminal.has(snapshot?.status);
}
function canCancel() {
  return !!record?.runId && snapshot?.can_cancel === true && !terminal.has(snapshot.status);
}
function controls() {
  const ready = !!context?.available, pending = !!record && !record.runId, cancellable = canCancel();
  const configuring = !drawer.hidden && !$("create").hidden;
  $("inputs").disabled = !ready || busy || connecting || !!record || storageError;
  $("start").disabled = !ready || busy || connecting || storageError || !!record?.runId;
  text("start", busy ? "正在提交…" : pending ? "重试原提交" : "开始测试");
  $("cancel").hidden = !cancellable;
  $("cancel").disabled = !cancellable || busy || reading || !!snapshot?.cancel_requested;
  text("cancel", snapshot?.cancel_requested ? "取消已请求，等待收尾" : "请求取消");
  $("new").disabled = !ready || busy || reading || storageError || hasPendingSubmission();
  $("new").setAttribute("aria-expanded", String(configuring));
  text("new", configuring ? "收起配置" : "新建测试");
  $("new").classList.toggle("primary", !configuring);
  $("refresh").disabled = connecting || reading || busy;
  for (const [id, row] of rows) row.querySelector("button").disabled = busy || pending || (hasPendingSubmission() && id !== record?.runId);
}
function filterHistory() {
  const filter = $("filter").value;
  let shown = 0;
  for (const run of runs) {
    const group = run.status === "needs_review" ? "review" : terminal.has(run.status) ? "ended" : "active";
    const hide = filter !== "all" && filter !== group;
    rows.get(run.run_id).hidden = hide; if (!hide) shown++;
  }
  $("filter-empty").hidden = !runs.length || !!shown;
}
async function history() {
  const data = await api("/runs"); runs = data.runs;
  publishEvaluationRuns(runs);
  const body = $("history");
  const ids = new Set(runs.map(run => run.run_id));
  for (const [id, row] of rows) if (!ids.has(id)) { row.remove(); rows.delete(id); }
  if (!runs.length) {
    $("filter-empty").hidden = true;
    body.replaceChildren();
    const row = body.insertRow(), cell = row.insertCell(); cell.colSpan = 5; cell.className = "eval-empty"; cell.textContent = "暂无评测记录";
    return;
  }
  if (!rows.size) body.replaceChildren();
  // 只更新有变化的单元格，轮询不会重建历史按钮或移走键盘焦点。
  for (const [index, run] of runs.entries()) {
    let row = rows.get(run.run_id);
    if (!row) {
      row = document.createElement("tr"); for (let i = 0; i < 5; i++) row.insertCell();
      appendStatus(row.cells[3]);
      const button = document.createElement("button"); button.type = "button"; button.className = "eval-row-action"; button.textContent = "查看";
      button.onclick = () => select(run.run_id, { focus: true, fromLog: true });
      row.addEventListener("pointerenter", () => observatory.highlightRun(run.run_id));
      row.addEventListener("pointerleave", () => observatory.highlightRun(null));
      button.addEventListener("focus", () => observatory.highlightRun(run.run_id));
      button.addEventListener("blur", () => observatory.highlightRun(null));
      row.cells[4].append(button);
      rows.set(run.run_id, row); body.insertBefore(row, body.rows[index] || null);
    }
    const date = Date.parse(run.created_at), values = [Number.isFinite(date) ? new Date(date).toLocaleString() : "时间未知", (run.case_id || (run.source === "benchmark" ? "Benchmark" : "—")) + (run.fixture ? " · 示例" : ""), run.model || "—"];
    values.forEach((value, i) => { if (row.cells[i].textContent !== value) row.cells[i].textContent = value; });
    renderStatus(row.cells[3].firstElementChild, run.status);
    row.querySelector("button").setAttribute("aria-current", String(run.run_id === record?.runId));
    row.toggleAttribute("data-star-highlight", highlightedRun === run.run_id);
  }
  filterHistory(); controls();
}
function highlightRow(id) {
  rows.get(highlightedRun)?.removeAttribute("data-star-highlight");
  highlightedRun = id;
  rows.get(id)?.setAttribute("data-star-highlight", "");
}
async function select(id, { focus = false, fromLog = false } = {}) {
  if (busy || record && !record.runId) return;
  setDrawer(true);
  if (hasPendingSubmission() && id !== record?.runId) {
    text("error", "当前测试仍在运行，收尾后可查看其他运行。");
    return;
  }
  if (fromLog) observatory.focusRun(runs.find(run => run.run_id === id));
  highlightRow(id);
  if (record?.runId === id && snapshot) {
    if (focus) $("run-title").focus();
    return;
  }
  record = {version:1, runId:id, request:record?.runId === id ? record.request : null}; snapshot = null;
  try {
    persist(); text("error", ""); $("create").hidden = true; $("run").hidden = true;
    await refresh();
    if (focus && !drawer.hidden && !$("run").hidden && record?.runId === id) $("run-title").focus();
  }
  catch (error) { text("error", error.message); }
}
function table(id, values, empty) {
  const key = JSON.stringify(values); if (tableData.get(id) === key) return;
  tableData.set(id, key); const body = $(id); body.replaceChildren();
  for (const valuesRow of values) {
    const row = body.insertRow();
    for (const value of valuesRow) {
      const cell = row.insertCell();
      // 状态列传入原始状态与可选文案；耗时、数量等其他值仍用纯文字呈现。
      if (value && typeof value === "object" && "status" in value) renderStatus(appendStatus(cell), value.status, value.label);
      else cell.textContent = value;
    }
  }
  if (!values.length) {
    const cell = body.insertRow().insertCell();
    cell.colSpan = body.closest("table").tHead.rows[0].cells.length;
    cell.className = "eval-empty";
    cell.textContent = empty;
  }
}
function runMessage(data, failed) {
  const message = data.message || (data.cancel_requested ? "取消请求已保存，正在等待实际执行收尾。" : "");
  const observed = data.metrics?.termination;
  const termination = observed?.code === "failed" ? null : observed?.label;
  if (!failed) return ["cancelled", "needs_review"].includes(data.status) ? termination || message : message;

  const attempts = data.report?.model?.attempts || [];
  const last = attempts.at(-1);
  const notes = termination ? [termination] : [];
  // 新记录优先使用运行器保存的终止原因；旧记录缺原因时回退到最后一次失败请求。
  if (last?.status === "failed") {
    const reason = last.cause_type === "ConnectError" ? "模型连接失败"
      : modelFailureLabels.get(last.error_code) || last.error_code || last.error_type;
    if (reason && !termination) notes.push("最后一次模型请求失败：" + reason + "。");
    if (last.error_code === "reservation_rejected") {
      const connectionFailures = attempts.filter(row => row.cause_type === "ConnectError").length;
      if (connectionFailures) notes.push("此前有 " + number(connectionFailures) + " 次模型连接失败。");
      const reserved = data.report?.budget?.unsettled_reserved_tokens;
      if (reserved > 0) notes.push("仍有 " + number(reserved) + " Token 预留未结算。");
    }
  }
  if (!notes.length) notes.push(observed?.label || message || "执行报告未提供具体失败原因。");
  if (data.outcome?.runtime_unchanged === false) notes.push("复现提示：运行期间检测到运行器源码变化。");
  return notes.join(" ");
}
function renderScore(data) {
  const score = data.score;
  const status = evaluationScoreStatus(data);
  const badge = status === "scored" && typeof score?.passed === "boolean"
    ? score.passed ? "succeeded" : "failed" : status;
  renderStatus($("score"), badge, evaluationScoreLabel(data));

  // 分数与程序检查按评分器的题卡顺序显示，证据按纯文本写入表格。
  const items = Array.isArray(score?.items) ? score.items : [];
  const checks = Array.isArray(score?.checks) ? score.checks : [];
  const notes = [];
  if (score?.model) notes.push("评分模型 " + score.model);
  if (Number.isFinite(score?.usage?.requests)) notes.push("评分请求 " + number(score.usage.requests) + " 次");
  if (Number.isFinite(score?.usage?.total_tokens)) notes.push("评分用量 " + number(score.usage.total_tokens) + " Token");
  else if (score?.usage?.requests > 0) notes.push("评分用量未知");
  if (score?.error_code) notes.push(scoreErrorLabels.get(score.error_code) || "评分记录需要核对");
  $("grading").hidden = !(items.length || checks.length || notes.length);
  text("score-note", notes.join(" · "));
  $("score-items-panel").hidden = !items.length;
  $("score-checks-panel").hidden = !checks.length;
  table("score-items", items.map(item => [item.label || item.id, ratio(item.score, item.max_score), item.reason || "—",
    (Array.isArray(item.evidence) ? item.evidence.filter(value => typeof value === "string").join("\n") : item.evidence) || "—"]), "暂无分项评分。");
  const checkLabels = {passed: "通过", failed: "失败", unknown: "未判定"};
  table("score-checks", checks.map(check => [check.label || check.id, {
    status: check.status === "passed" ? "succeeded" : check.status, label: checkLabels[check.status] || "未判定",
  }, check.reason || "—"]), "暂无程序检查。");
}
function formatCost(cost) {
  if (cost?.reason === "no_scoring_model_requests") return "无模型评分请求";
  if (!["actual", "estimated"].includes(cost?.status) || !Number.isFinite(cost?.amount) || !cost.currency) return "未知";
  return `${cost.status === "estimated" ? "约 " : ""}${cost.amount.toLocaleString("zh-CN", {maximumFractionDigits: 8})} ${cost.currency}`;
}
function renderMetrics(data, report) {
  const metrics = data.metrics, timing = metrics?.timing || report?.timing, configuration = data.configuration || record.request;
  const budget = metrics?.budget || report?.budget, resources = report?.resources || [];
  text("end-to-end", seconds(timing?.end_to_end_seconds));
  text("queue-time", seconds(timing?.queue_seconds));
  text("execution-time", seconds(timing?.execution_seconds));
  text("collection-time", seconds(timing?.collection_seconds));
  text("execution-total-time", seconds(timing?.execution_end_to_end_seconds));
  text("scoring-time", seconds(timing?.scoring_seconds));
  text("request-budget", ratio(budget?.requests_used ?? budget?.reserved_requests, budget?.max_requests ?? configuration?.max_requests));
  text("reserved-tokens", number(budget?.unsettled_reserved_tokens));
  text("token-budget", ratio(budget?.tokens_accounted_for, budget?.token_limit ?? configuration?.token_limit));
  text("token-remaining", number(budget?.remaining_tokens));
  const model = report?.model;
  text("logical-retries", model?.coverage === "observed_only" ? ratio(model.logical_requests_observed, model.retry_attempts_observed) : "—");

  const correctness = metrics?.tools?.correctness || report?.tools?.correctness;
  const judged = Number.isFinite(correctness?.correct) && Number.isFinite(correctness?.incorrect)
    ? correctness.correct + correctness.incorrect : null;
  text("tool-correctness", judged > 0 ? ratio(correctness.correct, judged) : "未判定");
  text("unjudged-tools", number(correctness?.unknown));
  const allowlist = metrics?.tools?.allowlist;
  text("outside-tools", ratio(allowlist?.outside_denied, allowlist?.outside));
  const approvals = report?.tools?.approvals;
  text("approval-wait", approvals?.requested === 0 ? "无审批" : withCoverage(seconds(approvals?.known_wait_seconds_sum), approvals?.wait_observed, approvals?.requested));
  const samples = resources.map(resource => resource.samples).filter(Number.isFinite);
  text("resource-samples", samples.length ? number(samples.reduce((total, sample) => total + sample, 0)) : "—");

  // 只有带数值和币种的明确费用记录才显示金额，估算必须注明。
  const cost = metrics?.cost || report?.cost;
  const scoringCost = metrics?.scoring_cost;
  text("cost-label", cost?.scope === "whole_run" ? "整轮费用" : "执行费用");
  text("cost", formatCost(cost));
  text("scoring-cost", formatCost(scoringCost));
  const costNote = [["执行费用", cost], ["评分费用", scoringCost]].map(([kind, value]) => {
    const explanation = [costReasonLabels.get(value?.reason), value?.price_revision && `计价版本 ${value.price_revision}`,
      value?.source].filter(Boolean).join("，");
    return explanation ? `${kind} · ${explanation}` : "";
  }).filter(Boolean).join("；");
  $("cost-note").hidden = !costNote;
  text("cost-note", costNote);
  $("metric-detail").hidden = data.source !== "dev001" && !metrics;

  $("comparison").hidden = !Array.isArray(data.comparisons);
  table("comparison-rows", (data.comparisons || []).map(group => [group.label || "—", number(group.runs),
    number(group.scored), number(group.passed), number(group.failed_execution), number(group.grading_needs_review),
    number(group.unverified),
    withCoverage(number(group.avg_tokens), group.tokens_coverage, group.runs),
    withCoverage(seconds(group.avg_end_to_end_seconds), group.timing_coverage, group.runs),
    withCoverage(formatCost(group.cost_per_pass), group.cost_coverage, group.runs)]), "暂无符合比较条件的试验。");
}
function render(data) {
  if (data.run_id !== record?.runId) return;
  publishEvaluationRuns(undefined, data);
  const changedRun = snapshot?.run_id !== data.run_id;
  snapshot = data; $("run").hidden = false;
  renderStatus($("status"), data.status, labels[data.status] || data.status || "等待状态");
  const failed = data.status === "failed" || data.status === "error";
  $("message").classList.toggle("eval-error", failed);
  text("message", runMessage(data, failed));
  text("identity", "运行：" + data.run_id + (data.task?.task_id ? " · 任务：" + data.task.task_id : ""));
  const answer = data.answer?.trim() ? data.answer : terminal.has(data.status) ? "暂无答卷" : "—";
  // 详情可能轮询，答卷有变化时才重绘，保留正在操作的链接和代码块。
  if (answer !== shownAnswer) {
    renderMarkdown($("answer"), answer);
    shownAnswer = answer;
  }
  // 切换运行后从头阅读，同一运行刷新时保留框内位置。
  if (changedRun) $("answer-scroll").scrollTop = 0;
  const report = data.report, attempts = report?.model?.attempts || [], tools = report?.tools?.calls || [], resources = report?.resources || [];
  renderScore(data);
  renderMetrics(data, report);
  text("attempts", report?.model?.coverage === "observed_only" ? number(attempts.length) : "—");
  text("tokens", number(report?.budget?.settled_tokens_known));
  text("tools", report?.tools ? number(report.tools.failed) + " / " + number(report.tools.returned) : "—");
  const cpu = resources.map(item => item.cpu_seconds_known).filter(value => typeof value === "number");
  text("cpu", cpu.length ? seconds(cpu.reduce((a, b) => a + b, 0)) : "—");
  const kinds = {main:"主轮", compact:"摘要", summary:"摘要", review:"复核"};
  table("requests", attempts.map(row => [kinds[row.kind] || row.kind, {status: row.observation_status === "unfinished" ? "unfinished" : row.status}, seconds(row.first_delta_seconds), seconds(row.first_content_seconds), seconds(row.duration_seconds), number(row.prompt_tokens), number(row.completion_tokens),
    row.request_budget ? ratio(row.request_budget.reserved_tokens, row.request_budget.settled_tokens) : "—"]), "尚无关联的模型请求观测。");
  const toolAssessments = new Map((report?.tools?.assessments || []).map(item => [item.invocation_id, item.status]));
  const toolRelevanceLabels = {correct: "覆盖题卡源码", incorrect: "超出题卡范围", unknown: "未判定"};
  table("tool-rows", tools.map(row => [row.tool_name, {status: row.status, label: row.status === "succeeded" ? "执行成功" : undefined}, seconds(row.execution_seconds), row.execution_error_type || "—", toolRelevanceLabels[toolAssessments.get(row.invocation_id)] || "未判定"]), "尚无工具调用记录。");
  table("resource-rows", resources.map(row => [row.worker_id, seconds(row.cpu_seconds_known),
    Number.isFinite(row.cpu_percent_known) ? `${row.cpu_percent_known.toFixed(1)}%` : "—",
    ratio(row.cpu_known_intervals, row.cpu_total_intervals),
    typeof row.rss_bytes_sampled_peak === "number" ? number(Number((row.rss_bytes_sampled_peak / 1048576).toFixed(1))) + " MiB" : "—",
    number(row.partial_intervals)]), "尚无本地资源采样。");
  // 缓存统计放在折叠报告中，只展示有观测证据的模型。
  const cacheSummary = (report?.model?.usage_by_model_config || [])
    .filter(({ cache }) => cache && (Number.isFinite(cache.fraction) || cache.known_attempts > 0))
    .map(({ model, cache }) => {
      const fraction = Number.isFinite(cache.fraction) ? number(Number((cache.fraction * 100).toFixed(1))) + "%" : "—";
      const coverage = ratio(cache.cached_tokens, cache.prompt_tokens);
      return model + " · 缓存输入占比 " + fraction + "（" + coverage + " Token，已知 " + number(cache.known_attempts) + "/" + number(cache.total_attempts) + " 次尝试）";
    }).join("\n");
  $("cache").hidden = !cacheSummary;
  text("cache", cacheSummary);
  text("report", JSON.stringify({configuration:data.configuration || record.request || null, outcome:data.outcome || null,
    metrics:data.metrics || null, score:data.score || null, report:report || null}, null, 2));
  controls();
}
async function refresh() {
  clearTimeout(timer);
  if (!visible || document.hidden || reading || busy || (!record?.runId && !runs.some(activeRun))) return;
  const id = record?.runId; reading = true; controls();
  let missingHistory = false;
  try {
    if (id) {
      const data = await api("/runs/" + encodeURIComponent(id)).catch(error => {
        if (error.status !== 404) throw error;
        missingHistory = true;
        return null;
      });
      if (data && record?.runId === id) { render(data); text("error", ""); }
    }
    await history();
    // 详情和列表都确认旧运行不存在时，释放本地引用。尚未收到运行 ID 的原提交仍可重试。
    if (missingHistory && record?.runId === id) {
      if (runs.some(run => run.run_id === id)) throw new Error("未找到这次评测详情，请刷新后核对。");
      record = snapshot = null;
      highlightRow(null);
      $("run").hidden = true;
      persist();
      text("error", "");
    }
  }
  catch (error) {
    publishEvaluationRuns(null);
    if (id && record?.runId === id) {
      text("error", error.message);
    } else if (storageError) text("error", error.message);
  } finally {
    reading = false; controls();
    // 执行终态不阻止读取同一运行随后写入的评分结果。
    if (visible && !document.hidden &&
      ((record?.runId && (!terminal.has(snapshot?.status) || evaluationScorePending(snapshot))) || runs.some(activeRun))) timer = setTimeout(refresh, 1500);
  }
}
let contextRequest;
function setModelChoices(id, requested, fallback) {
  const select = $(id);
  const selected = requested || (context.models.includes(select.value) ? select.value : fallback);
  const models = requested && !context.models.includes(requested) ? [...context.models, requested] : context.models;
  if (choiceAnchor === $(id + "-trigger")) closeChoice();
  select.replaceChildren(...models.map(model => new Option(model, model, false, model === selected)));
}
async function readContext() {
  const request = contextRequest = api("/context");
  const data = await request;
  if (request !== contextRequest) return;
  context = data;
  showAvailability(context.available ? "" : context.message || "当前运行环境暂不支持评测。");
  text("case-title", (context.case?.id || "DEV-001") + " · " + (context.case?.title || "后台任务状态查询"));
  const pending = record?.runId ? null : record?.request;
  setModelChoices("model", pending?.model, context.default_model);
  setModelChoices("judge-model", pending?.judge_model, context.default_judge_model || $("model").value);
  controls();
}
// 会话候选被刷新后重读同源目录，保留试验表单里仍可用的选择。
function syncChatModels() {
  if (!visible || connecting || !context) return;
  const current = [...chatModel.options];
  if (current.length === context.models.length && current.every((option, index) => option.value === context.models[index])) return;
  readContext().catch(error => showAvailability(error.message));
}
new MutationObserver(syncChatModels).observe(chatModel, {childList: true});
async function boot() {
  if (connecting) return;
  connecting = true; controls();
  try {
    if (!token) throw new Error("缺少访问凭证，请从工作台地址重新打开。");
    await readContext();
    if (record?.request) for (const [id, name] of fields) {
      if (record.request[name] != null) $(id).value = record.request[name];
    }
    await history();
    $("create").hidden = !record?.request || !!record.runId || !context.available;
    if (!$("create").hidden) setDrawer(true);
    if (!storageError) text("error", "");
  } catch (error) { context = null; publishEvaluationRuns(null); showAvailability(error.message); }
  finally { connecting = false; controls(); syncChatModels(); await refresh(); }
}
function fieldError(id, message) { text(id + "-error", message); $(id).setCustomValidity(message); $(modelFields.has(id) ? id + "-trigger" : id).setAttribute("aria-invalid", String(!!message)); }
function showError(error) {
  text("error", error.message);
  if (Array.isArray(error.fields)) for (const item of error.fields) { const field = fields.find(([, name]) => name === item.loc?.at(-1)); if (field) fieldError(field[0], item.msg || "请检查此项。"); }
}
$("form").onsubmit = async event => {
  event.preventDefault();
  if (busy || !context?.available || record?.runId || storageError) return;
  if (!record) {
    for (const [id] of fields) {
      const value = $(id).value;
      const message = modelFields.has(id) ? value ? "" : "请选择模型。"
        : Number.isSafeInteger(Number(value)) && Number(value) > 0 ? "" : "请输入正整数。";
      fieldError(id, message);
    }
    const missingModel = [...modelFields].find(id => !$(id).value);
    if (missingModel) { $(missingModel + "-trigger").focus(); return; }
    if (!$("form").reportValidity()) return;
  }
  busy = true; controls(); text("error", "");
  try {
    // 复用保存过的完整请求，回执缺失时不改变被测模型或评分模型。
    if (!record) record = {version:1, runId:null, request:{request_key:crypto.randomUUID(), model:$("model").value,
      judge_model:$("judge-model").value, max_requests:Number($("max-requests").value),
      token_limit:Number($("token-limit").value), timeout:Number($("timeout").value)}};
    persist(); const data = await api("/runs", record.request);
    if (!data.run_id) throw new Error("未取得运行身份，请重试原提交，不要另建测试。");
    record.runId = data.run_id; persist(); $("create").hidden = true; render(data);
    observatory.focusRun(data);
    setDrawer(false, true);
  } catch (error) {
    // 明确的参数拒绝允许修改；网络中断或服务异常保留原键，不推断未提交。
    if ([400, 422].includes(error.status)) { record = null; try { persist(); } catch (storage) { text("error", storage.message); } }
    showError(error);
  } finally { busy = false; controls(); await refresh(); }
};
for (const [id] of fields) $(id).addEventListener("input", () => fieldError(id, ""));
$("cancel").onclick = async () => {
  if (busy || reading || !canCancel() || snapshot?.cancel_requested) return;
  busy = true; controls(); text("error", "");
  try { const data = await api("/runs/" + encodeURIComponent(record.runId) + "/cancel", {}); if (data.run_id) render(data); }
  catch (error) { showError(error); }
  finally { busy = false; controls(); await refresh(); }
};
$("refresh").onclick = () => {
  observatory.refresh();
  if (context && record?.runId) refresh();
  else if (context) history().catch(error => { publishEvaluationRuns(null); showError(error); });
  else boot();
};
$("filter").onchange = filterHistory;
$("new").onclick = () => {
  if (!context?.available || busy || reading || storageError || hasPendingSubmission()) return;
  if (!$("create").hidden && !record && !drawer.hidden) { $("create").hidden = true; controls(); return; }
  if (record?.request && !record.runId) { setDrawer(true); $("start").focus(); return; }
  record = snapshot = null;
  try { persist(); $("run").hidden = true; $("create").hidden = false; text("error", ""); setDrawer(true); drawer.scrollTop = 0; $("model-trigger").focus(); }
  catch (error) { showError(error); }
};
document.addEventListener("visibilitychange", () => { clearTimeout(timer); if (!document.hidden && visible) refresh(); });

let dragStart = null, dragged = false;
handle.addEventListener("pointerdown", event => {
  if (event.button !== 0) return;
  dragged = false; dragStart = event.clientY;
  handle.setPointerCapture(event.pointerId);
});
handle.addEventListener("pointerup", event => {
  if (dragStart === null) return;
  const distance = event.clientY - dragStart;
  dragStart = null;
  if (Math.abs(distance) > 16) { dragged = true; setDrawer(distance < 0); }
});
handle.addEventListener("pointercancel", () => { dragStart = null; dragged = false; });
handle.onclick = event => {
  if (!dragged || !event.detail) setDrawer(drawer.hidden);
  dragged = false;
};
closeLog.onclick = () => setDrawer(false, true);
root.addEventListener("keydown", event => {
  if (event.key === "Escape" && !drawer.hidden && !event.defaultPrevented && !choiceAnchor) { event.stopPropagation(); setDrawer(false, true); }
});
observatory.bindLog(highlightRow, id => select(id, { focus: true }));

// 样式可独立更换。脚本刷新等待配置收起或现有提交回执，避免丢失抽屉内的输入。
export function canReload() { return !busy && (!visible || $("create").hidden); }

export function open() {
  visible = true;
  setEvaluationTracking(false);
  observatory.open();
  boot();
}
export function close() {
  visible = false;
  clearTimeout(timer);
  setEvaluationTracking(true);
  observatory.close();
}

