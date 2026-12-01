import { hideMenu } from "./composer.js";
import { $, el, outlineIcon } from "./dom.js";
import { setFileTree } from "./files.js";
import { requestFrame } from "./frame-scheduler.js";
import { conversation } from "./session-state.js";

/* 统一轻菜单：仅代理原 select/change 与展示动作，不添加后端命令。 */
const choice = $("choice-popover");
let choiceAnchor = null;
function closeChoice(restore = true) {
  if (!choice.matches(":popover-open")) return;
  choice.hidePopover();
  if (choiceAnchor) { choiceAnchor.setAttribute("aria-expanded", "false"); if (restore && choiceAnchor.getClientRects().length) choiceAnchor.focus(); }
}
choice.addEventListener("toggle", () => { if (!choice.matches(":popover-open") && choiceAnchor) choiceAnchor.setAttribute("aria-expanded", "false"); });
function placeChoice() {
  if (!choiceAnchor || !choice.matches(":popover-open")) return;
  const r = choiceAnchor.getBoundingClientRect();
  // 工作区切换或滚动离开视口后，菜单不能悬在别的控件上。
  if (!choiceAnchor.getClientRects().length || choiceAnchor.closest("[inert]") || r.bottom <= 0 || r.top >= innerHeight) {
    closeChoice(false);
    return;
  }
  // 先约束实际可用高度，再定位，长菜单不跨过触发器，始终允许再次点击收起。
  choice.style.maxHeight = Math.min(440, innerHeight - 24) + "px";
  const roomAbove = r.top - 20, roomBelow = innerHeight - r.bottom - 20;
  const above = choice.offsetHeight > roomBelow && roomAbove > roomBelow;
  choice.style.maxHeight = Math.min(440, Math.max(80, above ? roomAbove : roomBelow)) + "px";
  const w = choice.offsetWidth, h = choice.offsetHeight;
  choice.style.left = Math.max(12, Math.min(r.left, innerWidth - w - 12)) + "px";
  choice.style.top = Math.max(12, Math.min(above ? r.top - h - 8 : r.bottom + 8, innerHeight - h - 12)) + "px";
}
function openChoice(anchor, title, items, empty = "暂无可用选项") {
  if (choice.matches(":popover-open") && choiceAnchor === anchor) { closeChoice(); return; }
  closeWorkspaceMenu(false); closeChoice(false); closeUsage(false); hideMenu();
  choiceAnchor = anchor; choice.replaceChildren();
  choice.dataset.kind = anchor.id;
  const list = el("div"); list.setAttribute("role", "menu"); list.setAttribute("aria-label", title); choice.append(list);
  const draw = () => {
    list.replaceChildren();
    // 菜单按传入顺序平铺；模型保持配置顺序，不增加系列分类。
    items.forEach((item) => {
      const b = el("button", "choice-row" + (item.danger ? " danger" : "")); b.type = "button";
      b.setAttribute("role", item.checked == null ? "menuitem" : item.toggle ? "menuitemcheckbox" : "menuitemradio");
      if (item.checked != null) b.setAttribute("aria-checked", String(item.checked));
      if (item.icon) b.append(outlineIcon(item.icon));
      const copy = el("span", "choice-copy"); copy.append(el("span", "choice-label", item.label));
      if (item.detail) copy.append(el("span", "choice-detail", item.detail));
      b.append(copy);
      const check = outlineIcon("m5 12 4 4L19 6"); check.classList.add("check"); check.style.visibility = item.checked ? "visible" : "hidden"; b.append(check);
      b.onclick = () => { closeChoice(); item.action(); }; list.append(b);
    });
    if (!list.children.length) list.append(el("div", "choice-empty", empty));
    placeChoice();
  };
  draw();
  choice.showPopover(); anchor.setAttribute("aria-expanded", "true"); placeChoice();
  (list.querySelector('[aria-checked="true"]') || list.querySelector("button"))?.focus();
}
choice.addEventListener("keydown", (e) => {
  e.stopPropagation();
  const buttons = [...choice.querySelectorAll(".choice-row")]; if (!buttons.length) return;
  let i = buttons.indexOf(document.activeElement);
  if (e.key === "ArrowDown") i = (i + 1) % buttons.length;
  else if (e.key === "ArrowUp") i = i < 0 ? buttons.length - 1 : (i - 1 + buttons.length) % buttons.length;
  else if (e.key === "Home" && document.activeElement.tagName !== "INPUT") i = 0;
  else if (e.key === "End" && document.activeElement.tagName !== "INPUT") i = buttons.length - 1;
  else return;
  e.preventDefault(); buttons[i].focus(); buttons[i].scrollIntoView({ block: "nearest" });
});
window.addEventListener("resize", placeChoice);
document.addEventListener("scroll", event => {
  if (choice.matches(":popover-open") && event.target.contains(choiceAnchor)) requestFrame(placeChoice);
}, { capture: true, passive: true });

