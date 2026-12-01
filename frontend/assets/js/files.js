import { send } from "./connection.js";
import { loadMonaco } from "./dependencies.js";
import { $, baseName, el, motionEase, motionPreference, outlineIcon, reduce, revealSurface } from "./dom.js";
import { requestFrame } from "./frame-scheduler.js";
import { openChoice } from "./menus.js";
import { setWorkspace, workspace } from "./navigation.js";
import { openOutput, outputs } from "./outputs.js";
import { toggleRunScene } from "./scene.js";
import { conversation } from "./session-state.js";
import { renderVillageIllustration } from "./village-illustrations.js";
import { subscribeWorld } from "./world.js";

let editor = null;

let monacoApi = null, fileRenderVersion = 0, wordWrap = true;
const fileViews = new Map();
const textFileViews = new Map(); // CDN 不可用时，普通文本和差异预览也保留各自阅读位置。

function applyEditorTheme() {
  if (!monacoApi) return;
  const dark = document.documentElement.dataset.theme === "dark";
  const css = getComputedStyle(document.documentElement), color = (name) => css.getPropertyValue(name).trim();
  // 语法颜色沿用界面的语义色；只读内容不使用默认高饱和蓝红和编辑行边框。
  monacoApi.editor.defineTheme("mo-harness", { base: dark ? "vs-dark" : "vs", inherit: true,
    rules: [
      { token: "comment", foreground: color("--faint").slice(1) },
      { token: "keyword", foreground: color("--cyan").slice(1) },
      { token: "string", foreground: color("--ok").slice(1) },
      { token: "number", foreground: color("--gold").slice(1) },
      { token: "string.link", foreground: color("--cyan").slice(1) },
      { token: "keyword.md", foreground: color("--cyan").slice(1), fontStyle: "bold" }
    ], colors: { "editor.background": color("--pane"), "editor.foreground": color("--text"),
      "editorLineNumber.foreground": color("--faint"), "editorLineNumber.activeForeground": color("--muted"),
      "editor.selectionBackground": color("--active"), "editor.lineHighlightBorder": "#00000000" } });
  monacoApi.editor.setTheme("mo-harness");
}

// 关闭、Esc、外部点击共用同一交接；窄窗退场目录立即退出键盘导航，宽窗恢复常驻目录。
function syncFileTreeInteraction() { $("file-explorer").inert = innerWidth <= 720 && !$("files-workspace").classList.contains("show-tree"); }
function setFileTree(shown, restoreFocus = false) {
  $("files-workspace").classList.toggle("show-tree", shown); $("file-tree-toggle").setAttribute("aria-expanded", String(shown));
  syncFileTreeInteraction();
  if (shown && innerWidth <= 720) $("close-file-tree").focus({preventScroll: true});
  else if (restoreFocus) $("file-tree-toggle").focus({preventScroll: true});
}
$("file-tree-toggle").onclick = () => setFileTree(!$("files-workspace").classList.contains("show-tree"));
$("close-file-tree").onclick = () => setFileTree(false, true);
window.addEventListener("resize", syncFileTreeInteraction); syncFileTreeInteraction();
document.querySelector(".explorer-scrim").onclick = $("close-file-tree").onclick;
$("code-wrap").onclick = () => { wordWrap = !wordWrap; $("code-wrap").setAttribute("aria-pressed", String(wordWrap)); $("code-wrap").textContent = wordWrap ? "自动换行" : "不换行"; $("viewer").classList.toggle("src-wrap", wordWrap); if (editor) editor.updateOptions({ wordWrap: wordWrap ? "on" : "off" }); };

$("reader-more").replaceChildren(outlineIcon("M4 12h1M11.5 12h1M19 12h1"));

$("reader-more").onclick = () => openChoice($("reader-more"), "文件选项", [
  { label: "3D 运行视图", checked: !$("scene-panel").hidden, toggle: true, action: toggleRunScene },
  { label: "自动换行", checked: wordWrap, toggle: true, action: () => $("code-wrap").click() },
  { label: "返回对话", action: () => { setWorkspace("chat"); $("input").focus(); } }
]);

