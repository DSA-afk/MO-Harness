import { evaluationApi, projectSky } from "./eval-api.js";
import { evaluationScoreLabel, evaluationScoreStatus } from "./evaluation-tracker.js";
import { createStarSky } from "./star-sky.js";
import { buildVillage } from "./village-model.js";
import { openChoice } from "./menus.js";
import { subscribeWorld } from "./world.js";
import { growSeedling, renderVillageIllustration } from "./village-illustrations.js";

const stage = document.getElementById("obs-stage");
const part = (id) => stage.querySelector("#obs-" + id);
const dom = Object.fromEntries([
  "sky", "verdict", "subtitle", "fixture", "source", "demo", "retry", "task-list", "task", "task-detail",
  "notice", "notice-text", "data-options", "seedling", "task-trigger", "task-close",
  "ground-focus", "ground-items", "ground-tooltip", "ground-values", "person-description",
].map(id => [id, part(id)]));
const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
const statusLabel = { passed: "通过", failed: "失败", setup_error: "初始化异常", unknown: "尚未测量", running: "测试运行中", completed: "执行结束", review: "需人工核对" };
const sourceLabel = { benchmark: "Benchmark 历史记录", legacy: "旧题集", dev001: "DEV-001 试验" };
const emptySky = "暂无评测记录";
const benchmarkGroups = {
  multi_step_code_delivery: "工具与交付", file_conflict: "工具与交付", transaction_failure: "工具与交付",
  simple_code_change: "工具与交付", configuration_migration: "工具与交付", multi_tool_delivery: "工具与交付",
  model_output_anomaly: "工具与交付", repository_navigation: "检索与上下文", long_context: "检索与上下文",
  high_risk_denial: "规划与审批", approval_version: "规划与审批", unauthorized_process: "规划与审批",
  permission_denial: "规划与审批", approval_binding: "规划与审批",
};
const legacyGroups = { verify: "验证", debug: "调试", audit: "审计", challenge: "挑战" };
const runDate = new Intl.DateTimeFormat("zh-CN", {
  month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false,
});

let visible = false;
let demo = false;
let request = null;
let catalog = [];
let runs = [];
let sourceRuns = [];
let selectedRun = null;
let tracks = [];
let ready = false;
let notice = "";
let hoverPanel = null;
let currentMetrics = [];
const groundControls = new Map();
let nextDescriptionId = 0;
let markLog = () => {}, openLogRun = () => {};
let pendingFocus = null, lastRealCompletion = null, seedlingTimer = 0, growing = false, pendingGrowth = false;
const seedling = renderVillageIllustration("seedling");
dom.seedling.append(seedling);

function setText(element, value) {
  if (element.textContent !== value) element.textContent = value;
}

function endpointLabel(run) {
  if (!run) return "";
  const date = Date.parse(run.created_at);
  if (demo) return "示例运行";
  const slot = sourceRuns.findIndex(item => item.run_id === run.run_id);
  const prefix = slot >= 0 ? "运行 " + (slot + 1) : "运行";
  return Number.isFinite(date) ? prefix + " · " + runDate.format(date) : prefix;
}

function readVerdict({ counts }) {
  if (notice) {
    setText(dom.subtitle, notice);
    return;
  }
  const statuses = Object.entries(counts).filter(([, count]) => count).map(([state, count]) => statusLabel[state] + " " + count + " 项");
  if (statuses.length) {
    setText(dom.verdict, statuses.join("，"));
    setText(dom.subtitle, [demo ? "交互示例" : sourceLabel[dom.source.value], endpointLabel(selectedRun), ...statuses].filter(Boolean).join(" · "));
  } else {
    setText(dom.verdict, "Harness 观星台");
    setText(dom.subtitle, emptySky);
  }
}

function appendDetail(parent, tag, content) {
  const element = document.createElement(tag);
  element.textContent = content;
  parent.append(element);
}

