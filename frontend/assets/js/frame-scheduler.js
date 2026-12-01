let pending = new Set(), delivering = null;
let frame = 0;

function schedule() {
  if (!frame && pending.size && !document.hidden) frame = requestAnimationFrame(flush);
}

function flush(now) {
  frame = 0;
  if (document.hidden) return;
  // 帧内的新请求留给下一帧。共享时间戳，不让任一消费者另外创建 RAF 循环。
  delivering = pending;
  pending = new Set();
  for (const callback of delivering) {
    try { callback(now); }
    catch (error) { reportError(error); }
  }
  delivering = null;
  schedule();
}

export function requestFrame(callback) {
  pending.add(callback);
  schedule();
}

export function cancelFrame(callback) { pending.delete(callback); delivering?.delete(callback); }

document.addEventListener("visibilitychange", () => {
  if (document.hidden && frame) {
    cancelAnimationFrame(frame);
    frame = 0;
  }
  schedule();
});
