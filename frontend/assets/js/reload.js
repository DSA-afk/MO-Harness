import { editor } from "./files.js";
import { token } from "./access.js";
import * as backgroundRun from "./background.js";
import { childRuns, openChild, selectedChild } from "./children.js";
import { hasImageDrafts } from "./chat-images.js";
import { input, sharedDraft } from "./composer.js";
import { ws } from "./connection.js";
import { $ } from "./dom.js";
import { canReload as evaluationCanReload } from "./evaluation.js";
import { syncSelectors } from "./menus.js";
import { modelSettingsDialog } from "./model-settings.js";
import { requestFrame } from "./frame-scheduler.js";
import { refreshCanvasTheme } from "./theme-tokens.js";
import { setWorkspace, workspace } from "./navigation.js";
import { DRAFT_SESSION, approvals, composerDrafts, conversation, responseStates, sessionStates } from "./session-state.js";
import { newTab, restoreComposer, switchTo } from "./sessions.js";

// 快照只供同一窗口、同一服务令牌的一次前端刷新使用；不构成聊天持久化。
const frontendReloadKey = "mo-harness-frontend-reload:" + token;
let frontendRestore = null;
try {
  const saved = JSON.parse(sessionStorage.getItem(frontendReloadKey) || "null");
  if (saved?.version === 1 && Date.now() - saved.savedAt < 300000) frontendRestore = saved;
  else sessionStorage.removeItem(frontendReloadKey);
} catch (_) { /* 禁止存储或损坏快照不阻止正常连接。 */ }

function frontendCanReload() {
  return !!conversation.snapshot && !!ws && ws.readyState === WebSocket.OPEN && !conversation.busy && !conversation.pendingCreation && !approvals.length
    && !hasImageDrafts() // 图片草稿只驻留本页，等发送或移除后再重载代码。
    && !modelSettingsDialog.open
    && evaluationCanReload()
    && backgroundRun.canReload()
    && !responseStates.size && !conversation.tabs.some(tab => tab.busy || tab.waiting)
    && ![...childRuns.values()].some(run => run.status === "working");
}
function saveFrontendState() {
  const drafts = new Map(composerDrafts); drafts.set(conversation.id, sharedDraft());
  const snapshot = { version:1, savedAt:Date.now(), session: conversation.id, workspace, sessionDraft: conversation.draft,
    drafts:[...drafts], child:selectedChild, scroll:$("log").scrollTop,
    focus:document.activeElement === input, selection:[input.selectionStart, input.selectionEnd] };
  try { sessionStorage.setItem(frontendReloadKey, JSON.stringify(snapshot)); return true; }
  catch (_) {
    // 无法可靠保存时不刷新有草稿的页面；继续轮询，CSS热更新仍可使用。
    return ![...drafts.values()].some(text => text) && conversation.id !== DRAFT_SESSION;
  }
}
function restoreFrontendState() {
  const saved = frontendRestore; if (!saved || !conversation.tabs.length) return;
  frontendRestore = null;
  try { sessionStorage.removeItem(frontendReloadKey); } catch (_) {}
  const valid = new Set(conversation.tabs.map(tab => tab.id));
  // 恢复等待期间新输入的文字优先，防止较早的刷新快照覆盖它。
  const typed = input.value, initial = conversation.id;
  for (const entry of Array.isArray(saved.drafts) ? saved.drafts : []) {
    if (Array.isArray(entry) && typeof entry[1] === "string" && (valid.has(entry[0]) || entry[0] === DRAFT_SESSION)) composerDrafts.set(entry[0], entry[1]);
  }
  if (typed) composerDrafts.set(initial, typed);
  restoreComposer(composerDrafts.get(initial) || "");
  const target = saved.session === DRAFT_SESSION ? saved.sessionDraft?.baseTab : saved.session;
  if (valid.has(target)) switchTo(target, sessionStates.get(target));
  if (saved.session === DRAFT_SESSION && conversation.snapshot) {
    newTab();
    if (conversation.draft && saved.sessionDraft) {
      if (conversation.draft.chat_models.includes(saved.sessionDraft.model)) conversation.draft.model = saved.sessionDraft.model;
      if (["default", "acceptEdits", "bypassPermissions", "plan"].includes(saved.sessionDraft.mode)) conversation.draft.mode = saved.sessionDraft.mode;
      conversation.snapshot.model = conversation.draft.model; conversation.snapshot.mode = conversation.draft.mode;
      $("model").value = conversation.snapshot.model; $("mode").value = conversation.snapshot.mode; syncSelectors();
    }
  }
  restoreComposer(composerDrafts.get(conversation.id) || "");
  if (["chat", "files", "tasks", "extensions"].includes(saved.workspace)) setWorkspace(saved.workspace, {freshTask:false});
  if (childRuns.has(saved.child)) openChild(saved.child);
  requestFrame(() => {
    if (Number.isFinite(saved.scroll)) $("log").scrollTop = saved.scroll;
    if (saved.focus) { input.focus({preventScroll:true}); if (Array.isArray(saved.selection)) input.setSelectionRange(...saved.selection); }
  });
}

