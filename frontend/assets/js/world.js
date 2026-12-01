// 世界视图共享已确认事实。每次发布复制投影，订阅者只能读取快照。
let snapshot = Object.freeze({ connection: null, chat: null, background: null, evaluation: null });
const subscriptions = new Map();

function freeze(value) {
  if (value && typeof value === "object") {
    Object.values(value).forEach(freeze);
    Object.freeze(value);
  }
  return value;
}

export function worldSnapshot() {
  return snapshot;
}

export function publishWorld(channel, fact) {
  const previous = snapshot[channel];
  if (JSON.stringify(previous) === JSON.stringify(fact)) return;
  const next = freeze(structuredClone(fact));
  snapshot = Object.freeze({ ...snapshot, [channel]: next });
  for (const listener of subscriptions.get(channel) ?? []) {
    // 插画和导航的显示异常仍可诊断，原审批、对话及任务收尾继续处理。
    try { listener(next, previous); }
    catch (error) { reportError(error); }
  }
}

export function subscribeWorld(channel, listener) {
  const listeners = subscriptions.get(channel) ?? new Set();
  subscriptions.set(channel, listeners);
  listeners.add(listener);
  listener(snapshot[channel]);
  return () => listeners.delete(listener);
}
