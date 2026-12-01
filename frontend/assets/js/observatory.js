import { evaluationApi, projectSky } from "./eval-api.js";
import { createStarSky } from "./star-sky.js";
import { buildVillage } from "./village-model.js";

const stage = document.getElementById("obs-stage");
const part = (id) => stage.querySelector("#obs-" + id);
const dom = Object.fromEntries([
  "sky", "verdict", "subtitle", "fixture", "source", "demo", "retry", "task-list", "task", "task-detail",
  "notice", "notice-text", "data-options",
  "from", "to", "run-choices", "from-label", "to-label", "range", "play",
  "ground-focus", "ground-items", "ground-tooltip", "person-description",
].map(id => [id, part(id)]));
const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
const statusLabel = { passed: "通过", failed: "失败", setup_error: "初始化异常", unknown: "尚未测量" };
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
let endpoints = [null, null];
let tracks = [];
let ready = false;
let progress = 0;
let playing = false;
let animation = 0;
let lastFrame = 0;
let direction = 1;
let notice = "";
let hoverPanel = null;
let currentMetrics = [];
const groundControls = new Map();
let nextDescriptionId = 0;

function setText(element, value) {
  if (element.textContent !== value) element.textContent = value;
}

function endpointLabel(run) {
  if (!run) return "";
  const date = Date.parse(run.created_at);
  if (demo) return run.run_id === "sample-a" ? "示例 A" : "示例 B";
  const slot = sourceRuns.findIndex(item => item.run_id === run.run_id);
  const prefix = slot >= 0 ? "运行 " + (slot + 1) : "运行";
  return Number.isFinite(date) ? prefix + " · " + runDate.format(date) : prefix;
}

function readVerdict({ counts, transitioning }) {
  const { passed, failed, setup_error: setup, unknown } = counts;
  if (notice) {
    setText(dom.subtitle, notice);
    return;
  }
  const total = passed + failed + setup + unknown;
  const phase = transitioning ? "运行切换中" : endpointLabel(endpoints[progress >= 1 ? 1 : 0]);
  if (total) {
    setText(dom.verdict, passed + " 颗亮着，" + failed + " 颗发红，" + setup + " 颗初始化异常。");
    setText(dom.subtitle, [unknown + " 项尚未测量", demo ? "交互示例" : sourceLabel[dom.source.value], phase].filter(Boolean).join(" · "));
  } else {
    setText(dom.verdict, "Harness 观星台");
    setText(dom.subtitle, emptySky);
  }
  dom.range.setAttribute("aria-valuetext", transitioning ? "运行切换中" : phase || "无可比较运行");
}

function appendDetail(parent, tag, content) {
  const element = document.createElement(tag);
  element.textContent = content;
  parent.append(element);
}

function showSelection(selection) {
  const { task, result, pinned } = selection ?? {};
  if (!task || !result) {
    dom.task.value = "";
    dom["task-detail"].replaceChildren();
    return;
  }
  // 画布负责悬停笔触；原文和步骤交给原生控件，键盘和触屏可以查看。
  if (!pinned && !dom["task-list"].open) return;
  if (pinned) {
    dom["data-options"].open = false;
    dom["task-list"].open = true;
  }
  dom.task.value = task.id;
  const detail = dom["task-detail"];
  detail.replaceChildren();
  appendDetail(detail, "strong", task.id + " · " + task.title);
  const status = statusLabel[result.status] ?? statusLabel.unknown;
  const duration = Number.isFinite(result.seconds) ? result.seconds.toFixed(2) + " 秒" : null;
  const durationLabel = !demo && dom.source.value === "benchmark" ? "用例耗时" : "耗时";
  const durationText = duration ? durationLabel + " " + duration : durationLabel + "尚未测量";
  const detailParts = [task.category, status, status === statusLabel.unknown && duration === null ? null : durationText];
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

function changeText({ change, from, to }) {
  if (change === "build") return "对比运行未测量，本次运行已有观测";
  if (change !== "upgrade" && change !== "decline") return "";
  if (from?.level == null || to?.level == null) return "";
  const levels = "等级 " + from.level + " 到 " + to.level;
  return change === "decline"
    ? levels + " · 已测数值跨过等级阈值（" + metricDisplay(from) + " → " + metricDisplay(to) + "）。根因未知。"
    : levels + " · " + metricDisplay(from) + " → " + metricDisplay(to);
}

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
    appendDetail(panel, "strong", metric.name);
    appendDetail(panel, "p", metricDisplay(metric) + (metric.measured ? " · " + levelText(metric) : ""));
    panel.lastElementChild.className = "obs-metric-value";
    if (metric.level != null) {
      const meter = document.createElement("meter");
      meter.min = 0;
      meter.max = 4;
      meter.value = metric.level;
      panel.append(meter);
    }
    const change = changeText(content);
    if (change) {
      appendDetail(panel, "p", change);
      panel.lastElementChild.className = "obs-metric-change";
    }
    for (const line of [metric.nextText, metric.formula, metric.coverage, metric.thresholdsText]) {
      if (line) appendDetail(panel, "p", line);
    }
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
    && hoverPanel.change === content.change && hoverPanel.from === content.from && hoverPanel.to === content.to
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
});

