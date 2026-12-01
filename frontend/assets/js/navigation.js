import * as backgroundRun from "./background.js";
import * as evaluation from "./evaluation.js";
import { hideMenu, input, syncSubmit } from "./composer.js";
import { $, el, motionEase, motionPreference, reduce, revealSurface } from "./dom.js";
import { applyEditorTheme, editor, setFileTree, view } from "./files.js";
import { requestFrame } from "./frame-scheduler.js";
import {
  choice, choiceAnchor, closeChoice, closeUsage, closeWorkspaceMenu,
  toggleWorkspaceMenu, usagePopover,
} from "./menus.js";
import { newTab } from "./sessions.js";
import { DRAFT_SESSION, conversation } from "./session-state.js";
import { subscribeWorld } from "./world.js";

/* ---------------- 展示工作区：不发送新协议，只切换原有界面的可见性 ---------------- */

// 空会话把欢迎语和输入框视为一个整体，首条消息沿用原输入框节点。
const chatSurface = $("chat-workspace").querySelector(".chat");
function syncEmptyChat() {
  const empty = !$("log").children.length;
  if (chatSurface.classList.contains("is-empty") === empty) return;
  const form = $("form"), before = form.getBoundingClientRect(); form.getAnimations().forEach((a) => a.cancel());
  chatSurface.classList.toggle("is-empty", empty);
  const after = form.getBoundingClientRect();
  if (!reduce && !$("chat-workspace").hidden && before.height && after.height) {
    form.animate([{ transform: `translateY(${before.top-after.top}px)` }, { transform: "none" }], { duration: 300, easing: motionEase });
    if (empty) revealSurface(chatSurface.querySelector(".welcome"), 0, 0);
  }
}
new MutationObserver(syncEmptyChat).observe($("log"), { childList: true });
const workspaceNode = (name) => ["chat", "tasks"].includes(name) ? $("chat-workspace") : name === "files" ? $("files-workspace") : name === "evaluation" ? $("evaluation-workspace") : $("utility-panel");
function transitionWorkspace(previous, next) {
  const to = workspaceNode(next);
  // 逻辑状态立即交接；CSS 只保留短暂退场画面，输入、消息和编辑器实例均不重建。
  [$("chat-workspace"), $("files-workspace"), $("utility-panel"), $("evaluation-workspace")].forEach((node) => { node.hidden = node !== to; node.inert = node !== to; node.style.pointerEvents = ""; });
  if (previous !== next && workspaceNode(previous) === to) revealSurface(to, 0, 4);
}
let workspace = "chat";
// 只有用户点“新建会话”才请求一份空任务。普通返回任务页沿用原观察记录。
let freshTaskOnEntry = false;
function beginNewEntry() {
  freshTaskOnEntry = true;
  setWorkspace("chat");
}
const pageScrollPositions = new Map();
const narrowWorkspace = matchMedia("(max-width: 720px)");
let sidebarPreference = null;
try { const saved = localStorage.getItem("mo-harness-sidebar"); if (saved === "expanded" || saved === "collapsed") sidebarPreference = saved; } catch (_) {}
function setSidebar(collapsed, persist = false) {
  const previousFocus = document.activeElement;
  $("app").classList.toggle("sidebar-collapsed", collapsed);
  const sidebarOverlaysContent = narrowWorkspace.matches && !collapsed;
  $("sidebar-dismiss").hidden = !sidebarOverlaysContent;
  $("workspace-stage").inert = sidebarOverlaysContent;
  $("sidebar-toggle").setAttribute("aria-expanded", String(!collapsed));
  const text = collapsed ? "展开侧边栏" : "折叠侧边栏"; $("sidebar-toggle").setAttribute("aria-label", text); $("sidebar-toggle").dataset.tooltip = text;
  // 收起后不再插入重复会话按钮，原列表或品牌上的焦点交给仍可见的展开按钮。
  if (collapsed && ($("sidebar-recent").contains(previousFocus) || $("brand").contains(previousFocus) || previousFocus === $("nav-sessions"))) $("sidebar-toggle").focus();
  if (persist) { sidebarPreference = collapsed ? "collapsed" : "expanded"; try { localStorage.setItem("mo-harness-sidebar", sidebarPreference); } catch (_) {} }
  requestFrame(() => { if (editor && workspace === "files") editor.layout(); });
}
const syncSidebar = () => setSidebar(narrowWorkspace.matches || sidebarPreference === "collapsed");
syncSidebar();
// 窄窗展开为临时覆盖层，桌面仍沿用用户的侧栏宽度偏好。
$("sidebar-toggle").onclick = () => setSidebar(!$("app").classList.contains("sidebar-collapsed"), !narrowWorkspace.matches);
narrowWorkspace.addEventListener("change", syncSidebar);
$("sidebar-dismiss").onclick = () => { setSidebar(true); $("sidebar-toggle").focus(); };
$("workspace-nav").addEventListener("click", event => {
  if (!$("sidebar-dismiss").hidden && event.target.closest("[data-workspace],#nav-new,.stab")) setSidebar(true);
}, true);
// 会话列表单独保存折叠偏好；隐藏现有节点，不清空会话、阅读位置或输入草稿。
let recentCollapsed = false, recentMotion = null, recentScrollTop = 0;
function setRecentCollapsed(collapsed, persist = false, animated = persist) {
  const bar = $("stabs"), toggle = $("recent-toggle");
  const changed = recentCollapsed !== collapsed, wasHidden = bar.hidden;
  // 反向点击从当前画面接续；逻辑状态立即切换，不等退场结束才接受下一次点击。
  const current = getComputedStyle(bar);
  const start = { opacity: wasHidden ? 0 : current.opacity, transform: wasHidden ? "translateY(-6px)" : current.transform };
  if (recentMotion) { recentMotion.cancel(); recentMotion = null; }
  if (collapsed && !wasHidden) recentScrollTop = bar.scrollTop;
  recentCollapsed = collapsed;
  // 列表内操作菜单也随折叠关闭，防止菜单留在已隐藏的会话行旁。
  const menuOpen = $("choice-popover").matches(":popover-open") && choiceAnchor?.closest("#stabs");
  if (collapsed && menuOpen) closeChoice(false);
  if (collapsed && (bar.contains(document.activeElement) || menuOpen)) toggle.focus();
  // 退场中的行不可聚焦或点击；展开后恢复原列表及阅读位置。
  bar.inert = collapsed;
  bar.setAttribute("aria-hidden", String(collapsed));
  toggle.setAttribute("aria-expanded", String(!collapsed));
  toggle.setAttribute("aria-label", collapsed ? "展开最近会话" : "收起最近会话");
  if (persist) { try { localStorage.setItem("mo-harness-recent-collapsed", String(collapsed)); } catch (_) { /* 存储不可用时仍可折叠当前页面。 */ } }
  if (!animated || !changed || reduce || $("app").classList.contains("sidebar-collapsed")) {
    bar.hidden = collapsed;
    if (!collapsed && (wasHidden || changed)) bar.scrollTop = recentScrollTop;
    return;
  }
  bar.hidden = false;
  if (!collapsed) bar.scrollTop = recentScrollTop;
  const animation = bar.animate([start, { opacity: collapsed ? 0 : 1, transform: collapsed ? "translateY(-6px)" : "none" }], { duration: collapsed ? 160 : 220, easing: motionEase, fill: "both" });
  recentMotion = animation;
  animation.onfinish = () => {
    // 旧动画被反向操作替代后，不再覆盖新的展开状态。
    if (recentMotion !== animation) return;
    bar.hidden = recentCollapsed;
    animation.cancel(); recentMotion = null;
  };
}
try { recentCollapsed = localStorage.getItem("mo-harness-recent-collapsed") === "true"; } catch (_) {}
setRecentCollapsed(recentCollapsed);
// 鼠标及键盘开合使用同样的短过渡；初始化和减少动态效果直接落到最终状态。
$("recent-toggle").onclick = () => setRecentCollapsed(!recentCollapsed, true, true);
motionPreference.addEventListener("change", () => { if (reduce) setRecentCollapsed(recentCollapsed); });