// 只按扩展名选择高亮语言，未知扩展名使用 plaintext。
function languageOf(path) {
  const ext = path.split(".").pop().toLowerCase();
  return ({ py: "python", js: "javascript", ts: "typescript", json: "json", md: "markdown", html: "html", css: "css",
    sh: "shell", toml: "ini", yaml: "yaml", yml: "yaml", rs: "rust", go: "go", kt: "kotlin", sql: "sql", pine: "javascript" })[ext] || "plaintext";
}

/* ---------------- 工作区：文件、实时修改预览和结果卡片 ---------------- */
const openFiles = new Map();   // 按 key 保存 {kind: file 或 change, path, content, error, rows, title}
let activeFile = "", view = "code";
let fileRead = null;

function setFileRead(path, error = false) {
  fileRead = path ? { path, error } : null;
  const feedback = $("file-read");
  feedback.hidden = !fileRead || view !== "code";
  feedback.dataset.state = path ? (error ? "error" : "loading") : "";
  $("file-read-message").textContent = !path ? "" : error
    ? "暂时无法读取 " + baseName(path) + "，请确认连接后重试。"
    : "正在读取 " + baseName(path) + "…";
  const retry = $("file-read-retry");
  const restoreFocus = !error && retry === document.activeElement;
  retry.hidden = !error;
  if (restoreFocus) $("viewer").focus({preventScroll: true});
}
// 连接中断时结束等待。重试仍走原来的只读请求，避免后台自动切走当前文件。
subscribeWorld("connection", connected => {
  if (connected === false && fileRead && !fileRead.error) setFileRead(fileRead.path, true);
});
$("file-read-retry").onclick = () => { if (fileRead?.error) openFile(fileRead.path); };
const KW = /^(def|class|return|if|elif|else|for|while|in|not|and|or|import|from|as|with|try|except|finally|raise|async|await|lambda|yield|const|let|var|function|new|true|false|null|None|True|False|self|this|export|fn|pub|use|match|struct|impl)$/;
function highlight(line) {
  // 单次遍历文本标记；后生成的高亮节点不会再次被其他规则匹配。
  const frag = document.createDocumentFragment();
  const re = /(#.*$|\/\/.*$)|("(?:[^"\\]|\\.)*"?|'(?:[^'\\]|\\.)*'?)|(\b\d[\d_.]*\b)|([A-Za-z_]\w*)|([^A-Za-z_\d"'#/]+|.)/g;
  let m;
  while ((m = re.exec(line))) {
    if (m[1]) frag.append(el("span", "cm", m[1]));
    else if (m[2]) frag.append(el("span", "st", m[2]));
    else if (m[3]) frag.append(el("span", "nm", m[3]));
    else if (m[4]) frag.append(KW.test(m[4]) ? el("span", "kw", m[4]) : document.createTextNode(m[4]));
    else frag.append(document.createTextNode(m[0]));
  }
  return frag;
}
// 将行号、差异标记和源码组装成 DOM；hunk 标题按纯文本显示。
function srcRow(n, mark, text, cls) {
  const row = el("div", cls || ""); const cell = el("span");
  if (cls === "hunk") cell.textContent = text; else cell.append(highlight(text));
  row.append(el("i", null, n === "" ? "" : String(n)), el("u", null, mark), cell); return row;
}
function changeRows(name, input) {
  // 根据 Edit、Write、MultiEdit 的输入构造拟写入内容；这里只生成预览行。
  const rows = [], path = input.file_path || input.path || "";
  if (name === "Write") {
    rows.push(["", "", `@@ ${path} · 新增内容 @@`, "hunk"]);
    String(input.content || "").split("\n").forEach((l, i) => rows.push([i + 1, "+", l, "add"]));
  } else {
    const edits = name === "MultiEdit" ? (input.edits || []) : [input];
    edits.forEach((e, k) => {
      rows.push(["", "", `@@ ${path}${edits.length > 1 ? ` · 第 ${k + 1}/${edits.length} 处修改` : ""} @@`, "hunk"]);
      String(e.old_string || "").split("\n").forEach((l) => rows.push(["", "-", l, "del"]));
      String(e.new_string || "").split("\n").forEach((l) => rows.push(["", "+", l, "add"]));
    });
  }
  return rows;
}
// 解析服务端 unified diff：区段头重置新文件行号，删除行不推进新行号。
function unifiedRows(text) {
  let n = 0;
  return String(text || "（无变更）").split("\n").map((l) => {
    const h = /^@@ -\d+(?:,\d+)? \+(\d+)/.exec(l);
    if (h) { n = Number(h[1]); return ["", "", l, "hunk"]; }
    if (l.startsWith("+++") || l.startsWith("---")) return ["", "", l, "hunk"];
    if (l.startsWith("+")) return [n++, "+", l.slice(1), "add"];
    if (l.startsWith("-")) return ["", "-", l.slice(1), "del"];
    return [n++, "", l.slice(1), ""];
  });
}
// 将修改预览缓存为 change 条目，切换代码视图并统计新增、删除行；不写入文件。
function showChange(key, title, rows, live) {
  openFiles.set(key, { kind: "change", path: title, rows });
  view = "code"; showFile(key);
  setLive(live, live ? `正在写入 ${baseName(title)}` : `待确认修改 · ${baseName(title)}`);
  const adds = rows.filter((r) => r[3] === "add").length, dels = rows.filter((r) => r[3] === "del").length;
  setFileMetadata(`${title} · +${adds} −${dels}`);
}
function setFileMetadata(value) { const status = $("cstat"); status.textContent = status.title = value; }
function setLive(on, text) { const s = $("cstate"); s.className = on ? "live" : "live still"; s.textContent = text; }
// 文件关闭按钮先阻止冒泡再删除缓存，必要时切到最后一个剩余文件。
// 文件和滚动位置按会话清空；showFile 同时使旧的异步渲染失效。
function resetFileView() {
  setFileRead(null);
  openFiles.clear();
  fileViews.clear();
  textFileViews.clear();
  activeFile = "";
  showFile("");
}

function renderFileTabs() {
  const bar = $("ftabs"); bar.replaceChildren();
  const keys = [...openFiles.keys()];
  for (const [key, f] of openFiles) {
    const group = el("div", "file-tab-group");
    const b = el("button", "file-tab", (f.kind === "change" ? "Δ " : "") + baseName(f.path));
    b.type = "button"; b.title = f.path; b.dataset.fileKey = key;
    b.setAttribute("role", "tab"); b.setAttribute("aria-selected", String(key === activeFile));
    b.setAttribute("aria-controls", "viewer"); b.tabIndex = key === activeFile ? 0 : -1;
    const close = () => {
      const index = keys.indexOf(key); openFiles.delete(key); fileViews.delete(key); textFileViews.delete(key);
      const remaining = [...openFiles.keys()];
      const next = activeFile === key ? remaining[Math.min(index, remaining.length - 1)] || "" : activeFile;
      showFile(next, true);
    };
    b.onclick = () => showFile(key, true);
    b.onkeydown = (event) => {
      let index = keys.indexOf(key);
      if (event.key === "ArrowRight") index = (index + 1) % keys.length;
      else if (event.key === "ArrowLeft") index = (index - 1 + keys.length) % keys.length;
      else if (event.key === "Home") index = 0;
      else if (event.key === "End") index = keys.length - 1;
      else if (event.key === "Delete") { event.preventDefault(); close(); return; }
      else return;
      event.preventDefault(); showFile(keys[index], true);
    };
    const x = el("button", "file-close"); x.type = "button"; x.append(outlineIcon("m6 6 12 12M18 6 6 18"));
    x.title = "关闭文件"; x.setAttribute("aria-label", "关闭文件 " + baseName(f.path)); x.onclick = close;
    group.append(b, x); bar.append(group);
  }
  if (workspace === "files") bar.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: "nearest", inline: "nearest" });
}
// 显示前销毁旧编辑器；无文件、修改预览、读取错误分别走独立分支。
// 异步加载 Monaco 后再次核对 activeFile；加载不可用时以普通源码行展示。
async function showFile(key, focusTab = false) {
  // 编辑器重建前保存当前阅读位置；版本号防止连续切换时旧加载结果覆盖新文件。
  if (editor && activeFile && openFiles.has(activeFile)) fileViews.set(activeFile, editor.saveViewState());
  else if (activeFile && openFiles.has(activeFile) && $("viewer").querySelector(".src")) textFileViews.set(activeFile, { top: $("viewer").scrollTop, left: $("viewer").scrollLeft });
  const renderVersion = ++fileRenderVersion;
  activeFile = openFiles.has(key) ? key : "";
  setView("code"); renderFileTabs();
  document.querySelectorAll("#treeroot button.file").forEach((b) => {
    if (b.dataset.path === openFiles.get(activeFile)?.path) b.setAttribute("aria-current", "true"); else b.removeAttribute("aria-current");
  });
  if (focusTab) {
    const tab = [...$("ftabs").querySelectorAll("[data-file-key]")].find((b) => b.dataset.fileKey === activeFile);
    (tab || $("viewer")).focus();
  }
  if (editor) { editor.dispose(); editor = null; }
  const box = $("viewer"); box.replaceChildren(); box.className = "view" + (wordWrap ? " src-wrap" : "");
  const f = openFiles.get(activeFile);
  const restoreTextPosition = () => { const saved = textFileViews.get(key); box.scrollTop = saved?.top || 0; box.scrollLeft = saved?.left || 0; };
  if (!f) {
    const empty = el("div", "blank");
    empty.append(renderVillageIllustration("signpost"), el("strong", null, "选择一个文件开始阅读"));
    box.append(empty); setFileMetadata(""); setLive(false, "空闲"); return;
  }
  if (f.kind === "change") {
    const pre = el("pre", "src"); f.rows.forEach((r) => pre.append(srcRow(...r))); box.append(pre);
    setFileMetadata(f.path); setLive(false, "修改预览"); restoreTextPosition(); return;
  }
  setFileMetadata(f.path);
  if (f.error) { box.append(el("div", "blank problem", `无法显示 ${f.path}：${f.error}`)); setLive(false, "读取失败"); return; }
  setLive(false, "加载编辑器"); box.append(el("div", "blank", "正在加载只读编辑器…"));
  const monaco = await loadMonaco();
  if (renderVersion !== fileRenderVersion || activeFile !== key) return;
  box.replaceChildren();
  if (!monaco) {
    const pre = el("pre", "src"); f.content.split("\n").forEach((l, i) => pre.append(srcRow(i + 1, "", l))); box.append(pre);
    setLive(false, "只读文本"); restoreTextPosition(); return;
  }
  box.className = "view mon"; monacoApi = monaco; applyEditorTheme();
  editor = monaco.editor.create(box, { value: f.content, language: languageOf(f.path), readOnly: true,
    automaticLayout: true, minimap: { enabled: false }, theme: "mo-harness", fontSize: 14, lineHeight: 22,
    wordWrap: wordWrap ? "on" : "off", fontFamily: "JetBrains Mono, Consolas, Microsoft YaHei UI, Microsoft YaHei, monospace",
    padding: { top: 14, bottom: 14 }, renderLineHighlight: "none", scrollBeyondLastLine: false,
    lineNumbersMinChars: 3, overviewRulerLanes: 0, hideCursorInOverviewRuler: true,
    unicodeHighlight: { ambiguousCharacters: false } });
  const saved = fileViews.get(key); if (saved) editor.restoreViewState(saved);
  setLive(false, "只读预览"); revealSurface(box, 0, 3);
}
// 这里只发送 open 请求；服务端 read_file 的返回通过 FileContent 进入 fileContent()。
function openFile(path) {
  const previousFocus = document.activeElement;
  setWorkspace("files"); setView("code"); setFileTree(false);
  if (previousFocus?.closest("[inert]") || !previousFocus?.getClientRects().length) $("viewer").focus({preventScroll: true});
  setFileRead(path, !send({ type: "open", path }));
}
function fileContent(e) {
  if (fileRead?.path === e.path) setFileRead(null);
  openFiles.set(e.path, { kind: "file", path: e.path, content: e.content, error: e.error });
  showFile(e.path);
}
// 切换代码和结果时同步按钮属性、hidden 和说明文字；若工作区收起则展开。
function setView(v) {
  view = v;
  $("viewer").parentElement.dataset.readerView = v;
  $("file-read").hidden = v !== "code" || !fileRead;
  document.querySelectorAll("[data-view]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.view === v)));
  $("viewer").hidden = v !== "code"; $("result").hidden = v !== "result"; $("ftabs").hidden = v !== "code";
  if ($("centre").classList.contains("idle")) setIdle(false);
}
document.querySelectorAll("[data-view]").forEach((b) => b.onclick = () => { if (b.dataset.view === "result") { const o = (outputs.get(conversation.id) || [])[0]; if (o) openOutput(o); else { setView("result"); $("result").replaceChildren(el("div", "blank", "当前会话暂无已完成的结果。")); } } else setView("code"); });
// 折叠只改变 DOM 类和按钮文案，并在下一帧通知三维场景调整尺寸。
function setIdle(on) {
  // 原“收起”入口改为返回对话，完整释放阅读区域并保留编辑器状态。
  $("centre").classList.remove("idle");
  if (on) setWorkspace("chat");
  requestFrame(() => { if (editor && workspace === "files") editor.layout(); });
}
$("fold").onclick = () => setIdle(true);
const divider = $("divider");
// 分割比例限制为 0.2 到 0.85；指针拖动和上下方向键共用此入口。
function setSplit(frac) { frac = Math.max(.2, Math.min(.85, frac)); const c = $("centre"); c.style.setProperty("--split", (frac * 100) + "fr"); c.style.setProperty("--rest", ((1 - frac) * 100) + "fr"); setIdle(false); }
divider.addEventListener("pointerdown", (e) => { divider.setPointerCapture(e.pointerId); const r = $("centre").getBoundingClientRect();
  const mv = (ev) => setSplit((ev.clientY - r.top) / r.height);
  divider.addEventListener("pointermove", mv); divider.addEventListener("pointerup", () => divider.removeEventListener("pointermove", mv), { once: true }); });
divider.addEventListener("keydown", (e) => { const cur = parseFloat($("centre").style.getPropertyValue("--split")) / 100 || .52; if (e.key === "ArrowUp") setSplit(cur - .05); if (e.key === "ArrowDown") setSplit(cur + .05); });

// 最近访问的文件倒序展示；最后访问的文件若已打开，会再次请求服务端刷新。
function setTouched(paths) {
  const list = $("touched"); list.replaceChildren();
  [...(paths || [])].reverse().forEach((path) => {
    const li = el("li", "click"); li.append(el("i", "dot"), el("span", null, path), el("small", null, ""));
    li.title = path; li.tabIndex = 0; li.setAttribute("role", "button"); li.onclick = () => openFile(path);
    li.onkeydown = (event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); openFile(path); } }; list.append(li);
  });
  if (!paths || !paths.length) list.append(el("li", "empty", "暂无访问记录"));
  $("touchsum").textContent = String((paths || []).length);
  const last = paths && paths[paths.length - 1];
  // 后台刷新只发送原读取请求，不触发用户打开文件时的工作区导航。
  if (last && openFiles.has(last) && openFiles.get(last).kind === "file") send({ type: "open", path: last });
}
// 按服务端状态显示 MCP 工具数和错误摘要，不在浏览器建立 MCP 连接。

