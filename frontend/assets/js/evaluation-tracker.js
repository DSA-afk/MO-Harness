import { evaluationApi } from "./eval-api.js";
import { publishWorld, subscribeWorld, worldSnapshot } from "./world.js";

// 跟踪运行的服务端状态；示例及状态未知的历史记录不参与侧栏提示或镜头定位。
const active = new Set(["preparing", "starting", "queued", "running", "collecting", "cancelling", "stopping", "recovering", "waiting_children", "waiting_approval"]);
const completed = new Set(["paused", "succeeded", "completed", "finished", "done", "failed", "error"]);
const scoreLabels = new Map([
  ["not_scored", "未评分"], ["pending", "等待评分"], ["grading", "评分中"],
  ["scored", "已评分"], ["skipped", "不可评分"], ["needs_review", "评分需核对"],
]);
const runs = new Map();
let tracking = true, timer, request;

export function evaluationScoreStatus(run) {
  return run?.score?.status ?? run?.score_status ?? "not_scored";
}

export function evaluationScorePending(run) {
  const status = evaluationScoreStatus(run);
  return status === "pending" || status === "grading";
}

export function evaluationScoreLabel(run) {
  const status = evaluationScoreStatus(run);
  const earned = run?.score?.earned ?? run?.score_earned;
  const possible = run?.score?.possible ?? run?.score_possible;
  if (status !== "scored" || !Number.isFinite(earned) || !Number.isFinite(possible)) {
    return scoreLabels.get(status) ?? "未评分";
  }
  const passed = run?.score?.passed;
  const verdict = passed === true ? "通过" : passed === false ? "未通过" : "已评分";
  return `${verdict} · ${earned}/${possible}`;
}

function remember(run) {
  if (!run?.run_id) return;
  if (run.fixture === true) { runs.delete(run.run_id); return; }
  const previous = runs.get(run.run_id);
  runs.set(run.run_id, {
    runId: run.run_id, status: run.status,
    caseId: run.case_id ?? previous?.caseId ?? null,
    source: run.source ?? previous?.source ?? null,
    createdAt: run.created_at ?? previous?.createdAt ?? null,
    score_status: evaluationScoreStatus(run),
    score_earned: run.score?.earned ?? run.score_earned ?? null,
    score_possible: run.score?.possible ?? run.score_possible ?? null,
  });
}

export function publishEvaluationRuns(rows, detail) {
  if (Array.isArray(rows)) {
    runs.clear();
    rows.forEach(remember);
  }
  if (detail) remember(detail);
  if (rows === null || worldSnapshot().connection === false || !navigator.onLine) {
    publishWorld("evaluation", null);
  } else {
    const ordered = [...runs.values()].sort((a, b) => (b.createdAt ?? "").localeCompare(a.createdAt ?? ""));
    const reviewing = ordered.some(run => run.status === "needs_review");
    const running = ordered.some(run => active.has(run.status));
    publishWorld("evaluation", {
      runs: ordered, running, status: reviewing ? "review" : running ? "running" : null,
      latestCompleted: ordered.find(run => completed.has(run.status)) ?? null,
    });
  }
  schedule();
}

function schedule({ recheck = false } = {}) {
  clearTimeout(timer);
  if (!tracking || request || document.hidden || !navigator.onLine || worldSnapshot().connection !== true) return;
  if (recheck) timer = setTimeout(refresh, 0);
  // 评分使用自己的终态；执行结束后仍可刷新已知正在评分的记录。
  else if ([...runs.values()].some(run => active.has(run.status) || evaluationScorePending(run))) timer = setTimeout(refresh, 1500);
}

async function refresh() {
  if (!tracking || request || document.hidden || !navigator.onLine || worldSnapshot().connection !== true) return;
  const current = new AbortController();
  request = current;
  try {
    const data = await evaluationApi("/runs", undefined, { signal: current.signal });
    if (!current.signal.aborted) publishEvaluationRuns(data.runs);
  } catch (_) {
    // 读取失败时先停止提示；保留已观察到的活动身份，供后续只读请求确认。
    if (!current.signal.aborted) publishEvaluationRuns(null);
  } finally {
    if (request === current) {
      request = null;
      schedule();
    }
  }
}

function stopReading() {
  clearTimeout(timer);
  request?.abort();
  request = null;
}

// 评测页可见时由原详情/列表请求更新；离开后只观察已经知道有在途的运行。
export function setEvaluationTracking(enabled) {
  tracking = enabled;
  if (enabled) schedule();
  else stopReading();
}

subscribeWorld("connection", connected => {
  // 首次连接及重连各读一次，页面启动前已有的真实运行也能反映到导航。
  if (connected) schedule({ recheck: true });
  else { stopReading(); publishWorld("evaluation", null); }
});
document.addEventListener("visibilitychange", () => {
  if (document.hidden) stopReading();
  else schedule({ recheck: worldSnapshot().evaluation === null });
});
window.addEventListener("online", () => schedule({ recheck: true }));
window.addEventListener("offline", () => { stopReading(); publishWorld("evaluation", null); });
