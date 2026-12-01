/* ---------------- 可选视图加载：按实际入口请求，编辑器和 3D 各自回退 ---------------- */
// 脚本加载失败返回 false，供调用方决定回退；不在这里抛出新的业务异常。
function loadScript(src) {
  return new Promise(resolve => {
    const script = document.createElement("script");
    const finish = loaded => {
      clearTimeout(timeout);
      if (!loaded) script.remove();
      resolve(loaded);
    };
    const timeout = setTimeout(() => finish(false), 8000);
    script.src = src;
    script.onload = () => finish(true);
    script.onerror = () => finish(false);
    document.head.append(script);
  });
}
let threeReady;
function loadThreeFrom(src) {
  if (window.THREE) return Promise.resolve(window.THREE);
  // 若文件阅读器已经加载 Monaco，three.js 的 UMD 包会改走 AMD 导出。
  const fromAmd = () => new Promise(resolve => {
    const timeout = setTimeout(() => resolve(null), 8000);
    const finish = result => { clearTimeout(timeout); resolve(result?.WebGLRenderer ? result : null); };
    try { window.require([src], finish, () => finish(null)); }
    catch (_) { finish(null); }
  });
  if (window.define?.amd && typeof window.require === "function") return fromAmd();
  return loadScript(src).then(ok => ok && (window.THREE || (window.define?.amd && fromAmd())) || null);
}
function loadThree() {
  if (!threeReady) threeReady = loadThreeFrom("/vendor/design/three.min.js")
    .then(three => three || loadThreeFrom("https://cdn.jsdelivr.net/npm/three@0.149.0/build/three.min.js"))
    .then(three => { if (!three) threeReady = null; return three; });
  return threeReady;
}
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
  if (!monacoReady) monacoReady = loadMonacoFrom(MONACO_LOCAL).then((m) => m || loadMonacoFrom(MONACO));
  return monacoReady;
}

export {
  loadMonaco, loadThree,
};