// 所有新样式都加载成功后才一起替换，主题和布局继续按 HTML 声明的顺序层叠。
async function replaceStyles(revision, signal) {
  const links = [...document.querySelectorAll("link[data-workbench-style]")];
  const replacements = links.map(link => {
    const next = link.cloneNode();
    const url = new URL(link.href);
    next.href = url.pathname.replace(/^\/assets\/[^/]+\//, "/assets/" + revision + "/");
    next.media = "not all";
    return next;
  });

  try {
    await Promise.all(replacements.map((next, i) => new Promise((resolve, reject) => {
      next.onload = resolve;
      next.onerror = reject;
      signal.addEventListener("abort", reject, { once: true });
      links[i].after(next);
    })));
    replacements.forEach((next, i) => {
      next.media = links[i].media;
      links[i].remove();
    });
    refreshCanvasTheme();
  } catch (error) {
    replacements.forEach(link => link.remove());
    throw error;
  }
}

function startFrontendReload() {
  if (!token || !["127.0.0.1", "localhost"].includes(location.hostname)) return;
  // 读取实际加载的版本，即使资源恰好在第一次轮询前保存也能发现变化。
  const versionOf = url => new URL(url).pathname.match(/^\/assets\/([a-f0-9]{16})\//)?.[1];
  const bootCode = versionOf(import.meta.url);
  let appliedStyle = versionOf(document.querySelector("link[data-workbench-style]").href);
  if (!bootCode || !appliedStyle) return;

  let candidate, timer, request, stopped = false;
  async function inspect() {
    request = new AbortController();
    const timeout = setTimeout(() => request.abort(), 5000);
    try {
      const response = await fetch(location.pathname, { method: "HEAD", cache: "no-store", signal: request.signal });
      const code = response.headers.get("X-Workbench-Code");
      const style = response.headers.get("X-Workbench-Style");
      if (!response.ok || !code || !style) return;
      // 连续两轮版本稳定才应用，编辑器正在写入或暂时断线时保留现有页面。
      const revision = code + "-" + style;
      if (candidate !== revision) { candidate = revision; return; }
      if (code !== bootCode) {
        if (frontendRestore || !frontendCanReload()) return;
        // 确认候选页面已写完并且版本仍一致，再次检查等待期间到达的审批或输入。
        const page = await fetch(location.pathname, { cache: "no-store", signal: request.signal });
        if (!page.ok || page.headers.get("X-Workbench-Code") !== code) return;
        const html = await page.text();
        if (!/<\/html>\s*$/i.test(html)) return;
        const next = new DOMParser().parseFromString(html, "text/html");
        if (!next.getElementById("app") || !next.getElementById("input") || !next.querySelector("script[type=module][src]")) return;
        if (!stopped && frontendCanReload() && saveFrontendState()) {
          stopped = true;
          location.reload();
        }
      } else if (style !== appliedStyle) {
        await replaceStyles(style, request.signal);
        appliedStyle = style;
        if (editor && workspace === "files") requestFrame(() => editor.layout());
      }
    } catch (_) {
      // 下次轮询重试，草稿、审批及底层 WebSocket 均由原页面继续持有。
    } finally {
      clearTimeout(timeout);
      if (!stopped) timer = setTimeout(inspect, document.hidden ? 5000 : 1000);
    }
  }

  window.addEventListener("pagehide", () => {
    stopped = true;
    clearTimeout(timer);
    request?.abort();
  }, { once: true });
  timer = setTimeout(inspect, 1000);
}

export {
  restoreFrontendState, startFrontendReload,
};
