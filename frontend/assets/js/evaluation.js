import { token } from "./access.js";
import { evaluationApi as api } from "./eval-api.js";
import * as observatory from "./observatory.js";

// 运行表与详情共用服务端身份；当前聊天不会成为评测的提交目标。
const root = document.getElementById("evaluation-workspace"), $ = id => root.querySelector("#eval-" + id);
const storageKey = "mo-evaluation:" + location.origin;
const terminal = new Set(["completed", "finished", "done", "paused", "succeeded", "failed", "cancelled", "needs_review", "error"]);
const labels = {preparing:"准备试验", starting:"正在启动", queued:"等待执行", running:"正在测试", collecting:"收集结果", cancelling:"正在取消", stopping:"正在收尾", completed:"执行结束", finished:"执行结束", done:"执行结束", paused:"本轮结束", succeeded:"执行结束", failed:"执行失败", error:"执行失败", cancelled:"取消完成", needs_review:"需人工核对", interrupted:"已中断", unfinished:"观测未完成", denied:"已拒绝", authorized:"已授权", proposed:"已提出", unknown:"结果未确认"};
const fields = [["model", "model"], ["max-requests", "max_requests"], ["token-limit", "token_limit"], ["timeout", "timeout"]];
const rows = new Map(), tableData = new Map();
let context = null, record = null, snapshot = null, runs = [], visible = false, busy = false, reading = false, connecting = false, storageError = false, timer;
let workbenchOpen = false, activeView = "records";
const viewTabs = {
  records: [$("records-tab"), $("records")],
  observatory: [root.querySelector("#obs-tab"), root.querySelector("#obs-panel")],
};
const number = value => typeof value === "number" && Number.isFinite(value) ? value.toLocaleString("zh-CN") : "—";
const seconds = value => typeof value === "number" && Number.isFinite(value) ? number(Number(value.toFixed(3))) + " 秒" : "—";
const text = (id, value) => { if ($(id).textContent !== value) $(id).textContent = value; };
function showAvailability(message) {
  $("availability").hidden = !message;
  text("availability", message);
}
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
  $("inputs").disabled = !ready || busy || connecting || !!record || storageError;
  $("start").disabled = !ready || busy || connecting || storageError || !!record?.runId;
  text("start", busy ? "正在提交…" : pending ? "重试原提交" : "开始测试");
  $("cancel").hidden = !cancellable;
  $("cancel").disabled = !cancellable || busy || reading || !!snapshot?.cancel_requested;
  text("cancel", snapshot?.cancel_requested ? "取消已请求，等待收尾" : "请求取消");
  $("new").disabled = !ready || busy || reading || storageError || hasPendingSubmission();
  $("new").setAttribute("aria-expanded", String(!$("create").hidden));
  text("new", $("create").hidden ? "新建测试" : "收起配置");
  $("new").classList.toggle("primary", $("create").hidden);
  $("refresh").disabled = connecting || reading || busy;
  for (const row of rows.values()) row.querySelector("button").disabled = busy || pending;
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
  const body = $("history");
  const ids = new Set(runs.map(run => run.run_id));
  for (const [id, row] of rows) if (!ids.has(id)) { row.remove(); rows.delete(id); }
  if (!runs.length) {
    if (!rows.size) body.replaceChildren();
    const row = body.insertRow(), cell = row.insertCell(); cell.colSpan = 5; cell.className = "eval-empty"; cell.textContent = "暂无评测记录";
    return;
  }
  if (!rows.size) body.replaceChildren();
  // 只更新有变化的单元格，轮询不会重建历史按钮或移走键盘焦点。
  for (const [index, run] of runs.entries()) {
    let row = rows.get(run.run_id);
    if (!row) {
      row = document.createElement("tr"); for (let i = 0; i < 5; i++) row.insertCell();
      const button = document.createElement("button"); button.type = "button"; button.textContent = "查看";
      button.onclick = () => select(run.run_id); row.cells[4].append(button);
      rows.set(run.run_id, row); body.insertBefore(row, body.rows[index] || null);
    }
    const date = Date.parse(run.created_at), values = [Number.isFinite(date) ? new Date(date).toLocaleString() : "时间未知", run.case_id || "DEV-001", run.model || "—", labels[run.status] || run.status];
    values.forEach((value, i) => { if (row.cells[i].textContent !== value) row.cells[i].textContent = value; });
    row.querySelector("button").setAttribute("aria-current", String(run.run_id === record?.runId));
  }
  filterHistory(); controls();
}
async function select(id) {
  if (busy || record && !record.runId) return;
  record = {version:1, runId:id, request:record?.runId === id ? record.request : null}; snapshot = null;
  try { persist(); text("error", ""); $("create").hidden = true; $("run").hidden = true; await refresh(); }
  catch (error) { text("error", error.message); }
}
function table(id, values, empty) {
  const key = JSON.stringify(values); if (tableData.get(id) === key) return;
  tableData.set(id, key); const body = $(id); body.replaceChildren();
  for (const valuesRow of values) { const row = body.insertRow(); for (const value of valuesRow) row.insertCell().textContent = value; }
  if (!values.length) { const cell = body.insertRow().insertCell(); cell.colSpan = id === "requests" ? 7 : 4; cell.className = "eval-empty"; cell.textContent = empty; }
}
function render(data) {
  if (data.run_id !== record?.runId) return;
  snapshot = data; $("run").hidden = false;
  text("status", labels[data.status] || data.status || "等待状态");
  text("message", data.message || (data.cancel_requested ? "取消请求已保存，正在等待实际执行收尾。" : ""));
  text("identity", "运行：" + data.run_id + (data.task?.task_id ? " · 任务：" + data.task.task_id : ""));
  text("answer", data.answer || (terminal.has(data.status) ? "暂无答卷" : "—"));
  const report = data.report, attempts = report?.model?.attempts || [], tools = report?.tools?.calls || [], resources = report?.resources || [];
  text("attempts", report?.model?.coverage === "observed_only" ? number(attempts.length) : "—");
  text("tokens", number(report?.budget?.settled_tokens_known));
  text("tools", report?.tools ? number(report.tools.failed) + " / " + number(report.tools.returned) : "—");
  const cpu = resources.map(item => item.cpu_seconds_known).filter(value => typeof value === "number");
  text("cpu", cpu.length ? seconds(cpu.reduce((a, b) => a + b, 0)) : "—");
  const kinds = {main:"主轮", compact:"摘要", summary:"摘要", review:"复核"};
  table("requests", attempts.map(row => [kinds[row.kind] || row.kind, row.observation_status === "unfinished" ? "观测未完成" : labels[row.status] || row.status, seconds(row.first_delta_seconds), seconds(row.first_content_seconds), seconds(row.duration_seconds), number(row.prompt_tokens), number(row.completion_tokens)]), "尚无关联的模型请求观测。");
  table("tool-rows", tools.map(row => [row.tool_name, row.status === "succeeded" ? "执行成功" : labels[row.status] || row.status, seconds(row.execution_seconds), row.execution_error_type || "—"]), "尚无工具调用记录。");
  table("resource-rows", resources.map(row => [row.worker_id, seconds(row.cpu_seconds_known), typeof row.rss_bytes_sampled_peak === "number" ? number(Number((row.rss_bytes_sampled_peak / 1048576).toFixed(1))) + " MiB" : "—", number(row.partial_intervals)]), "尚无本地资源采样。");
  // 缓存统计放在折叠报告中，只展示有观测证据的模型。
  const cacheSummary = (report?.model?.usage_by_model_config || [])
    .filter(({ cache }) => cache && (Number.isFinite(cache.fraction) || cache.known_attempts > 0))
    .map(({ model, cache }) => {
      const fraction = Number.isFinite(cache.fraction) ? number(Number((cache.fraction * 100).toFixed(1))) + "%" : "—";
      return model + " · 缓存输入占比 " + fraction + "（已知 " + number(cache.known_attempts) + "/" + number(cache.total_attempts) + " 次尝试）";
    }).join("\n");
  $("cache").hidden = !cacheSummary;
  text("cache", cacheSummary);
  text("report", JSON.stringify({configuration:data.configuration || record.request || null, outcome:data.outcome || null, report:report || null}, null, 2));
  controls();
}
async function refresh() {
  clearTimeout(timer);
  if (!visible || document.hidden || reading || busy || !record?.runId) return;
  const id = record.runId; reading = true; controls();
  let missingHistory = false;
  try { const data = await api("/runs/" + encodeURIComponent(id)); if (record?.runId === id) { render(data); text("error", ""); } await history(); }
  catch (error) {
    if (record?.runId === id) {
      text("error", error.message);
      // 历史记录已不可读取时停止轮询，保留错误提示并允许新建或改选。
      missingHistory = error.status === 404 && !record.request;
    }
  } finally {
    reading = false; controls();
    if (!missingHistory && visible && !document.hidden && record?.runId && !terminal.has(snapshot?.status)) timer = setTimeout(refresh, 1500);
  }
}
async function boot() {
  if (connecting) return;
  connecting = true; controls();
  try {
    if (!token) throw new Error("缺少访问凭证，请从工作台地址重新打开。");
    context = await api("/context");
    showAvailability(context.available ? "" : context.message || "当前运行环境暂不支持评测。");
    text("case-title", (context.case?.id || "DEV-001") + " · " + (context.case?.title || "后台任务状态查询"));
    const selected = record?.request?.model || $("model").value || context.default_model;
    $("model").replaceChildren(...context.models.map(model => new Option(model, model, false, model === selected)));
    if (record?.request) for (const [id, name] of fields) $(id).value = record.request[name];
    await history();
    $("create").hidden = !!record?.runId || !context.available || !!runs.length && !record;
    if (!storageError) text("error", "");
  } catch (error) { context = null; showAvailability(error.message); }
  finally { connecting = false; controls(); await refresh(); }
}
function fieldError(id, message) { text(id + "-error", message); $(id).setCustomValidity(message); $(id).setAttribute("aria-invalid", String(!!message)); }
function showError(error) {
  text("error", error.message);
  if (Array.isArray(error.fields)) for (const item of error.fields) { const field = fields.find(([, name]) => name === item.loc?.at(-1)); if (field) fieldError(field[0], item.msg || "请检查此项。"); }
}
$("form").onsubmit = async event => {
  event.preventDefault();
  if (busy || !context?.available || record?.runId || storageError) return;
  if (!record) {
    for (const [id] of fields) fieldError(id, id === "model" ? $("model").value ? "" : "请选择模型。" : Number.isSafeInteger(Number($(id).value)) && Number($(id).value) > 0 ? "" : "请输入正整数。");
    if (!$("form").reportValidity()) return;
  }
  busy = true; controls(); text("error", "");
  try {
    if (!record) record = {version:1, runId:null, request:{request_key:crypto.randomUUID(), model:$("model").value, max_requests:Number($("max-requests").value), token_limit:Number($("token-limit").value), timeout:Number($("timeout").value)}};
    persist(); const data = await api("/runs", record.request);
    if (!data.run_id) throw new Error("未取得运行身份，请重试原提交，不要另建测试。");
    record.runId = data.run_id; persist(); $("create").hidden = true; render(data);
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
$("refresh").onclick = () => context ? (record?.runId ? refresh() : history().catch(showError)) : boot();
$("filter").onchange = filterHistory;
$("new").onclick = () => {
  if (!context?.available || busy || reading || storageError || hasPendingSubmission()) return;
  if (!$("create").hidden && !record) { $("create").hidden = true; controls(); return; }
  record = snapshot = null;
  try { persist(); $("run").hidden = true; $("create").hidden = false; text("error", ""); controls(); $("model").focus(); }
  catch (error) { showError(error); }
};
document.addEventListener("visibilitychange", () => { clearTimeout(timer); if (!document.hidden && visible) refresh(); });

function showView(next, focus = false) {
  activeView = next;
  const showingRecords = next === "records";
  for (const [name, [tab, panel]] of Object.entries(viewTabs)) {
    const active = name === next;
    tab.setAttribute("aria-selected", String(active));
    tab.tabIndex = active ? 0 : -1;
    panel.hidden = !active;
    if (active && focus) tab.focus();
  }
  $("actions").hidden = !showingRecords;
  visible = workbenchOpen && showingRecords;
  clearTimeout(timer);
  // 只有当前视图保持活动，离开时停止历史轮询或画布播放。
  if (visible) {
    observatory.close();
    boot();
  } else if (workbenchOpen) {
    observatory.open();
  }
}

for (const [name, [tab]] of Object.entries(viewTabs)) {
  tab.addEventListener("click", () => showView(name));
  tab.addEventListener("keydown", event => {
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    const next = event.key === "Home" ? "records" : event.key === "End" ? "observatory" : name === "records" ? "observatory" : "records";
    showView(next, true);
  });
}

export function open() { workbenchOpen = true; showView(activeView); }
export function close() {
  workbenchOpen = false;
  visible = false;
  clearTimeout(timer);
  observatory.close();
}