function showSelection(selection) {
  const { task, result, pinned, hovered } = selection ?? {};
  const pointed = hovered && tracks.find(entry => entry.id === hovered);
  markLog(demo ? null : (pointed ?? task)?.runId ?? ((pointed || task) ? selectedRun?.run_id : null));
  if (!task || !result) {
    dom.task.value = "";
    dom["task-detail"].replaceChildren();
    return;
  }
  // 画布悬停更新日志高亮，只有激活才打开详情。
  if (!pinned && !dom["task-list"].open) return;
  dom.task.value = task.id;
  const detail = dom["task-detail"];
  detail.replaceChildren();
  appendDetail(detail, "strong", task.runId ? task.title : task.id + " · " + task.title);
  const status = result.executionLabel || statusLabel[result.status] || statusLabel.unknown;
  const duration = Number.isFinite(result.seconds) ? result.seconds.toFixed(2) + " 秒" : null;
  const durationLabel = !demo && dom.source.value === "benchmark" ? "用例耗时" : "耗时";
  const durationText = duration ? durationLabel + " " + duration : durationLabel + "尚未测量";
  const detailParts = [task.category, status, result.scoreLabel, status === statusLabel.unknown && duration === null ? null : durationText];
  appendDetail(detail, "p", detailParts.filter(Boolean).join(" · "));
  if (result.failureReason) appendDetail(detail, "p", result.failureReason);
  if (result.inferred) appendDetail(detail, "p", "顺序为推断");
  if (!result.steps?.length) {
    appendDetail(detail, "p", "执行轨迹尚未测量。");
    return;
  }
  const steps = document.createElement("ul");
  for (const step of result.steps) {
    const elapsed = Number.isFinite(step.seconds) ? step.seconds.toFixed(2) + " 秒" : "耗时尚未测量";
    appendDetail(steps, "li", step.label + " · " + elapsed + (step.error ? " · 异常" : ""));
  }
  detail.append(steps);
}

const unknown = "尚未测量";
const metricDisplay = metric => metric.display || unknown;
const levelText = metric => metric.level == null ? "等级尚未测量" : "等级 " + metric.level + "/4";

function updateTooltip(content) {
  const panel = dom["ground-tooltip"];
  panel.replaceChildren();
  if (content.kind === "person") {
    appendDetail(panel, "strong", "这个 Harness 的脾气");
    const list = document.createElement("dl");
    for (const metric of content.metrics) {
      const row = document.createElement("div");
      appendDetail(row, "dt", metric.name);
      appendDetail(row, "dd", metricDisplay(metric));
      list.append(row);
    }
    panel.append(list);
  } else {
    const metric = content.thing;
    // 浮层只读当前展示值，缺少观测时沿用「尚未测量」。
    appendDetail(panel, "strong", metric.name);
    appendDetail(panel, "p", metricDisplay(metric));
  }
  panel.hidden = false;
  return { width: panel.offsetWidth, height: panel.offsetHeight };
}

function showGroundHover(hit) {
  const panel = dom["ground-tooltip"];
  if (!visible || !hit || (hit.kind !== "person" && (hit.kind !== "metric" || !hit.thing))) {
    panel.hidden = true;
    hoverPanel = null;
    return;
  }
  const content = hit.kind === "person"
    ? { ...hit, thing: null, metrics: hit.metrics ?? currentMetrics }
    : { ...hit, thing: hit.to ?? hit.thing };
  const stageWidth = stage.clientWidth, stageHeight = stage.clientHeight;
  const same = hoverPanel && hoverPanel.id === content.id && hoverPanel.thing === content.thing
    && hoverPanel.stageWidth === stageWidth
    && (content.metrics?.every((metric, i) => metric === hoverPanel.metrics?.[i]) ?? true);
  if (!same) hoverPanel = { stageWidth, ...content, ...updateTooltip(content) };
  // 重绘只更新投影坐标。内容改变时才替换 DOM 并测量浮层。
  const inset = 10;
  const left = Math.max(inset, Math.min(stageWidth - hoverPanel.width - inset, hit.x - hoverPanel.width / 2));
  const above = hit.y - hoverPanel.height - inset;
  const top = Math.max(inset, Math.min(stageHeight - hoverPanel.height - inset, above >= inset ? above : hit.y + inset));
  const transform = "translate(" + Math.round(left) + "px, " + Math.round(top) + "px)";
  if (panel.style.transform !== transform) panel.style.transform = transform;
}