function renderGroundList(metrics) {
  currentMetrics = metrics;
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
  // 地基和建筑共用注册表顺序。保留原控件，时间轴改变时焦点不会无故丢失。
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
      setText(entry.description, [
        metricDisplay(metric), metric.measured ? levelText(metric) : "", metric.nextText,
        metric.formula, metric.coverage, metric.thresholdsText,
      ].filter(Boolean).join(" · "));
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
    dom["task-list"].querySelector("summary").focus();
  }
});

function pause() {
  playing = false;
  if (animation) cancelAnimationFrame(animation);
  animation = 0;
  lastFrame = 0;
  setText(dom.play, "▶");
  dom.play.setAttribute("aria-pressed", "false");
  dom.play.setAttribute("aria-label", "播放运行切换");
}

function setProgress(value) {
  progress = value;
  dom.range.value = String(Math.round(value * 1000));
  sky.setProgress(value);
}

function playFrame(now) {
  if (!playing) return;
  const delta = lastFrame ? Math.min(50, now - lastFrame) / 7000 : 0;
  lastFrame = now;
  const next = Math.min(1, Math.max(0, progress + direction * delta));
  setProgress(next);
  if (next === 0 || next === 1) direction = next === 0 ? 1 : -1;
  animation = requestAnimationFrame(playFrame);
}

function updateTimeline() {
  const compare = !!endpoints[0] && !!endpoints[1] && endpoints[0].run_id !== endpoints[1].run_id;
  dom.range.disabled = !compare;
  dom.play.disabled = !compare || reducedMotion.matches;
  setText(dom["from-label"], endpointLabel(endpoints[0]) || "尚无运行");
  setText(dom["to-label"], compare ? endpointLabel(endpoints[1]) : "");
}

function setSky(tasks, from = null, to = from) {
  pause();
  endpoints = [from ?? to, to ?? from];
  tracks = tasks;
  // 改变题集或运行对时，主动清空上一次下钻，避免显示成同一份证据。
  dom["task-list"].open = false;
  dom.task.replaceChildren(new Option("选择任务", ""), ...tracks.map(task => new Option(task.id + " · " + task.title, task.id)));
  dom.task.disabled = !tracks.length;
  showSelection(null);
  updateTimeline();
  dom.fixture.hidden = !demo && !endpoints.some(run => run?.fixture);
  if (!notice) {
    dom.notice.hidden = !!tasks.length;
    if (!tasks.length) {
      setText(dom["notice-text"], emptySky);
      setText(dom.subtitle, emptySky);
    }
  }
  // setData 会立刻回传首帧判词，需先让控制器回到这对运行的起点。
  progress = 0;
  dom.range.value = "0";
  showGroundHover(null);
  sky.setData({ tasks: tracks, fromLabel: endpointLabel(endpoints[0]), toLabel: endpointLabel(endpoints[1]) });
  sky.setVillage(buildVillage(tracks, from, to));
}

// 示例沿用附件的题数和各星状态。时长与步骤只出现在显式示例中。
function sampleSky() {
  const names = ["工具与交付", "检索与上下文", "规划与审批", "执行与恢复"];
  const before = ["113120", "121300", "312010", "121130"];
  const after = ["111120", "111300", "112011", "122110"];
  const status = ["unknown", "passed", "failed", "setup_error"];
  const project = (code, index, version) => {
    const state = status[Number(code)];
    if (state === "unknown" || state === "setup_error") return { status: state, seconds: null, steps: [] };
    const steps = [
      { kind: "model", label: "主模型请求", seconds: 1.4 + index % 5 / 4 },
      { kind: "tool", label: "工具调用", seconds: 0.4 + version / 3 },
      { kind: "model", label: "继续请求", seconds: 1.1 + index % 7 / 5, error: state === "failed" },
    ];
    return { status: state, steps, seconds: steps.reduce((sum, step) => sum + step.seconds, 0),
      failureReason: state === "failed" ? "示例断言未通过。" : null };
  };
  return names.flatMap((group, groupIndex) => Array.from({ length: 6 }, (_, index) => {
    const order = groupIndex * 6 + index;
    return { id: "T" + String(order + 1).padStart(2, "0"), title: "示例任务", category: group, group,
      a: project(before[groupIndex][index], order, 0), b: project(after[groupIndex][index], order, 1) };
  }));
}