$("close-usage").replaceChildren(outlineIcon("m6 6 12 12M18 6 6 18"));
const permissionIcons = { default: "M12 3 20 6v6c0 5-8 9-8 9s-8-4-8-9V6z", acceptEdits: "m4 16 11-11 4 4L8 20H4zm9-9 4 4", bypassPermissions: "m13 2-9 12h7l-1 8 10-12h-7z", plan: "M5 4h14v16H5zM9 8h6M9 12h6M9 16h3" };
const permissionDetails = { default: "", acceptEdits: "自动接受文件编辑，其他操作按规则确认", bypassPermissions: "跳过常规权限确认，请谨慎使用", plan: "" };
function syncSelectors() {
  for (const id of ["model", "mode"]) {
    const select = $(id), b = $(id + "-trigger");
    const fallback = id === "model" && conversation.snapshot
      ? conversation.snapshot.model || "暂无免费模型" : "等待连接";
    const value = select.selectedOptions[0]?.textContent || fallback;
    b.querySelector(".picker-value").textContent = value; b.title = value;
    b.setAttribute("aria-label", (id === "model" ? "模型：" : "权限：") + value);
  }
}
for (const id of ["model", "mode"]) {
  const select = $(id), b = $(id + "-trigger");
  b.onclick = () => openChoice(b, id === "model" ? "选择模型" : "权限模式", [...select.options].map((o) => ({
    label: o.textContent, checked: o.selected, icon: id === "mode" ? permissionIcons[o.value] : "", detail: id === "mode" ? permissionDetails[o.value] : "", danger: o.value === "bypassPermissions",
    action: () => { if (select.value !== o.value) { select.value = o.value; select.dispatchEvent(new Event("change", { bubbles: true })); } syncSelectors(); }
  })), id === "model" ? "暂无可用模型" : "暂无可用权限模式");
  new MutationObserver(syncSelectors).observe(select, { childList: true, subtree: true, attributes: true });
}
syncSelectors();