let themeChoice = "light";
try { const saved = localStorage.getItem("mo-harness-theme"); if (["light", "dark"].includes(saved)) themeChoice = saved; } catch (_) { /* 存储不可用时仍可切换本次页面主题。 */ }

function applyTheme() {
  const dark = themeChoice === "dark";
  document.documentElement.dataset.theme = dark ? "dark" : "light";
  $("theme-label").textContent = dark ? "深色" : "浅色";
  const next = dark ? "浅色" : "深色";
  $("theme-toggle").setAttribute("aria-label", `切换到${next}主题`);
  $("theme-toggle").title = `切换到${next}主题`;
  // 图标显示切换目标，中文可访问名称保留；不重复展示整段操作解释。
  $("theme-toggle").querySelector("svg").innerHTML = dark
    ? '<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5"/>'
    : '<path d="M20 14.3A8.5 8.5 0 0 1 9.7 4a8.5 8.5 0 1 0 10.3 10.3Z"/>';
  applyEditorTheme();
}
$("theme-toggle").onclick = () => {
  closeChoice(false); closeUsage(false); hideMenu();
  // 首次默认亮色，点击后直接切换当前实际显示的明暗状态。
  themeChoice = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  try { localStorage.setItem("mo-harness-theme", themeChoice); } catch (_) {} applyTheme();
};

