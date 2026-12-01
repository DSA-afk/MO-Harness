const root = document.documentElement;
const colors = new Map();
const consumers = new Set();
let styles;

export function canvasTheme() { return root.dataset.theme === "dark" ? "dark" : "light"; }

// Canvas 渐层和 WebGL 读取解析后的值，CSS 缓存随主题及样式热替换清空。
export function canvasColor(name) {
  if (!colors.has(name)) {
    styles ??= getComputedStyle(root);
    colors.set(name, styles.getPropertyValue(`--world-${name}`).trim());
  }
  return colors.get(name);
}

// 画布色均由六位 CSS 色值提供，画师仅决定笔触的不透明度。
export function canvasAlpha(name, opacity) {
  const alpha = Math.round(Math.min(1, Math.max(0, opacity)) * 255);
  return canvasColor(name) + alpha.toString(16).padStart(2, "0");
}

export function onCanvasTheme(update) {
  consumers.add(update);
  return () => consumers.delete(update);
}

export function refreshCanvasTheme() {
  colors.clear();
  styles = null;
  for (const update of consumers) update();
}

new MutationObserver(refreshCanvasTheme).observe(root, { attributes: true, attributeFilter: ["data-theme"] });