const sky = createStarSky(dom.sky, {
  onFrame: readVerdict, onSelection: showSelection, onGroundHover: showGroundHover, onGroundItems: renderGroundList,
  onActivate: activateTask,
});
function activateTask(task, fromMenu = false) {
  const run = task?.runId || (task && !fromMenu ? selectedRun?.run_id : null);
  if (run && !demo) { openLogRun(run); return; }
  if (!dom["task-list"].open) dom["task-list"].showModal();
  dom["task-close"].focus();
}

function renderGroundList(metrics) {
  currentMetrics = metrics;
  const values = dom["ground-values"];
  values.replaceChildren();
  for (const metric of metrics) {
    appendDetail(values, "dt", metric.name);
    appendDetail(values, "dd", [metricDisplay(metric), metric.measured ? levelText(metric) : "", metric.nextText, metric.formula, metric.coverage, metric.thresholdsText].filter(Boolean).join(" · "));
  }
  setText(dom["person-description"], metrics.map(metric => metric.name + " " + metricDisplay(metric)).join("，"));
  const list = dom["ground-items"];
  const currentIds = new Set(metrics.map(metric => metric.id));
  for (const [id, entry] of groundControls) {
    if (currentIds.has(id)) continue;
    if (entry.button === document.activeElement) sky.clearGroundFocus();
    entry.row.remove();
    groundControls.delete(id);
  }
  let reference = list.firstElementChild;
  // 地基和建筑共用注册表顺序，更新数据时保留原控件和键盘焦点。
  for (const metric of metrics) {
    let entry = groundControls.get(metric.id);
    if (!entry) {
      const row = document.createElement("div");
      const button = document.createElement("button");
      const description = document.createElement("span");
      button.type = "button";
      button.dataset.obsGround = metric.id;
      button.textContent = metric.name;
      description.id = "obs-ground-desc-" + nextDescriptionId++;
      description.className = "eval-sr-only";
      button.setAttribute("aria-describedby", description.id);
      row.append(button, description);
      entry = { row, button, description };
      groundControls.set(metric.id, entry);
    }
    if (entry.row !== reference) list.insertBefore(entry.row, reference);
    reference = entry.row.nextElementSibling;
    if (entry.metric !== metric) {
      entry.metric = metric;
      setText(entry.description, metricDisplay(metric));
    }
  }
}

dom["ground-focus"].addEventListener("focusin", event => {
  if (!event.target.dataset.obsGround) return;
  showGroundHover(null);
  sky.focusGround(event.target.dataset.obsGround);
});
dom["ground-focus"].addEventListener("focusout", event => {
  if (!dom["ground-focus"].contains(event.relatedTarget)) sky.clearGroundFocus();
});
dom["ground-focus"].addEventListener("click", event => {
  if (event.target.dataset.obsGround) sky.focusGround(event.target.dataset.obsGround);
});
dom["ground-focus"].addEventListener("keydown", event => {
  if (event.key === "Escape") {
    sky.clearGroundFocus();
    dom["task-close"].focus();
  }
});

function setSky(tasks, run = null, animate = false) {
  const previousSelection = dom.task.value;
  selectedRun = run;
  tracks = tasks;
  // 更换题集或运行时清空上一次下钻，避免沿用旧运行的证据。
  dom.task.replaceChildren(new Option("选择任务", ""), ...tracks.map(task => new Option(task.runId ? task.title : task.id + " · " + task.title, task.id)));
  dom.task.disabled = !tracks.length;
  showSelection(null);
  dom.fixture.hidden = !demo && !run?.fixture && !tasks.some(task => task.fixture);
  if (!notice) {
    if (!growing) dom.notice.hidden = !!tasks.length;
    dom.seedling.hidden = !!tasks.length && !growing;
    if (!tasks.length) {
      setText(dom["notice-text"], emptySky);
      setText(dom.subtitle, emptySky);
    }
  }
  showGroundHover(null);
  const label = endpointLabel(run);
  sky.setData({ tasks: tracks, fromLabel: label, toLabel: label, animate });
  sky.setVillage(buildVillage(tracks, run, run));
  if (pendingFocus && tracks.some(task => task.id === pendingFocus)) {
    sky.select(pendingFocus); pendingFocus = null;
  } else if (animate && previousSelection && tracks.some(task => task.id === previousSelection)) {
    sky.select(previousSelection);
  }
}

