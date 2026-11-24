function $(id) { return document.getElementById(id); }

/* ---------------- 基础辅助：安全创建文本节点、状态标签和数值格式化 ---------------- */
// 外部文本通过 textContent 写入，避免将消息内容解释成 HTML。
function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
const LABELS = { default: "操作前确认", acceptEdits: "自动接受编辑", bypassPermissions: "跳过权限确认", plan: "规划",
  done: "已完成", cancelled: "已取消", error: "出错", blocked: "已拦截", max_requests: "达到请求上限", stop_blocks_exhausted: "达到修正次数上限",
  idle: "空闲", running: "执行中", working: "执行中", failed: "失败", "needs you": "待确认",
  manual: "手动", auto: "自动", budget: "达到预算" };
const label = (value) => LABELS[value] || value;
const fmt = (n) => Number(n || 0).toLocaleString("zh-CN");
const short = (n) => { n = Number(n || 0); return n >= 1e6 ? (n / 1e6).toFixed(n >= 1e7 ? 0 : 1) + "M" : n >= 1e3 ? Math.round(n / 1e3) + "k" : String(n); };

const baseName = (p) => String(p || "").split(/[\\/]/).pop();

// 图标仅用于辨认动作，控件仍保留中文可访问名称。
function outlineIcon(path) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg"), p = document.createElementNS("http://www.w3.org/2000/svg", "path");
  svg.setAttribute("viewBox", "0 0 24 24"); svg.setAttribute("aria-hidden", "true"); p.setAttribute("d", path); svg.append(p); return svg;
}

const motionPreference = matchMedia("(prefers-reduced-motion: reduce)");
let reduce = motionPreference.matches;
motionPreference.addEventListener("change", (e) => { reduce = e.matches; });

const motionEase = "cubic-bezier(.16,1,.3,1)";
function revealSurface(node, dx = 0, dy = 6) {
  // 同一内容快速重开从当前画面接续，取消上一段动画，不叠加多个 transform。
  const previous = node.getAnimations().filter(a => a.id === "surface-reveal"), current = getComputedStyle(node);
  const start = {opacity:previous.length ? current.opacity : 0,transform:previous.length ? current.transform : `translate(${dx}px,${dy}px)`};
  previous.forEach(a => a.cancel());
  if (!reduce) { const animation = node.animate([start,{opacity:1,transform:"none"}], {duration:200,easing:motionEase}); animation.id = "surface-reveal"; }
}

const clock = (tz) => new Intl.DateTimeFormat("en-GB", { timeZone: tz, hour: "2-digit", minute: "2-digit", hour12: false }).format(new Date());

export {
  $, baseName, clock, el, fmt, label, motionEase, motionPreference, outlineIcon, reduce,
  revealSurface, short,
};
