import { send } from "./connection.js";
import { $, el } from "./dom.js";
import { closeWorkspaceMenu, hideTooltip, syncSelectors } from "./menus.js";
import { DRAFT_SESSION, conversation, sessionStates } from "./session-state.js";

let modelSettingsContext = null, modelSettingsTimer = null;

// 原菜单只增加模型入口；使用原生 dialog 管理遮罩、焦点约束与 Esc。
const modelSettingsDialog = $("model-settings-dialog");
function syncModelSettings() {
  const context = modelSettingsContext;
  const pending = context?.pending;
  const adding = context?.source === null;
  const writing = !!pending && pending.action !== "get";
  const disabled = !context?.loaded || !!pending;
  $("add-model-settings").disabled = !context?.initial || !!pending || adding;
  const remove = $("delete-model-settings");
  remove.hidden = adding;
  remove.disabled = disabled || context.source === context.active;
  remove.title = context?.source === context?.active ? "请先切换当前模型" : "";
  remove.textContent = pending?.action === "delete" ? "正在删除…" : "删除模型";
  $("model-settings-fields").disabled = disabled;
  $("save-model-settings-only").disabled = disabled;
  $("save-model-settings").disabled = disabled || conversation.busy;
  const saving = writing && pending.action !== "delete";
  $("save-model-settings-only").textContent = saving && !pending.use ? "正在保存…" : "保存配置";
  $("save-model-settings").textContent = saving && pending.use ? "正在保存…" : "保存并使用";
  $("model-settings-list").querySelectorAll("button").forEach(button => { button.disabled = !!pending; });
  $("close-model-settings").disabled = $("cancel-model-settings").disabled = writing;
}
function renderModelSettingsList(names) {
  const context = modelSettingsContext;
  if (!context) return;
  context.models = names;
  $("model-settings-count").textContent = String(names.length);
  $("model-settings-list").replaceChildren(...names.map(name => {
    const row = el("li"), button = el("button");
    button.type = "button"; button.title = name;
    if (name === context.source) button.setAttribute("aria-current", "true");
    button.append(el("span", "model-settings-item-name", name));
    if (name === context.active) button.append(el("span", "model-settings-current", "使用中"));
    button.onclick = () => selectModelSettings(name);
    row.append(button); return row;
  }));
  syncModelSettings();
}
function confirmModelSettingsSwitch(context) {
  // 列表导航不能静默丢弃尚未保存的连接或新密钥。
  const dirty = context.loaded && ($("model-settings-name").value !== context.initial.name
    || $("model-settings-url").value !== context.initial.url || $("model-settings-key").value !== "");
  return !dirty || window.confirm("当前模型有未保存的修改，是否放弃并切换？");
}
function selectModelSettings(name) {
  const context = modelSettingsContext;
  if (!context || context.pending || (context.source === name && context.loaded) || !confirmModelSettingsSwitch(context)) return;
  context.source = name; context.loaded = false; context.version = null;
  $("model-settings-name").value = name; $("model-settings-url").value = ""; $("model-settings-key").value = "";
  renderModelSettingsList(context.models); requestModelSettings("get");
}
function fillModelSettings(modelId, url, hasKey) {
  $("model-settings-name").value = modelId;
  $("model-settings-url").value = url;
  const key = $("model-settings-key");
  key.value = "";
  key.type = "password";
  key.required = !hasKey;
  key.placeholder = hasKey ? "已配置，留空保持不变" : "输入 API Key";
  $("model-settings-reveal").setAttribute("aria-pressed", "false");
  $("model-settings-reveal").setAttribute("aria-label", "显示输入的 API Key");
  $("model-settings-key-note").textContent = hasKey
    ? "留空保留现有密钥；新密钥将加密保存在本机。" : "API Key 将加密保存在本机，不回传已保存的明文。";
}
function startAddingModel() {
  const context = modelSettingsContext;
  if (!context?.initial || context.pending || !confirmModelSettingsSwitch(context)) return;
  // 清空表单且不绑定任何旧条目，服务端收到 add 后独立创建连接。
  context.source = null;
  context.version = null;
  context.initial = {name:"", url:""};
  context.loaded = true;
  fillModelSettings("", "", false);
  $("model-settings-feedback").textContent = "";
  renderModelSettingsList(context.models);
  $("model-settings-name").focus();
}
function requestModelSettings(action, use = false) {
  const context = modelSettingsContext;
  if (!context || context.pending) return;
  const saving = action === "save" || action === "add";
  const request_id = crypto.randomUUID();
  context.pending = {request_id, action, use};
  $("model-settings-feedback").textContent = action === "get" ? "正在读取模型配置…" : "";
  $("model-settings-feedback").classList.remove("problem");
  syncModelSettings();
  const message = {type:"model_settings", request_id, action, tab:context.tab,
    source_model:context.source, apply_to_tab:saving && use && !context.draft,
    make_default:use, version:context.version};
  if (saving) Object.assign(message, {model_id:$("model-settings-name").value,
    base_url:$("model-settings-url").value, api_key:$("model-settings-key").value});
  const failed = text => {
    if (modelSettingsContext !== context || context.pending?.request_id !== request_id) return;
    context.pending = null; syncModelSettings();
    $("model-settings-feedback").textContent = text; $("model-settings-feedback").classList.add("problem");
  };
  if (!send(message)) { failed("连接已断开，请稍后重新打开模型设置。"); return; }
  clearTimeout(modelSettingsTimer);
  modelSettingsTimer = setTimeout(() => failed("未收到回执，请重新打开模型设置核对操作结果。"), 12000);
}
function syncModelCatalog(models) {
  // 仅更新模型选项。多个窗口或会话共用列表，无需重绘正在流式输出的对话。
  for (const state of sessionStates.values()) state.models = models;
  const draft = conversation.draft;
  if (draft) {
    draft.models = models;
    if (!models.includes(draft.model)) draft.model = sessionStates.get(draft.baseTab)?.model || models[0];
  }
  const snapshot = conversation.snapshot;
  if (snapshot) {
    snapshot.models = models;
    if (conversation.id === DRAFT_SESSION && draft) snapshot.model = draft.model;
    $("model").replaceChildren(...models.map(name => new Option(name, name, false, name === snapshot.model)));
    syncSelectors();
  }
  const context = modelSettingsContext;
  if (context && !context.pending) {
    if (context.source && !models.includes(context.source)) {
      context.loaded = false;
      fillModelSettings("", "", false);
      $("model-settings-feedback").textContent = "此模型已删除，请选择其他模型。";
    }
    renderModelSettingsList(models);
  }
}
function modelSettingsReply(data) {
  const context = modelSettingsContext;
  if (!context || context.pending?.request_id !== data.request_id) return;
  const {action, use} = context.pending;
  clearTimeout(modelSettingsTimer); context.pending = null;
  if (!data.ok) {
    $("model-settings-feedback").textContent = data.error || "模型设置操作失败";
    $("model-settings-feedback").classList.add("problem"); syncModelSettings(); return;
  }
  if (typeof data.active_model !== "string") {
    $("model-settings-feedback").textContent = "后台服务需要更新，请重启工作台后再编辑全部模型。";
    $("model-settings-feedback").classList.add("problem"); syncModelSettings(); return;
  }
  context.loaded = true; context.source = data.model_id; context.version = data.version;
  context.initial = {name:data.model_id, url:data.base_url};
  fillModelSettings(data.model_id, data.base_url, data.has_api_key);
  let feedback = "";
  if (action === "delete") feedback = "模型已删除。";
  else if (use) feedback = "已保存，并用于当前会话的下一次请求。";
  else if (action === "add") feedback = "模型已新增。";
  else if (data.saved) feedback = "配置已保存，当前会话保持原模型。";
  $("model-settings-feedback").textContent = feedback;
  $("model-settings-feedback").classList.remove("problem");
  // 普通保存和删除都只更新模型选项，保存并使用才切换已选模型。
  if (use && context.draft && conversation.draft) conversation.draft.model = data.model_id;
  if (data.applied && conversation.snapshot?.tab === context.tab) conversation.snapshot.model = data.active_model;
  context.active = context.draft ? conversation.draft?.model : data.active_model;
  syncModelCatalog(data.models);
  if (action === "get" || action === "delete") $("model-settings-name").focus();
}
$("model-settings-trigger").onclick = () => {
  const draft = conversation.id === DRAFT_SESSION;
  if (!conversation.snapshot || (draft && !conversation.draft)) return;
  closeWorkspaceMenu(false); hideTooltip();
  const active = $("model").value;
  modelSettingsContext = {tab:draft ? conversation.draft.baseTab : conversation.id, source:active,
    active, draft, loaded:false, pending:null, models:Array.from($("model").options, option => option.value)};
  $("model-settings-form").reset(); $("model-settings-key").type = "password";
  renderModelSettingsList(modelSettingsContext.models);
  modelSettingsDialog.showModal(); requestModelSettings("get");
};
$("add-model-settings").onclick = startAddingModel;
$("delete-model-settings").onclick = () => {
  const context = modelSettingsContext;
  if ($("delete-model-settings").disabled || !context?.source) return;
  if (window.confirm(`确定删除模型“${context.source}”？`)) requestModelSettings("delete");
};
$("model-settings-form").onsubmit = event => {
  event.preventDefault();
  if (!$("save-model-settings").disabled) requestModelSettings(modelSettingsContext.source === null ? "add" : "save", true);
};
$("save-model-settings-only").onclick = () => {
  if ($("model-settings-form").reportValidity()) requestModelSettings(modelSettingsContext.source === null ? "add" : "save");
};
$("model-settings-reveal").onclick = () => {
  const input = $("model-settings-key"), reveal = input.type === "password";
  input.type = reveal ? "text" : "password";
  $("model-settings-reveal").setAttribute("aria-pressed", String(reveal));
  $("model-settings-reveal").setAttribute("aria-label", reveal ? "隐藏输入的 API Key" : "显示输入的 API Key");
};
$("close-model-settings").onclick = $("cancel-model-settings").onclick = () => modelSettingsDialog.close();
modelSettingsDialog.addEventListener("keydown", event => {
  event.stopPropagation();
  // 在首尾控件之间循环，避免 Tab 从密钥弹窗跳到浏览器工具栏或底层工作区。
  if (event.key === "Tab") {
    const controls = [...modelSettingsDialog.querySelectorAll("button:enabled,input:enabled")].filter(node => node.getClientRects().length);
    const target = event.shiftKey && document.activeElement === controls[0] ? controls.at(-1)
      : !event.shiftKey && document.activeElement === controls.at(-1) ? controls[0] : null;
    if (target) { event.preventDefault(); target.focus(); }
  }
});
modelSettingsDialog.addEventListener("cancel", event => {
  const pending = modelSettingsContext?.pending;
  if (pending && pending.action !== "get") event.preventDefault();
});
modelSettingsDialog.addEventListener("close", () => {
  clearTimeout(modelSettingsTimer); modelSettingsContext = null;
  $("model-settings-key").value = ""; $("model-settings-key").type = "password";
  $("nav-settings").focus({preventScroll:true});
});

export {
  modelSettingsDialog, modelSettingsReply, syncModelCatalog, syncModelSettings,
};
