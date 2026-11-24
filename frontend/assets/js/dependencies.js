/* ---------------- 依赖加载：先 three.js，后 Monaco，避免 AMD 加载器捕获 three.js ---------------- */
// 脚本加载失败返回 false，供调用方决定回退；不在这里抛出新的业务异常。
function loadScript(src) {
  return new Promise((resolve) => { const s = document.createElement("script"); s.src = src; s.onload = () => resolve(true); s.onerror = () => resolve(false); document.head.append(s); });
}
const threeReady = loadScript("/vendor/design/three.min.js")
  .then((ok) => ok || loadScript("https://cdn.jsdelivr.net/npm/three@0.149.0/build/three.min.js"))
  .then(() => window.THREE || null);
const MONACO = "https://cdn.jsdelivr.net/npm/monaco-editor@0.56.0/min/vs";
const MONACO_LOCAL = "/vendor/monaco/vs";  // 执行 mo-harness --vendor-monaco 后提供的本地资源路径

let monacoReady = null;

// 样式表最多等待 8 秒；失败或超时时移除节点并返回 false。
function loadStylesheet(href) {
  return new Promise((resolve) => {
    const link = document.createElement("link"); link.rel = "stylesheet"; link.href = href;
    const timer = setTimeout(() => { link.remove(); resolve(false); }, 8000);
    link.onload = () => { clearTimeout(timer); resolve(true); };
    link.onerror = () => { clearTimeout(timer); link.remove(); resolve(false); };
    document.head.append(link);
  });
}
// Monaco 的脚本、样式和 AMD 模块都需就绪；保留 10 秒等待及返回 null 的失败路径。
function loadMonacoFrom(base) {
  return new Promise((resolve) => {
    let cssReady = false;
    const script = document.createElement("script");
    script.src = base + "/loader.js";
    script.onerror = () => resolve(null);
    script.onload = () => {
      try {
        const styled = loadStylesheet(base + "/editor/editor.main.css");
        styled.then((ok) => { cssReady = ok; if (ok && window.monaco) resolve(window.monaco); });
        window.require.config({ paths: { vs: base }, "vs/nls": { availableLanguages: { "*": "zh-cn" } } });
        window.require(["vs/editor/editor.main"], () => { styled.then((ok) => resolve(ok ? window.monaco : null)); }, () => resolve(null));
      } catch (e) { resolve(null); }
    };
    document.head.append(script);
    setTimeout(() => resolve(cssReady ? window.monaco || null : null), 10000);
  });
}
// 缓存加载 Promise，等待 three.js 完成后再加载 Monaco，避免重复装载。
function loadMonaco() {
  // 优先本地副本，再尝试 CDN；两者均不可用时，调用方回退到普通文本视图。
  if (!monacoReady) monacoReady = threeReady.then(() => loadMonacoFrom(MONACO_LOCAL)).then((m) => m || loadMonacoFrom(MONACO));
  return monacoReady;
}

export {
  loadMonaco, threeReady,
};
