import { add, atBottom, continueChatTask, mainChat } from "./chat.js";
import { baseName, el, outlineIcon } from "./dom.js";
import { changeRows, openFiles, setLive, showChange } from "./files.js";
import { scene } from "./scene.js";
import { approvals, conversation } from "./session-state.js";

// 生成工具输入摘要；优先显示常用字段或任务统计，保留 160 字符截断。
function brief(input) {
  if (!input) return "";
  if (Array.isArray(input.todos)) { const d = input.todos.filter((t) => t.status === "completed").length; return `${input.todos.length} 项任务，已完成 ${d} 项`; }
  return String(input.command || input.file_path || input.path || input.pattern || input.url || input.query || input.skill
    || input.description || JSON.stringify(input)).replace(/\s+/g, " ").slice(0, 160);
}
// 仅将 MCP 工具名转换为显示名称，不修改实际工具调用标识符。
function displayName(name) { const m = /^mcp__([^_]+(?:[-_][^_]+)*?)__(.+)$/.exec(name); return m ? `${m[2]} · ${m[1]}` : name; }
// 摘要用动作描述执行状态；原工具名与完整参数保留在展开内容中。
// 图标由工具类型确定，执行中／完成／失败都不更换；Shell不根据命令字符串猜测是否编辑文件。
const toolIcons = Object.freeze({
  command: "M6 3h12a3 3 0 0 1 3 3v12a3 3 0 0 1-3 3H6a3 3 0 0 1-3-3V6a3 3 0 0 1 3-3ZM7 8l3 3-3 3m6 1h4",
  edit: "m15 4 5 5M4 16l12-12a2 2 0 0 1 3 3L7 19l-4 1z"
});
function toolPresentation(name) {
  const terminal = toolIcons.command, edit = toolIcons.edit;
  const known = { Bash: [terminal, "正在运行", "已运行", "Shell"], Read: [terminal, "正在读取", "已读取", "Read"], Glob: [terminal, "正在查找", "已查找", "Glob"], Grep: [terminal, "正在搜索", "已搜索", "Grep"], Write: [edit, "正在写入", "已写入", "Write"], Edit: [edit, "正在编辑", "已编辑", "Edit"], MultiEdit: [edit, "正在编辑", "已编辑", "MultiEdit"], Task: ["M8 3h8v5H8zM3 16h6v5H3zm12 0h6v5h-6zM12 8v4M6 16v-4h12v4", "正在执行子任务", "已完成子任务", "Task"] };
  const [icon, running, done, title] = known[name] || [terminal, `正在调用 ${displayName(name)}`, `已调用 ${displayName(name)}`, displayName(name)];
  return { icon, running, done, title };
}
// 按 tool_use_id 建立工具卡片；历史回放 live=false 时不增加本轮统计，也不触发实时预览。
function toolStarted(id, name, input, live, view = mainChat) {
  continueChatTask(view);
  view.current = null; view.reasoning = null;
  const card = el("details", "t run"), sum = el("summary"), presentation = toolPresentation(name);
  card.setAttribute("aria-busy", "true");
  const chevron = outlineIcon("m9 6 6 6-6 6"); chevron.classList.add("tool-chevron");
  sum.append(outlineIcon(presentation.icon), el("span", "tool-status", presentation.running), el("span", "arg", brief(input)), chevron);
  sum.title = displayName(name); sum.setAttribute("aria-label", `${displayName(name)}：${presentation.running} ${brief(input)}`);
  // 收起时仅一行；Shell直接显示完整命令，其他参数仍可展开，结果不截断。
  const detail = el("div", "tool-detail"); detail.append(el("div", "tool-detail-title", presentation.title), el("h4", null, "输入"));
  detail.append(el("pre", "tool-input", name === "Bash" && typeof input?.command === "string" ? input.command : JSON.stringify(input, null, 2)));
  if (name === "Bash") { const params = el("details", "tool-params"); params.append(el("summary", null, "完整参数"), el("pre", null, JSON.stringify(input, null, 2))); detail.append(params); }
  detail.append(el("h4", "tool-output-label", "输出"), el("pre", "r", "等待工具返回结果"));
  card.append(sum, detail);
  const record = { card, name, input, running:true, isError:false, task:view.task };
  view.tools.set(id, record); appendTaskTool(record, view);
  if (live) {
    if (conversation.turn && conversation.turn.tools !== null) conversation.turn.tools++;
    if (/^(Write|Edit|MultiEdit)$/.test(name) && input && !approvals.length) showChange("live:" + id, input.file_path || input.path || name, changeRows(name, input), true);
    if (scene) scene.toolStarted(id, name, input);
  }
}
// 只合并连续的普通工具；正文、诊断与子任务入口形成边界。审批在独立输入区，不切断日志中的工具组。
function appendTaskTool(record, view) {
  if (record.name === "Task") { view.toolBatch = null; add(record.card, view); return; }
  let batch = view.toolBatch;
  if (!batch || batch.node !== view.log.lastElementChild) batch = view.toolBatch = { items:[], node:null, group:null };
  batch.items.push(record); record.batch = batch;
  if (batch.items.length === 1) { batch.node = add(record.card, view); return; }
  const stick = atBottom(view);
  if (!batch.group) {
    const first = batch.items[0].card, focus = document.activeElement;
    batch.group = el("details", "tool-group"); batch.group.open = first.open || first.contains(focus);
    const summary = el("summary"), chevron = outlineIcon("m9 6 6 6-6 6"); chevron.classList.add("tool-chevron");
    summary.append(outlineIcon(toolPresentation(record.name).icon), el("span", "tool-group-label"), chevron);
    batch.list = el("div", "tool-group-list"); batch.group.append(summary, batch.list);
    first.before(batch.group); batch.list.append(first); batch.node = batch.group;
    if (first.contains(focus)) focus.focus({preventScroll:true});
  }
  batch.list.append(record.card); renderToolBatch(batch);
  if (stick) view.log.scrollTop = view.log.scrollHeight;
}
function renderToolBatch(batch) {
  if (!batch?.group) return;
  const running = batch.items.some(t => t.running);
  const edited = batch.items.some(t => /^(Edit|MultiEdit|Write)$/.test(t.name));
  const commanded = batch.items.some(t => !/^(Edit|MultiEdit|Write)$/.test(t.name));
  // 外层只概括动作，执行感由扫光表达；失败／停止／断线文字保留在各条工具记录内。
  const text = (edited ? "编辑了文件" : "") + (commanded ? "运行了命令" : "");
  const summary = batch.group.querySelector("summary"); summary.querySelector(".tool-group-label").textContent = text;
  batch.group.classList.toggle("run", running); batch.group.setAttribute("aria-busy", String(running));
  // 整组包含编辑时用铅笔，其余统一终端；失败或结束状态不会换成另一类图标。
  summary.firstElementChild.querySelector("path").setAttribute("d", edited ? toolIcons.edit : toolIcons.command);
}
// 服务结束／连接中断后停止展示“执行中”；未知结果只标明结束原因，不伪造成功或工具输出。
function settleToolActivity(view, status, task = null) {
  const batches = new Set();
  view.tools.forEach(t => {
    if (!t.running || (task && t.task !== task)) return;
    t.running = false; t.interrupted = status;
    t.card.classList.remove("run"); t.card.setAttribute("aria-busy", "false");
    t.card.querySelector(".tool-status").textContent = status;
    t.card.querySelector("summary").setAttribute("aria-label", `${displayName(t.name)}：${status} ${brief(t.input)}`);
    t.card.querySelector(".r").textContent = "未收到工具结果";
    batches.add(t.batch);
  });
  batches.forEach(renderToolBatch);
}
// 缺少对应工具卡片时直接返回；显示原始结果和错误状态，实时成功写入才计入文件集合。
function toolFinished(id, content, isError, live, view = mainChat) {
  const t = view.tools.get(id); if (!t) return;
  t.running = false; t.isError = !!isError; t.interrupted = "";
  const text = typeof content === "string" ? content : JSON.stringify(content, null, 2);
  t.card.className = "t" + (isError ? " err" : "");
  t.card.setAttribute("aria-busy", "false");
  const status = isError ? "执行失败" : toolPresentation(t.name).done;
  t.card.querySelector(".tool-status").textContent = status;
  t.card.querySelector("summary").setAttribute("aria-label", `${displayName(t.name)}：${status} ${brief(t.input)}`);
  // 原始结果只写入文本节点；输入、输出各自滚动，失败使用文字而非彩色徽标。
  t.card.querySelector(".tool-output-label").textContent = isError ? "错误详情" : "输出";
  t.card.querySelector(".r").textContent = text;
  renderToolBatch(t.batch);
  if (live) {
    if (conversation.turn && isError) conversation.turn.errors++;
    if (conversation.turn && !isError && /^(Write|Edit|MultiEdit)$/.test(t.name) && t.input) conversation.turn.files.add(t.input.file_path || t.input.path);
    if (openFiles.has("live:" + id)) setLive(false, isError ? `失败 · ${baseName(openFiles.get("live:" + id).path)}` : `已写入 · ${baseName(openFiles.get("live:" + id).path)}`);
    if (scene) scene.toolFinished(id);
  }
}

export {
  settleToolActivity, toolFinished, toolStarted,
};
