import { measureMetrics } from "./metric-registry.js";
import { hash } from "./village-layout.js";

export const switchThreshold = (id) => .3 + hash(id + ":switch") * .4;
export const chooseSide = (track, progress) => progress >= track.threshold ? "b" : "a";

export function diffMetric(before, after) {
  if (!before.measured) return after.measured ? "build" : "same";
  if (!after.measured) return "unmeasured";
  if (before.level === null || after.level === null) return "same";
  if (after.level > before.level) return "upgrade";
  if (after.level < before.level) return "decline";
  return "same";
}

function sameScope(before, after) {
  if (before.source !== after.source || before.case_id !== after.case_id
      || before.dataset_version !== after.dataset_version || before.fixture !== after.fixture
      || before.protocol?.case_version !== after.protocol?.case_version) return false;
  const ids = new Set((before.results ?? []).map(row => row.task_id));
  const next = new Set((after.results ?? []).map(row => row.task_id));
  return ids.size === next.size && [...ids].every(id => next.has(id));
}

export function buildVillage(tasks, from, to) {
  const first = from ?? to;
  const last = to ?? from;
  const compare = !!(first && last && first.run_id !== last.run_id);
  const comparable = compare && sameScope(first, last);
  const starting = measureMetrics(first);
  const ending = compare ? measureMetrics(last) : starting;
  const metrics = starting.map((a, index) => {
    const b = ending[index];
    // 不同题集、覆盖或夹具口径只浏览两组值，不触发生长与等级变化动画。
    return { id: a.id, kind: a.kind, a, b, threshold: switchThreshold("metric:" + a.id),
      change: comparable ? diffMetric(a, b) : "same" };
  });
  // 树与任务星用同一个任务 ID 计算切换点，拖动时间轴时同步变更形态。
  const trees = tasks.map(task => ({
    id: task.id, kind: "tree", task, a: task.a, b: task.b, threshold: switchThreshold(task.id),
  }));
  return { metrics, trees, compare, comparable };
}
