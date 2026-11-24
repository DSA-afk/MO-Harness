import { $ } from "./dom.js";

// 原生桥只暴露窗口动作；窗口与页面共用主题，不增加后端消息类型。
window.moDesktopState = (maximized) => {
  const b = $("window-maximize"); b.title = maximized ? "还原" : "最大化";
  b.setAttribute("aria-label", b.title + "窗口");
  b.querySelector("path").setAttribute("d", maximized ? "M5.5 5.5h7v7h-7zM3.5 10.5v-7h7" : "M3.5 3.5h9v9h-9z");
};
function initializeDesktop() {
  if (!window.pywebview?.api || document.documentElement.classList.contains("desktop-shell")) return;
  document.documentElement.classList.add("desktop-shell"); $("window-titlebar").hidden = false;
  const root = $("app"); let departing = false;
  if (!matchMedia("(prefers-reduced-motion:reduce)").matches) root.animate([{opacity:.6},{opacity:1}], {duration:180,easing:"ease-out"});
  const action = async (method) => {
    const exit = method === "close" || method === "minimize";
    if (exit && departing) return;
    let animation = null;
    const restoreTarget = exit ? document.activeElement : null;
    try {
      // 原生退出／最小化前只退场页面，不改变后端任务或桥接动作；失败及恢复后撤销透明度。
      if (exit) {
        departing = true; root.inert = true;
        if (!matchMedia("(prefers-reduced-motion:reduce)").matches) {
          animation = root.animate([{opacity:1},{opacity:0}], {duration:120,easing:"ease-out",fill:"forwards"});
          await animation.finished;
        }
      }
      const state = await window.pywebview.api[method](); if (state) window.moDesktopState(state.maximized);
    }
    catch (_) { $("window-titlebar").title = "窗口操作暂不可用，请使用系统窗口快捷键"; }
    finally { animation?.cancel(); if (exit) { departing = false; root.inert = false; if (restoreTarget?.isConnected && !restoreTarget.closest("[inert]")) restoreTarget.focus({preventScroll:true}); } }
  };
  $("window-minimize").onclick = () => action("minimize");
  $("window-maximize").onclick = () => action("toggle_maximize");
  $("window-close").onclick = () => action("close");
  $("window-drag").ondblclick = () => action("toggle_maximize");
  action("get_state");
}
window.addEventListener("pywebviewready", initializeDesktop);
initializeDesktop();