// 示例沿用附件的题数和最终星态。时长与步骤只出现在显式示例中。
function sampleSky() {
  const names = ["工具与交付", "检索与上下文", "规划与审批", "执行与恢复"];
  const states = ["111120", "111300", "112011", "122110"];
  const status = ["unknown", "passed", "failed", "setup_error"];
  const project = (code, index) => {
    const state = status[Number(code)];
    if (state === "unknown" || state === "setup_error") return { status: state, seconds: null, steps: [] };
    const steps = [
      { kind: "model", label: "主模型请求", seconds: 1.4 + index % 5 / 4 },
      { kind: "tool", label: "工具调用", seconds: 0.4 + 1 / 3 },
      { kind: "model", label: "继续请求", seconds: 1.1 + index % 7 / 5, error: state === "failed" },
    ];
    return { status: state, steps, seconds: steps.reduce((sum, step) => sum + step.seconds, 0),
      failureReason: state === "failed" ? "示例断言未通过。" : null };
  };
  return names.flatMap((group, groupIndex) => Array.from({ length: 6 }, (_, index) => {
    const order = groupIndex * 6 + index;
    const result = project(states[groupIndex][index], order);
    return { id: "T" + String(order + 1).padStart(2, "0"), title: "示例任务", category: group, group, a: result, b: result };
  }));
}

function sampleRun(tasks) {
  const results = tasks.map(task => ({ task_id: task.id, status: task.a.status }));
  const attempts = [.72, .84].map((seconds, index) => ({
    task_id: "sample-task", execution_attempt_id: "sample-execution", request_id: "sample-request-" + index,
    status: "succeeded", observation_status: "finished", first_content_seconds: seconds, prompt_tokens: 250,
    cached_tokens: 120, retry_count: index,
  }));
  const calls = Array.from({ length: 5 }, (_, index) => {
    const failed = index === 0;
    return { status: failed ? "failed" : "succeeded", execution_error_type: failed ? "SampleError" : null };
  });
  // 示例和真实报告共用指标注册表，明确标记夹具数据。
  return {
    source: "benchmark", run_id: "sample-b", fixture: true, results,
    outcome: {
      selected: results.length,
      passed: results.filter(row => row.status === "passed").length,
    },
    report: {
      model: { attempts },
      tools: { calls },
      resources: [{ cpu_seconds_known: 1.2, rss_bytes_sampled_peak: 89 * 1048576, partial_intervals: 0, unavailable_samples: 0 }],
    },
  };
}

function constellation(task) {
  if (task.source === "legacy") return legacyGroups[task.category] ?? task.category;
  if (task.source === "benchmark") return benchmarkGroups[task.category] ?? "执行与恢复";
  return "执行与恢复";
}

function prepareRuns() {
  const current = dom.source.value;
  sourceRuns = runs.filter(run => run.source === current).sort((left, right) => {
    return (Date.parse(left.created_at) || 0) - (Date.parse(right.created_at) || 0)
      || left.run_id.localeCompare(right.run_id);
  });
}

function readNotice(message, error = false) {
  notice = message;
  setText(dom.verdict, "Harness 观星台");
  setText(dom.subtitle, message);
  setText(dom["notice-text"], message);
  dom.notice.hidden = false;
  dom.seedling.hidden = true;
  dom.retry.hidden = !error;
}

function stopRead() {
  request?.abort();
  request = null;
}