// 辅助功能使用主工作区，不设置模态焦点陷阱或页面遮罩。
const usagePopover = $("usage-popover"), contextTrigger = $("context-trigger");
// Tooltip 共用一个浮层；不让提示接管焦点或遮挡菜单。原生 title 保持为回退。
const uiTooltip = $("ui-tooltip"); let tooltipAnchor = null, tooltipTimer = null;
function hideTooltip() {
  clearTimeout(tooltipTimer);
  if (uiTooltip.matches(":popover-open")) uiTooltip.hidePopover();
  if (tooltipAnchor) {
    const ids = (tooltipAnchor.getAttribute("aria-describedby") || "").split(/\s+/).filter((id) => id && id !== "ui-tooltip");
    if (ids.length) tooltipAnchor.setAttribute("aria-describedby", ids.join(" ")); else tooltipAnchor.removeAttribute("aria-describedby");
  }
  tooltipAnchor = null;
}
function showTooltip(anchor) {
  hideTooltip();
  if (anchor.getAttribute("aria-expanded") === "true" || choice.matches(":popover-open") || usagePopover.matches(":popover-open")) return;
  tooltipAnchor = anchor; uiTooltip.textContent = anchor.dataset.tooltip;
  const ids = (anchor.getAttribute("aria-describedby") || "").split(/\s+/).filter(Boolean); ids.push("ui-tooltip"); anchor.setAttribute("aria-describedby", ids.join(" "));
  uiTooltip.showPopover(); const r = anchor.getBoundingClientRect();
  uiTooltip.style.left = Math.max(8, Math.min(r.left, innerWidth - uiTooltip.offsetWidth - 8)) + "px";
  uiTooltip.style.top = Math.max(8, r.top >= uiTooltip.offsetHeight + 12 ? r.top - uiTooltip.offsetHeight - 8 : r.bottom + 8) + "px";
}
document.addEventListener("pointerover", (event) => {
  const anchor = event.target.closest("[data-tooltip]"); if (!anchor || anchor.contains(event.relatedTarget)) return;
  clearTimeout(tooltipTimer); tooltipTimer = setTimeout(() => showTooltip(anchor), 450);
});
document.addEventListener("pointerout", (event) => { if (event.target.closest("[data-tooltip]") && !event.target.closest("[data-tooltip]").contains(event.relatedTarget)) hideTooltip(); });
document.addEventListener("focusin", (event) => { const anchor = event.target.closest("[data-tooltip]"); if (anchor?.matches(":focus-visible")) showTooltip(anchor); });
document.addEventListener("focusout", hideTooltip);
document.addEventListener("pointerdown", hideTooltip, true);
document.addEventListener("keydown", hideTooltip, true);
function closeUsage(restore = true) {
  if (!usagePopover.matches(":popover-open")) return;
  usagePopover.hidePopover(); contextTrigger.setAttribute("aria-expanded", "false");
  if (restore) contextTrigger.focus();
}
function placeUsage() {
  if (!usagePopover.matches(":popover-open")) return;
  const r = contextTrigger.getBoundingClientRect();
  usagePopover.style.left = Math.max(12, Math.min(r.right + 10, innerWidth - usagePopover.offsetWidth - 12)) + "px";
  usagePopover.style.top = Math.max(12, Math.min(r.bottom - usagePopover.offsetHeight, innerHeight - usagePopover.offsetHeight - 12)) + "px";
}
contextTrigger.onclick = () => {
  if (usagePopover.matches(":popover-open")) { closeUsage(); return; }
  closeWorkspaceMenu(false); closeChoice(false); hideMenu(); usagePopover.showPopover(); placeUsage();
  contextTrigger.setAttribute("aria-expanded", "true"); $("close-usage").focus();
};
$("close-usage").onclick = () => closeUsage();
usagePopover.addEventListener("toggle", () => { if (!usagePopover.matches(":popover-open")) contextTrigger.setAttribute("aria-expanded", "false"); });
usagePopover.addEventListener("keydown", (e) => e.stopPropagation());
window.addEventListener("resize", placeUsage);
new MutationObserver(() => { contextTrigger.classList.toggle("disconnected", $("conn").classList.contains("down")); }).observe($("conn"), { attributes: true, childList: true, subtree: true });
document.addEventListener("pointerdown", (e) => {
  if (!$("menu").hidden && !$("menu").contains(e.target) && e.target !== $("input")) hideMenu();
  if ($("workspace-popover").matches(":popover-open") && !$("workspace-popover").contains(e.target) && !$("nav-settings").contains(e.target)) closeWorkspaceMenu(false);
  if (choice.matches(":popover-open") && !choice.contains(e.target) && !choiceAnchor?.contains(e.target)) closeChoice(false);
  if (usagePopover.matches(":popover-open") && !usagePopover.contains(e.target) && !contextTrigger.contains(e.target)) closeUsage(false);
  if (innerWidth <= 720 && $("files-workspace").classList.contains("show-tree") && !e.target.closest(".file-explorer, #file-tree-toggle")) {
    setFileTree(false);
  }
});
// 本地菜单复用设置节点：开关不改变右侧页面，也不触碰会话草稿。
function closeWorkspaceMenu(restore = true) {
  const menu = $("workspace-popover"); if (!menu.matches(":popover-open")) return;
  menu.hidePopover(); $("nav-settings").setAttribute("aria-expanded", "false");
  if (restore) $("nav-settings").focus();
}
function placeWorkspaceMenu() {
  const menu = $("workspace-popover"); if (!menu.matches(":popover-open")) return;
  // 浮窗按当前视口居中，不再锚定左下角入口；小窗口保留最小边距。
  menu.style.left = Math.max(12, (innerWidth - menu.offsetWidth) / 2) + "px";
  menu.style.top = Math.max(12, (innerHeight - menu.offsetHeight) / 2) + "px";
}
function toggleWorkspaceMenu() {
  const menu = $("workspace-popover");
  if (menu.matches(":popover-open")) { closeWorkspaceMenu(); return; }
  closeChoice(false); closeUsage(false); hideMenu(); hideTooltip();
  menu.showPopover(); $("nav-settings").setAttribute("aria-expanded", "true"); placeWorkspaceMenu();
  $("theme-toggle").focus();
}
$("nav-settings").onclick = toggleWorkspaceMenu;
$("close-workspace-menu").onclick = () => closeWorkspaceMenu();
$("workspace-popover").addEventListener("keydown", (e) => e.stopPropagation());
$("workspace-popover").addEventListener("focusout", () => requestFrame(() => {
  if (!$("workspace-popover").contains(document.activeElement) && !$("nav-settings").contains(document.activeElement)) closeWorkspaceMenu(false);
}));
$("session-facts").addEventListener("toggle", placeWorkspaceMenu);
window.addEventListener("resize", placeWorkspaceMenu);

export {
  choice, choiceAnchor, closeChoice, closeUsage, closeWorkspaceMenu, contextTrigger,
  hideTooltip, openChoice, syncSelectors, toggleWorkspaceMenu, usagePopover,
};