function sampleRun(tasks, side) {
  const selected = side === "b";
  const results = tasks.map(task => ({ task_id: task.id, status: task[side].status }));
  const attempts = (selected ? [.72, .84] : [2.8, 3.2]).map((seconds, index) => ({
    task_id: "sample-task", execution_attempt_id: "sample-execution", request_id: "sample-request-" + index,
    status: "succeeded", observation_status: "finished", first_content_seconds: seconds, prompt_tokens: 250,
    cached_tokens: selected ? 120 : null, retry_count: index,
  }));
  const calls = Array.from({ length: 5 }, (_, index) => {
    const failed = selected && index === 0;
    return { status: failed ? "failed" : "succeeded", execution_error_type: failed ? "SampleError" : null };
  });
  // 示例直接用报告原始字段走注册表，故意留下 A 的缓存缺口，覆盖建造、升级和下降三条分支。
  return {
    source: "benchmark", run_id: "sample-" + side, fixture: true, results,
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

function prepareRunChoices() {
  const current = dom.source.value;
  const available = runs.filter(run => run.source === current).sort((left, right) => {
    return (Date.parse(left.created_at) || 0) - (Date.parse(right.created_at) || 0)
      || left.run_id.localeCompare(right.run_id);
  });
  setRunChoices(available);
}

function setRunChoices(available) {
  sourceRuns = available;
  const options = () => available.map(run => new Option(endpointLabel(run), run.run_id));
  dom.from.replaceChildren(new Option("无对比运行", ""), ...options());
  dom.to.replaceChildren(...options());
  dom.from.selectedIndex = Math.max(0, available.length - 1);
  dom.to.selectedIndex = available.length - 1;
  dom["run-choices"].hidden = available.length < 2;
}

function readNotice(message, error = false) {
  notice = message;
  setText(dom.verdict, "Harness 观星台");
  setText(dom.subtitle, message);
  setText(dom["notice-text"], message);
  dom.notice.hidden = false;
  dom.retry.hidden = !error;
}

function stopRead() {
  request?.abort();
  request = null;
}

async function readSky({ refresh = false, keepPair = false } = {}) {
  stopRead();
  if (!visible) return;
  if (demo) {
    notice = "";
    dom.retry.hidden = true;
    const tasks = sampleSky();
    const runs = [sampleRun(tasks, "a"), sampleRun(tasks, "b")];
    if (!keepPair) setRunChoices(runs);
    const from = runs.find(run => run.run_id === dom.from.value);
    const to = runs.find(run => run.run_id === dom.to.value) ?? runs[1];
    const first = (from ?? to).run_id === "sample-a" ? "a" : "b";
    const second = to.run_id === "sample-a" ? "a" : "b";
    setSky(tasks.map(task => ({ ...task, a: task[first], b: task[second] })), from ?? null, to);
    return;
  }
  const active = new AbortController();
  request = active;
  const options = { signal: active.signal };
  readNotice("正在读取评测产物。");
  setSky([]);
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
    if (!keepPair) prepareRunChoices();
    const fromId = dom.from.value;
    const toId = dom.to.value;
    const fromRequest = fromId ? evaluationApi("/runs/" + encodeURIComponent(fromId), undefined, options) : null;
    const toRequest = toId && toId !== fromId ? evaluationApi("/runs/" + encodeURIComponent(toId), undefined, options) : fromRequest;
    const [from, to] = await Promise.all([fromRequest, toRequest]);
    if (active.signal.aborted) return;
    const entries = catalog.filter(task => task.source === dom.source.value)
      .map(task => ({ ...task, group: constellation(task) }));
    const result = projectSky(entries, from, to);
    notice = "";
    dom.retry.hidden = true;
    setSky(result.tasks, from, to);
  } catch (error) {
    if (!active.signal.aborted) readNotice(error.message, true);
  } finally {
    if (request === active) request = null;
  }
}

dom.source.addEventListener("change", () => readSky());
for (const select of [dom.from, dom.to]) select.addEventListener("change", () => readSky({ keepPair: true }));
dom.retry.addEventListener("click", () => readSky({ refresh: true }));
dom.demo.addEventListener("click", () => {
  demo = !demo;
  dom.source.disabled = demo;
  setText(dom.demo, demo ? "关闭示例" : "显示示例");
  dom.demo.setAttribute("aria-pressed", String(demo));
  readSky();
});
dom.task.addEventListener("change", () => sky.select(dom.task.value || null));
dom["task-list"].addEventListener("toggle", () => {
  if (!dom["task-list"].open && dom.task.value) sky.select(null);
  if (dom["task-list"].open) dom["data-options"].open = false;
});
dom["data-options"].addEventListener("toggle", () => {
  if (dom["data-options"].open) dom["task-list"].open = false;
});
dom.range.addEventListener("input", () => {
  pause();
  setProgress(Number(dom.range.value) / 1000);
});
dom.play.addEventListener("click", () => {
  if (playing) {
    pause();
    return;
  }
  if (progress >= 1) direction = -1;
  if (progress <= 0) direction = 1;
  playing = true;
  setText(dom.play, "❚❚");
  dom.play.setAttribute("aria-pressed", "true");
  dom.play.setAttribute("aria-label", "暂停运行切换");
  animation = requestAnimationFrame(playFrame);
});
reducedMotion.addEventListener("change", () => {
  if (reducedMotion.matches) pause();
  updateTimeline();
});
document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    pause();
    showGroundHover(null);
  }
  sky.setActive(visible && !document.hidden);
});

export function open() {
  if (visible) return;
  visible = true;
  sky.setActive(!document.hidden);
  readSky({ refresh: true });
}

export function close() {
  if (!visible) return;
  visible = false;
  stopRead();
  pause();
  showGroundHover(null);
  sky.setActive(false);
}
