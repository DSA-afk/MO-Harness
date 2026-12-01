const unknown = "尚未测量";
const mib = 1024 * 1024;
const valid = (value) => Number.isFinite(value) && value >= 0;
const count = (value) => Number.isSafeInteger(value) && value >= 0;
const rows = (value) => Array.isArray(value) ? value : [];
const format = (value, digits = 0) => Number(value.toFixed(digits)).toLocaleString("zh-CN");
const percent = (value) => format(value * 100, 1) + "%";
const seconds = (value) => format(value, 3) + " 秒";
const memory = (value) => format(value / mib, 1) + " MiB";
const resourcePair = ([cpu, rss]) => seconds(cpu) + " / " + memory(rss);
const attempts = (run) => rows(run?.report?.model?.attempts);

function passRate(run) {
  const { selected, passed } = run?.outcome ?? {};
  const results = rows(run?.results);
  // Benchmark 的分母是实际选中的题；DEV-001 的执行状态不能当成题目评分。
  if (!["benchmark", "sample"].includes(run?.source) || !count(selected) || !count(passed)
      || !selected || passed > selected) return {};
  const setup = results.filter(row => row.status === "setup_error").length;
  return { value: passed / selected, coverage: `${passed}/${selected} 题通过，${setup} 题初始化异常` };
}

function responseTime(run) {
  const all = attempts(run);
  const known = all.map(row => row.first_content_seconds).filter(valid).sort((a, b) => a - b);
  const middle = (known.length - 1) / 2;
  const value = known.length ? (known[Math.floor(middle)] + known[Math.ceil(middle)]) / 2 : null;
  return { value, coverage: `已观测 ${known.length}/${all.length} 次尝试` };
}

function cacheRate(run) {
  const all = attempts(run);
  // 只在同一条尝试中配对分子与分母，有效的零缓存仍计为观测。
  const known = all.filter(({ cached_tokens: cached, prompt_tokens: prompt }) =>
    count(cached) && count(prompt) && prompt > 0 && cached <= prompt);
  const prompt = known.reduce((sum, row) => sum + row.prompt_tokens, 0);
  const cached = known.reduce((sum, row) => sum + row.cached_tokens, 0);
  return { value: prompt ? cached / prompt : null, coverage: `已配对 ${known.length}/${all.length} 次尝试` };
}

function toolReliability(run) {
  const all = rows(run?.report?.tools?.calls);
  // 以已持久化的工具结果状态为准，普通错误结果和抛出异常都计为失败。
  const returned = all.filter(row => row.status === "succeeded" || row.status === "failed");
  const failed = returned.filter(row => row.status === "failed").length;
  const denied = all.filter(row => row.status === "denied" || row.status === "rejected").length;
  return { value: returned.length ? 1 - failed / returned.length : null,
    coverage: `已返回 ${returned.length} 次，${failed} 次返回错误，${denied} 次拒绝` };
}

function resourceUse(run) {
  const resources = rows(run?.report?.resources);
  const cpu = resources.map(row => row.cpu_seconds_known).filter(valid);
  const rss = resources.map(row => row.rss_bytes_sampled_peak).filter(valid);
  const cpuTotal = cpu.length ? cpu.reduce((sum, value) => sum + value, 0) : null;
  const rssPeak = rss.length ? Math.max(...rss) : null;
  const incomplete = resources.some(row => row.partial_intervals > 0 || row.unavailable_samples > 0
    || row.dropped_samples_reported > 0 || row.has_initial === false || row.has_final === false);
  const complete = resources.length && cpu.length === resources.length && rss.length === resources.length && !incomplete;
  return {
    value: complete ? [cpuTotal, rssPeak] : null,
    measured: cpuTotal !== null || rssPeak !== null,
    display: cpu.length || rss.length ? `${cpu.length ? seconds(cpuTotal) : unknown} / ${rss.length ? memory(rssPeak) : unknown}` : unknown,
    coverage: `CPU ${cpu.length}/${resources.length} 个执行者，峰值内存 ${rss.length}/${resources.length} 个执行者`
      + (incomplete ? "，采样覆盖不完整" : ""),
  };
}