// 文件点击发送 open；目录展开时发送 tree 并创建带 data-path 的子列表，收起时移除。
// 目录数据异步到达，无法只靠 auto 高度触发 CSS 过渡；保留每个列表的当前动画处理反向开合。
const treeMotions = new WeakMap();
function animateTreeList(list, close = false, fromHeight = null) {
  const height = fromHeight ?? list.getBoundingClientRect().height, opacity = getComputedStyle(list).opacity;
  treeMotions.get(list)?.cancel(); treeMotions.delete(list);
  if (reduce) { if (close) list.remove(); return; }
  const animation = list.animate([{blockSize:height + "px",opacity},{blockSize:(close ? 0 : list.scrollHeight) + "px",opacity:close ? 0 : 1}], {duration:close ? 160 : 220,easing:motionEase,fill:"both"});
  treeMotions.set(list, animation);
  animation.onfinish = () => {
    // 旧退场被重新打开替代后，不得删除当前显示的目录；完成后归还自然高度以接收新内容。
    if (treeMotions.get(list) !== animation) return;
    treeMotions.delete(list); if (close) list.remove(); animation.cancel();
  };
}
motionPreference.addEventListener("change", () => {
  if (reduce) document.querySelectorAll(".tree li>ul").forEach(list => treeMotions.get(list)?.finish());
});
function treeNode(entry) {
  const li = el("li"), button = el("button", entry.dir ? "dir" : "file"); button.type = "button";
  button.dataset.path = entry.path; button.title = entry.path;
  const chevron = outlineIcon("m9 5 7 7-7 7"); chevron.classList.add("tree-chevron");
  if (!entry.dir) chevron.style.visibility = "hidden";
  button.append(chevron, outlineIcon(entry.dir ? "M3 6h7l2 2h9v12H3z" : "M6 3h8l4 4v14H6zM14 3v5h4"), el("span", "tree-name", entry.name));
  if (entry.dir) button.setAttribute("aria-expanded", "false");
  else if (entry.path === openFiles.get(activeFile)?.path) button.setAttribute("aria-current", "true");
  li.append(button);
  if (!entry.dir) { button.onclick = () => openFile(entry.path); return li; }
  button.onclick = () => {
    const open = button.classList.toggle("open"); button.setAttribute("aria-expanded", String(open));
    const child = li.querySelector("ul");
    if (!open) {
      if (child) {
        child.inert = true; child.setAttribute("aria-hidden", "true"); animateTreeList(child, true);
      }
      return;
    }
    const list = child || el("ul"); list.inert = false; list.removeAttribute("aria-hidden");
    list.dataset.path = entry.path; if (!child) li.append(list);
    if (child) animateTreeList(list);
    send({ type: "tree", path: entry.path });
  };
  return li;
}
// 目录回复按 path 定位容器；已收起的退场列表不再接收迟到回复。
function treeLoaded(e) {
  const list = e.path === "" ? $("treeroot") : document.querySelector(`#treeroot ul[data-path="${CSS.escape(e.path)}"]`);
  if (!list || list.inert) return;
  const animated = !reduce && list.parentElement.tagName === "LI";
  const beforeHeight = animated ? list.getBoundingClientRect().height : 0;
  list.replaceChildren(...e.entries.map(treeNode));
  if (!e.entries.length) list.append(el("li", "empty", "（空）"));
  if (animated) animateTreeList(list, false, beforeHeight);
}

export {
  activeFile, applyEditorTheme, changeRows, editor, fileContent, resetFileView, openFile,
  openFiles, setFileTree, setLive, setTouched, setView, showChange, showFile,
  treeLoaded, unifiedRows, view,
};