function closePanel(restoreFocus = true) {
  // 原展示入口保留为返回会话；主导航已不再打开独立面板。
  setWorkspace("chat"); if (restoreFocus) input.focus();
}

const utilitySelections = { extensions: "agents" };
const utilityGroups = { extensions: [["agents", "Agent"], ["mcp", "MCP 服务"], ["integrations", "未接入"]] };
function selectUtilityTab(group, key, focus = false) {
  utilitySelections[group] = key;
  const section = document.querySelector(`[data-panel-content="${group}"]`);
  section.querySelectorAll("[data-utility-view]").forEach((node) => { node.hidden = node.dataset.utilityView !== key; });
  $("utility-tabs").querySelectorAll("button").forEach((button) => {
    const selected = button.dataset.viewKey === key;
    button.setAttribute("aria-selected", String(selected)); button.tabIndex = selected ? 0 : -1;
    if (selected && focus) button.focus();
  });
  $("utility-panel").querySelector(".utility-scroll").scrollTop = 0;
  if (focus) revealSurface($("utility-view-" + key), 0, 3);
}
function renderUtilityTabs(group) {
  const tabs = $("utility-tabs"), items = utilityGroups[group]; tabs.replaceChildren(); tabs.hidden = !items;
  if (!items) return;
  tabs.setAttribute("aria-label", "扩展内容");
  items.forEach(([key, label], index) => {
    const button = el("button", null, label); button.type = "button"; button.id = "utility-tab-" + key; button.dataset.viewKey = key;
    button.setAttribute("role", "tab"); button.setAttribute("aria-controls", "utility-view-" + key);
    button.onclick = () => selectUtilityTab(group, key, true);
    button.onkeydown = (event) => {
      let next = index;
      if (event.key === "ArrowRight") next = (index + 1) % items.length;
      else if (event.key === "ArrowLeft") next = (index - 1 + items.length) % items.length;
      else if (event.key === "Home") next = 0;
      else if (event.key === "End") next = items.length - 1;
      else return;
      event.preventDefault(); selectUtilityTab(group, items[next][0], true);
    };
    tabs.append(button);
  });
  selectUtilityTab(group, utilitySelections[group]);
}
function openPanel(name, launcher) {
  setWorkspace(name === "sessions" ? "chat" : name);
}
function setWorkspace(next, { freshTask = freshTaskOnEntry } = {}) {
  if (next === "settings") { toggleWorkspaceMenu(); return; }
  closeWorkspaceMenu(false);
  if (!["chat", "files", "tasks", "evaluation", "extensions", "settings"].includes(next)) return;
  const previousFocus = document.activeElement, previous = workspace;
  if (previous === "tasks" && next !== "tasks") backgroundRun.close();
  if (previous === "evaluation" && next !== "evaluation") evaluation.close();
  if (workspaceNode(previous) === $("utility-panel")) pageScrollPositions.set(previous, $("utility-panel").querySelector(".utility-scroll").scrollTop);
  closeChoice(false); closeUsage(false); hideMenu(); workspace = next;
  if (next === "tasks" || next === "chat") {
    const taskMode = next === "tasks";
    $("chat-workspace").dataset.entryMode = taskMode ? "task" : "chat";
    $("chat-workspace").setAttribute("aria-label", taskMode ? "后台任务" : "Agent 对话");
    $("entry-task").checked = taskMode;
    $("entry-chat").checked = !taskMode;
    $("background-run").hidden = !taskMode;
    if (taskMode && previous !== "tasks") {
      freshTaskOnEntry = false;
      backgroundRun.open({fresh: freshTask && (conversation.id === DRAFT_SESSION || !conversation.snapshot)});
    }
  } else if (next === "evaluation") {
    if (previous !== "evaluation") evaluation.open();
  } else if (next === "extensions") {
    $("panel-title").textContent = "Agent 与扩展";
    document.querySelectorAll("[data-panel-content]").forEach((node) => { node.hidden = node.dataset.panelContent !== next; });
    renderUtilityTabs(next); $("utility-panel").dataset.kind = next;
  }
  syncSubmit();
  transitionWorkspace(previous, next);
  document.querySelectorAll("[data-workspace]").forEach((button) => { const active = button.dataset.workspace === next; button.classList.toggle("active", active); if (active) button.setAttribute("aria-current", "page"); else button.removeAttribute("aria-current"); });
  $("fold").setAttribute("aria-expanded", String(next === "files"));
  // 可见导航保持焦点；内容控件被隐藏时才将焦点交给目标页。
  if (previousFocus !== document.body && (previousFocus.closest("[inert]") || !previousFocus.getClientRects().length)) {
    (next === "chat" ? input : next === "tasks" ? $("entry-task") : next === "evaluation" ? $("eval-title") : next === "files" ? view === "result" ? $("result") : $("viewer") : $("panel-title")).focus();
  }
  if (workspaceNode(next) === $("utility-panel")) $("utility-panel").querySelector(".utility-scroll").scrollTop = pageScrollPositions.get(next) || 0;
  requestFrame(() => { if (editor && workspace === "files") editor.layout(); });
}