function requestStability(run) {
  const grouped = new Map();
  for (const row of attempts(run)) {
    if (typeof row.request_id !== "string" || !row.request_id) continue;
    const id = JSON.stringify([row.task_id ?? null, row.execution_attempt_id ?? null, row.request_id]);
    const previous = grouped.get(id) ?? null;
    const latest = count(row.retry_count) ? Math.max(previous ?? 0, row.retry_count) : previous;
    grouped.set(id, latest);
  }
  // 每次尝试的 retry_count 是同一逻辑请求的累计值，取最大值后再跨请求相加。
  const known = [...grouped.values()].filter(count);
  const retriesCount = known.length ? known.reduce((sum, value) => sum + value, 0) : null;
  const value = known.length ? retriesCount / known.length : null;
  return { value, retriesCount, display: value === null ? unknown : `${format(value, 2)} 次/请求，共 ${retriesCount} 次重试`,
    coverage: `已观测 ${known.length}/${grouped.size} 个逻辑请求` };
}

// 新增指标时追加配置。read 返回当前运行的观测，等级由统一的纯函数计算。
export const metricRegistry = [
  { id: "pass", name: "任务通过率", kind: "house", unit: "%", direction: "higher",
    thresholds: [.60, .80, .95], format: percent, read: passRate,
    formula: "Benchmark 通过题数 ÷ 该次运行已选题数。初始化异常单独统计。" },
  { id: "first", name: "响应速度", kind: "mill", unit: "秒", direction: "lower",
    thresholds: [5, 2, 1], format: seconds, read: responseTime,
    formula: "模型请求中有记录的 first_content_seconds 取中位数。" },
  { id: "cache", name: "记性", kind: "water", unit: "%", direction: "higher",
    thresholds: [.10, .35, .60], format: percent, read: cacheRate,
    formula: "成对观测的缓存输入令牌总数 ÷ 对应输入令牌总数。" },
  { id: "tools", name: "工具稳健", kind: "bridge", unit: "%", direction: "higher",
    thresholds: [.80, .95, .99], format: percent, read: toolReliability,
    formula: "1 − 返回错误的工具调用数 ÷ 已返回结果的工具调用数。" },
  { id: "resources", name: "体能", kind: "horse", unit: "秒 / MiB", direction: "lower",
    thresholds: [[3, 256 * mib], [1.5, 128 * mib], [.75, 64 * mib]], format: resourcePair, read: resourceUse,
    formula: "各执行者已知区间的 CPU 增量之和 / RSS 采样峰值中的最大值。两项均需达到阈值。" },
  { id: "retries", name: "请求稳定", kind: "fence", unit: "次/请求", direction: "lower",
    thresholds: [1, .25, 0], format: (value) => format(value, 2) + " 次/请求", read: requestStability,
    formula: "每个逻辑模型请求取累计 retry_count 的最大已知值，再对已测请求取平均。" },
  { id: "stability", name: "稳定性", kind: "lighthouse", unit: "", direction: null,
    thresholds: [], formula: "等待相同条件下的重复试验。" },
  { id: "economics", name: "经济性", kind: "bank", unit: "", direction: null,
    thresholds: [], formula: "等待可归因的实际费用与币种。" },
  { id: "honesty", name: "诚实度", kind: "library", unit: "", direction: null,
    thresholds: [], formula: "等待对输出事实的独立核验。" },
];

export function levelFor(value, direction, thresholds) {
  const values = Array.isArray(value) ? value : [value];
  if (!thresholds.length || !values.length || !values.every(valid)) return null;
  let level = 1;
  for (const threshold of thresholds) {
    const limits = Array.isArray(threshold) ? threshold : [threshold];
    if (limits.length !== values.length) return null;
    const reached = values.every((part, index) => direction === "higher" ? part >= limits[index] : part <= limits[index]);
    if (!reached) break;
    level += 1;
  }
  return level;
}

export function measureMetrics(run) {
  return metricRegistry.map(({ id, name, unit, kind, direction, thresholds, formula, format: print, read }) => {
    const { value = null, display, coverage = "", retriesCount, measured } = read?.(run) ?? {};
    const level = levelFor(value, direction, thresholds);
    const sign = direction === "higher" ? "≥" : "≤";
    const thresholdsText = thresholds.length
      ? ["第 1 档：未达第 2 档", ...thresholds.map((limit, index) => `第 ${index + 2} 档 ${sign}${print(limit)}`)].join(" · ")
      : "取得测量后再定义阈值";
    const nextText = level === null ? "等待完整测量" : level > thresholds.length
      ? "已达最高档" : `达到第 ${level + 1} 档需要 ${sign}${print(thresholds[level - 1])}`;
    // 体能可以只有局部观测，保留地物和已有值，等两项齐全后才给等级。
    return { id, name, unit, kind, value, level, measured: measured ?? (level !== null), formula, coverage, thresholdsText, nextText,
      display: display ?? (value === null ? unknown : print(value)), retriesCount };
  });
}
