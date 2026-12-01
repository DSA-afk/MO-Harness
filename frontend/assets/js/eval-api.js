import { token } from "./access.js";

export async function evaluationApi(path, body, { signal } = {}) {
  const options = { headers: { Authorization: "Bearer " + token }, cache: "no-store", signal };
  if (body !== undefined) {
    options.method = "POST";
    options.body = JSON.stringify(body);
    options.headers["Content-Type"] = "application/json";
  }
  const response = await fetch("/api/evaluations" + path, options);
  const data = await response.json().catch(error => {
    if (signal?.aborted) throw error;
    return null;
  });
  if (response.ok && data) return data;

  const missing = path === "/context"
    ? "评测接口尚未加载，请更新并重启工作台。"
    : "未找到这次评测记录，请刷新后核对。";
  const message = response.status === 404 ? missing
    : typeof data?.detail === "string" ? data.detail
    : "请求未确认（HTTP " + response.status + "），请保留当前提交后重试。";
  throw Object.assign(new Error(message), { status: response.status, fields: data?.detail });
}

const statuses = new Set(["passed", "failed", "setup_error", "unknown"]);
const kinds = { main: "主轮", compact: "摘要", summary: "摘要", review: "复核" };
const knownSeconds = value => Number.isFinite(value) && value >= 0 ? value : null;

function observedTrace(report) {
  const models = (report?.model?.attempts ?? []).map(row => ({
    kind: "model",
    label: kinds[row.kind] || "模型请求",
    seconds: knownSeconds(row.duration_seconds),
    error: !!row.error_code || !!row.error_type || row.status === "failed",
    task_id: row.task_id,
    seq: row.seq,
    occurred_at: row.occurred_at,
  }));
  const tools = (report?.tools?.calls ?? []).map(row => ({
    kind: "tool",
    label: row.tool_name || "工具调用",
    seconds: knownSeconds(row.execution_seconds),
    error: !!row.execution_error_type || ["failed", "denied"].includes(row.status),
    task_id: row.task_id,
    seq: row.seq,
    occurred_at: row.occurred_at,
  }));
  const entries = [...models, ...tools].map(step => {
    const time = typeof step.occurred_at === "string" ? Date.parse(step.occurred_at) : NaN;
    return { step, time: Number.isFinite(time) ? time : null };
  });
  // 任务局部游标只用于同一任务。旧报告无事件时间时，保留各表已知顺序并注明推断。
  const localOrder = entries.every(({ step }) =>
    step.task_id && step.task_id === entries[0]?.step.task_id && Number.isInteger(step.seq));
  const inferred = entries.some(({ time }) => time === null);
  if (localOrder) entries.sort((a, b) => a.step.seq - b.step.seq);
  else entries.sort((a, b) => (a.time ?? Number.MAX_SAFE_INTEGER) - (b.time ?? Number.MAX_SAFE_INTEGER));
  return { steps: entries.map(({ step }) => step), inferred };
}

function resultsByTask(run) {
  const results = new Map();
  for (const row of run?.results ?? []) {
    results.set(row.task_id, {
      status: statuses.has(row.status) ? row.status : "unknown",
      seconds: knownSeconds(row.duration_seconds),
      failureReason: typeof row.failure_reason === "string" ? row.failure_reason : null,
    });
  }
  // DEV-001 即使尚未独立评分，也可以已有模型和工具的观测。
  if (run?.case_id && run.report) {
    const result = results.get(run.case_id) ?? { status: "unknown", seconds: null };
    results.set(run.case_id, { ...result, ...observedTrace(run.report) });
  }
  return results;
}

export function projectSky(catalog, from, to) {
  const left = from ?? to, right = to ?? from;
  const leftResults = resultsByTask(left);
  const rightResults = left === right ? leftResults : resultsByTask(right);
  const tasks = catalog.map(task => ({
    ...task,
    a: leftResults.get(task.id) ?? { status: "unknown", seconds: null },
    b: rightResults.get(task.id) ?? { status: "unknown", seconds: null },
  }));
  return {
    tasks,
    fromLabel: left?.label || left?.run_id || "",
    toLabel: right?.label || right?.run_id || "",
  };
}