const evaluationEntry = $("nav-evaluation"), evaluationDot = $("nav-evaluation-status");
subscribeWorld("evaluation", fact => {
  const status = fact?.status;
  const descriptions = [];
  if (fact?.running) descriptions.push("有评测正在运行");
  if (status === "review") descriptions.push("有评测运行需核对");
  const description = descriptions.join("，");
  evaluationDot.hidden = !description;
  evaluationDot.toggleAttribute("data-running", !!fact?.running);
  evaluationDot.dataset.status = status || "";
  evaluationEntry.dataset.tooltip = description ? `评测 · ${description}` : "评测";
  if (description) evaluationEntry.setAttribute("aria-description", description);
  else evaluationEntry.removeAttribute("aria-description");
});
document.addEventListener("visibilitychange", () => {
  evaluationDot.style.animationPlayState = document.hidden ? "paused" : "";
});

// 主导航重复点击当前功能页时返回对话；切换其他入口仍直接打开目标页。
// 仅按钮点击使用切换语义，程序调用 setWorkspace（如打开另一个文件）继续保持幂等。
document.querySelectorAll("[data-workspace]").forEach((b) => {
  b.onclick = () => {
    const target = b.dataset.workspace;
    setWorkspace(target !== "chat" && workspace === target ? "chat" : target);
  };
});
// 新建只进入本地空白草稿；首次提交时才复用 tab_new 创建真实会话。
$("nav-new").onclick = newTab;
$("entry-chat").onchange = () => setWorkspace("chat");
$("entry-task").onchange = () => setWorkspace("tasks");
document.querySelectorAll("[data-panel]").forEach((b) => { b.onclick = () => openPanel(b.dataset.panel, b); });
$("close-panel").onclick = () => closePanel(); $("panel-backdrop").onclick = () => closePanel();
// 面板打开时 Esc 先关闭面板，不让同一次按键同时取消后台任务。
document.addEventListener("keydown", (e) => {
  if ($("workspace-popover").matches(":popover-open")) {
    if (e.key === "Escape") { e.preventDefault(); e.stopImmediatePropagation(); closeWorkspaceMenu(); return; }
  } else if (usagePopover.matches(":popover-open")) {
    if (e.key === "Escape") { e.preventDefault(); e.stopImmediatePropagation(); closeUsage(); return; }
    if (e.key === "Tab") closeUsage();
  } else if (choice.matches(":popover-open")) {
    if (e.key === "Escape") { e.preventDefault(); e.stopImmediatePropagation(); closeChoice(); return; }
    if (e.key === "Tab") closeChoice();
  } else if (e.key === "Escape" && !$("sidebar-dismiss").hidden) {
    e.preventDefault(); e.stopImmediatePropagation(); setSidebar(true); $("sidebar-toggle").focus();
  } else if (e.key === "Escape" && $("files-workspace").classList.contains("show-tree") && narrowWorkspace.matches) {
    e.preventDefault(); e.stopImmediatePropagation(); setFileTree(false, true);
  }
}, true);

export {
  applyTheme, beginNewEntry, setWorkspace, workspace,
};
