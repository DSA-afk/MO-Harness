const unknown = "尚未测量";
const valid = value => Number.isFinite(value) && value >= 0;
const round = (value, digits = 2) => Number(value.toFixed(digits)).toLocaleString("zh-CN");

export function renderPersonality(root, report) {
  const attempts = report?.model?.attempts ?? [];
  const firstContents = attempts.map(row => row.first_content_seconds).filter(valid).sort((a, b) => a - b);
  const middle = (firstContents.length - 1) / 2;
  const first = firstContents.length
    ? (firstContents[Math.floor(middle)] + firstContents[Math.ceil(middle)]) / 2 : null;
  const retries = attempts.map(row => row.retry_count).filter(value => Number.isInteger(value) && value >= 0);

  // 分子和分母只来自同一次请求中都已观测的 Token 数。
  const pairs = attempts.filter(row => valid(row.cached_tokens) && valid(row.prompt_tokens)
    && row.cached_tokens <= row.prompt_tokens);
  const cached = pairs.reduce((sum, row) => sum + row.cached_tokens, 0);
  const prompt = pairs.reduce((sum, row) => sum + row.prompt_tokens, 0);

  // 仅对执行结果带异常字段的工具取比例；拒绝和未执行没有执行异常观测。
  const calls = (report?.tools?.calls ?? []).filter(row => ["succeeded", "failed"].includes(row.status)
    && Object.hasOwn(row, "execution_error_type"));
  const toolErrors = calls.filter(row => row.execution_error_type).length;
  const resources = report?.resources ?? [];
  const times = resources.map(row => row.cpu_seconds_known).filter(valid);
  const peaks = resources.map(row => row.rss_bytes_sampled_peak).filter(valid);
  const cpuText = times.length ? round(times.reduce((sum, time) => sum + time, 0), 3) + " 秒" : unknown;
  const rssText = peaks.length ? round(Math.max(...peaks) / 1048576, 1) + " MiB" : unknown;
  const metrics = {
    first: [first === null ? unknown : round(first, 3) + " 秒", "首段内容耗时中位数，已观测 " + firstContents.length + "/" + attempts.length + " 次尝试"],
    cache: [prompt > 0 ? round(100 * cached / prompt, 1) + "%" : unknown, "成对观测的缓存令牌 ÷ 输入令牌，已观测 " + pairs.length + "/" + attempts.length + " 次尝试"],
    tools: [calls.length ? round(100 * (1 - toolErrors / calls.length), 1) + "%" : unknown, "1 − 执行异常次数 ÷ 有异常记录字段的已执行调用数"],
    resources: [times.length || peaks.length ? cpuText + " / " + rssText : unknown, "已知区间 CPU 增量之和 / 各执行者的最高 RSS 采样峰值"],
    retries: [retries.length ? "重试 " + Math.max(...retries) + " 次" : unknown, "已观测模型尝试中的最大重试次数"],
  };
  for (const node of root.querySelectorAll("[data-obs-metric]")) {
    const metric = metrics[node.dataset.obsMetric];
    if (!metric) continue;
    node.textContent = metric[0];
    node.title = metric[1];
  }
}