const activeRun = new Set(["preparing", "starting", "queued", "running", "collecting", "cancelling", "stopping", "recovering", "waiting_children", "waiting_approval"]);
const finishedRun = new Set(["finished", "succeeded", "completed", "done", "paused"]);
function devRunStars(entries, selected) {
  const definition = entries.find(task => task.id === "DEV-001");
  return sourceRuns.map(run => {
    const detail = selected?.run_id === run.run_id ? selected : run;
    const projected = projectSky(definition ? [definition] : [], detail, detail).tasks[0]?.a;
    // 分数来自题目结果，星的运行状态来自实际执行回执，两者单独表达。
    const state = detail.status;
    const status = activeRun.has(state) ? "running" : finishedRun.has(state) ? "completed" :
      state === "needs_review" ? "review" : ["failed", "error"].includes(state) ? "failed" : "unknown";
    const executionLabel = { paused: "本轮结束", cancelled: "已取消", failed: "执行失败", error: "执行失败", interrupted: "已中断" }[state];
    const scoreState = evaluationScoreStatus(detail);
    const scoreLabel = finishedRun.has(state) || !["not_scored", "pending"].includes(scoreState)
      ? evaluationScoreLabel(detail) : null;
    const result = { ...projected, status, executionLabel, scoreLabel };
    return { id: run.run_id, runId: run.run_id, title: [endpointLabel(run), run.case_id, run.fixture ? "示例" : null].filter(Boolean).join(" · "),
      fixture: run.fixture, category: definition?.title, group: "DEV-001 试验", a: result, b: result };
  });
}

async function readSky({ refresh = false, animate = false, signalRun = null } = {}) {
  stopRead();
  if (!visible) return;
  if (demo) {
    notice = "";
    dom.retry.hidden = true;
    const tasks = sampleSky();
    setSky(tasks, sampleRun(tasks));
    return;
  }
  const active = new AbortController();
  request = active;
  const options = { signal: active.signal };
  if (!ready) readNotice("正在读取评测产物。");
  try {
    if (refresh || !ready) {
      const [catalogData, runData] = await Promise.all([
        evaluationApi("/catalog", undefined, options),
        evaluationApi("/runs", undefined, options),
      ]);
      if (active.signal.aborted) return;
      catalog = catalogData.tasks;
      runs = runData.runs;
      ready = true;
    }
    prepareRuns();
    // 日志定位优先，后台刷新尽量保留当前运行，普通进入或换数据源时取最新一笔。
    const requestedId = signalRun ?? (animate ? selectedRun?.run_id : null);
    const target = sourceRuns.find(run => run.run_id === requestedId) ?? sourceRuns.at(-1);
    const run = target ? await evaluationApi("/runs/" + encodeURIComponent(target.run_id), undefined, options) : null;
    if (active.signal.aborted) return;
    const entries = catalog.filter(task => task.source === dom.source.value)
      .map(task => ({ ...task, group: constellation(task) }));
    const tasks = dom.source.value === "dev001" ? devRunStars(entries, run) :
      run ? projectSky(entries, run, run).tasks : [];
    notice = "";
    dom.retry.hidden = true;
    setSky(tasks, run, animate);
  } catch (error) {
    if (!active.signal.aborted) readNotice(error.message, true);
  } finally {
    if (request === active) request = null;
  }
}

function choiceItems(select) {
  return [...select.options].map(option => ({
    label: option.textContent, checked: option.selected,
    action: () => {
      select.value = option.value;
      select.dispatchEvent(new Event("change", { bubbles: true }));
    },
  }));
}
dom.source.addEventListener("change", () => {
  pendingFocus = null;
  if (demo) setDemo(false);
  readSky();
});
dom["data-options"].onclick = () => openChoice(dom["data-options"], "星图数据源", [
  ...choiceItems(dom.source).map(item => ({ ...item, checked: !demo && item.checked })),
  { label: demo ? "关闭示例" : "显示示例", checked: demo, toggle: true, action: () => dom.demo.click() },
]);
dom.retry.addEventListener("click", () => readSky({ refresh: true }));
function setDemo(enabled) {
  demo = enabled;
  setText(dom.demo, demo ? "关闭示例" : "显示示例");
  dom.demo.setAttribute("aria-pressed", String(demo));
}
dom.demo.addEventListener("click", () => {
  pendingFocus = null;
  setDemo(!demo);
  readSky();
});
dom["task-trigger"].onclick = () => openChoice(dom["task-trigger"], "查看任务", [
  ...tracks.map(task => ({ label: task.runId ? task.title : task.id + " · " + task.title,
    detail: statusLabel[task.a?.status],
    action: () => { sky.select(task.id); activateTask(task, true); },
  })),
  { label: "村庄指标", action: () => { sky.select(null); activateTask(null); } },
]);
dom["task-close"].onclick = () => dom["task-list"].close();
dom["task-list"].addEventListener("close", () => { if (visible) dom["task-trigger"].focus(); });
document.addEventListener("visibilitychange", () => {
  if (document.hidden) showGroundHover(null);
  sky.setActive(visible && !document.hidden);
});

export function bindLog(mark, open) { markLog = mark; openLogRun = open; }
export function highlightRun(id) {
  if (demo) return;
  // DEV-001 星的身份就是运行 ID；历史题集的任务星属于当前运行。
  const taskId = tracks.some(task => task.id === id) ? id :
    id && selectedRun?.run_id === id ? tracks[0]?.id : null;
  sky.highlight(taskId);
}
export function focusRun(run) {
  const id = run?.run_id;
  if (!id) return;
  setDemo(false);
  if (run.source && Array.from(dom.source.options).some(option => option.value === run.source)) dom.source.value = run.source;
  pendingFocus = dom.source.value === "dev001" ? id : null;
  readSky({ refresh: true, signalRun: id });
}
export function refresh() { return readSky({ refresh: true, animate: true }); }

function showFirstResult() {
  if (!pendingGrowth || demo || !visible || dom.source.value !== "dev001") return;
  pendingGrowth = false;
  growing = true;
  dom.seedling.hidden = false;
  setText(dom["notice-text"], "首轮真实评测已结束");
  dom.notice.hidden = false;
  growSeedling(seedling);
  clearTimeout(seedlingTimer);
  seedlingTimer = setTimeout(() => {
    growing = false;
    if (tracks.length) { dom.seedling.hidden = true; dom.notice.hidden = true; }
  }, reducedMotion.matches ? 200 : 850);
}

// 连接恢复或真实运行/评分状态改变才拉取星图。示例视图只接受显式交互。
subscribeWorld("evaluation", (fact, previous) => {
  if (!fact) return;
  const justFinished = fact.runs.find(run => run.source === "dev001" &&
    (finishedRun.has(run.status) || ["failed", "error"].includes(run.status)) &&
    previous?.runs.some(old => old.runId === run.runId && activeRun.has(old.status)));
  lastRealCompletion = justFinished?.runId ?? lastRealCompletion ?? fact.latestCompleted?.runId;
  if (justFinished) {
    if (!previous.latestCompleted) pendingGrowth = true;
    pendingFocus = justFinished.runId;
    if (visible) {
      if (!demo) dom.source.value = "dev001";
      showFirstResult();
    }
  }
  if (visible && !demo && (!previous || fact.runs.length !== previous.runs.length ||
    fact.runs.some((run, index) => {
      const prior = previous.runs[index];
      return run.status !== prior?.status || run.runId !== prior?.runId || run.score_status !== prior?.score_status;
    }))) {
    readSky({ refresh: true, animate: true, signalRun: pendingFocus });
  }
});

export function open() {
  if (visible) return;
  visible = true;
  sky.setActive(!document.hidden);
  if (!demo && dom.source.value === "dev001" && !pendingFocus) pendingFocus = lastRealCompletion;
  if (!demo && pendingFocus) dom.source.value = "dev001";
  showFirstResult();
  readSky({ refresh: true, signalRun: pendingFocus });
}

export function close() {
  if (!visible) return;
  visible = false;
  stopRead();
  if (dom["task-list"].open) dom["task-list"].close();
  showGroundHover(null);
  sky.setActive(false);
}
