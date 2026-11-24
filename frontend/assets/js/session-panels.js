import { $, el, fmt, label } from "./dom.js";
import { renderMarkdown } from "./markdown.js";
import { contextTrigger } from "./menus.js";
import { scene } from "./scene.js";
import { agents, approvals, conversation } from "./session-state.js";

/* ---------------- 左栏数据：任务、计划、用量、文件、MCP 和 Agent ---------------- */
// 根据 completed、in_progress 生成任务状态；有 activeForm 时用于进行中的任务显示。
function setTodos(todos) {
  const list = $("tasks"); list.replaceChildren();
  (todos || []).forEach((t) => {
    const li = el("li", t.status === "completed" ? "done" : "");
    li.append(el("i", "box" + (t.status === "completed" ? " done" : t.status === "in_progress" ? " now" : "")),
      el("span", null, t.status === "in_progress" && t.activeForm ? t.activeForm : t.content),
      el("small", null, t.status === "in_progress" ? "进行中" : t.status === "completed" ? "已完成" : "待开始"));
    list.append(li);
  });
  if (!todos || !todos.length) list.append(el("li", "empty", "还没有任务清单。开始对话后，在这里跟进执行进度。"));
  const done = (todos || []).filter((t) => t.status === "completed").length;
  $("tasksum").textContent = todos && todos.length ? `${done}/${todos.length} 已完成` : "";
}
// 显示计划正文及行数；未收到计划时给出进入规划模式的提示。
function setPlan(plan) {
  const node = $("plan"); node.className = plan ? "note prose" : "note is-empty";
  if (plan) renderMarkdown(node, plan); else node.textContent = "暂无计划。在对话中输入 /plan，先梳理方案再执行。";
  $("plansum").textContent = plan ? `${plan.split("\n").length} 行计划` : "";
}
// 用量缺失时返回；更新快照、上下文圆环、累计计数和三维核心说明。
function setUsage(u) {
  if (!u) return;
  if (conversation.snapshot) conversation.snapshot.usage = u;
  const pct = (u.context_fraction || 0) * 100;
  // 圆环使用真实上下文比例；无窗口信息时显示未知，不伪造使用率。
  const known = Number(u.context_window) > 0, ratio = Math.max(0, Math.min(100, pct));
  const windowLabel = u.context_window === 1000000 ? "1M" : fmt(u.context_window);
  const bar = $("ctxbar"); bar.setAttribute("stroke-dasharray", `${ratio} 100`); bar.classList.toggle("over", Number(u.soft_budget) > 0 && u.context_used >= u.soft_budget);
  $("context-percent").textContent = known ? `${pct > 0 && pct < 1 ? "<1" : Math.round(pct)}%` : "—";
  const description = known ? `上下文 ${fmt(u.context_used)} / ${windowLabel} Token（${pct.toFixed(1)}%），压缩阈值 ${fmt(u.soft_budget)}` : "上下文用量暂不可用";
  contextTrigger.removeAttribute("title"); contextTrigger.dataset.tooltip = known ? `上下文 ${pct.toFixed(1)}% · ${fmt(u.context_used)} / ${windowLabel} Token` : description;
  contextTrigger.setAttribute("aria-label", description + "；查看 Token 统计");
  // 直接使用现有协议的累计字段；没有数据时显示未知，不以最近一次值冒充累计。
  const total = (value) => value == null ? "—" : fmt(value);
  $("usage-total-input").textContent = total(u.total_prompt); $("usage-total-output").textContent = total(u.total_completion);
  $("usage-context-percent").textContent = known ? `${pct.toFixed(1)}%` : "—";
  $("usage-context-count").textContent = known ? `${fmt(u.context_used)} / ${windowLabel} Token` : "容量未知";
  $("usage-context-note").textContent = Number(u.soft_budget) > 0 ? `压缩阈值 ${fmt(u.soft_budget)} Token` : "按最近一次输入与输出估算";
  $("usage-context-bar").style.width = ratio + "%";
  $("usage-context-bar").classList.toggle("over", Number(u.soft_budget) > 0 && u.context_used >= u.soft_budget);
  $("tin").textContent = fmt(u.prompt_tokens); $("tout").textContent = fmt(u.completion_tokens);
  $("tcached").textContent = total(u.cached_tokens); $("reqs").textContent = fmt(u.requests);
  if (scene) scene.setCore();
}

function setMcp(rows) {
  const list = $("mcp"); list.replaceChildren();
  (rows || []).forEach((s) => {
    const li = el("li"); li.title = s.error || `${s.name}：${label(s.state)}`;
    li.append(el("i", "dot" + (s.state === "failed" ? " bad" : s.state === "running" ? " run" : "")), el("span", null, s.name),
      el("small", null, `${s.tools} 个工具 · ${s.state === "failed" ? "连接失败" : s.transport}`));
    if (s.state === "failed" && s.error) li.append(el("div", "service-error", s.error));
    list.append(li);
  });
  if (!rows || !rows.length) list.append(el("li", "empty", "当前会话未接入 MCP 服务。"));
  const up = (rows || []).filter((s) => s.state !== "failed").length, tools = (rows || []).reduce((a, s) => a + s.tools, 0), bad = (rows || []).length - up;
  const sum = $("mcpsum"); sum.replaceChildren(`${up} 个可用 · ${tools} 个工具`);
  if (bad) { sum.append(" · "); sum.append(el("span", "w", `${bad} 个失败`)); }
}
// 主会话优先显示待确认状态，再显示执行状态；子 Agent 取自事件维护的 Map。
function drawAgents() {
  const list = $("agents"); list.replaceChildren();
  const waiting = approvals.length > 0;
  const main = el("li"); main.append(el("i", "dot" + (waiting ? " you" : conversation.busy ? " run" : "")), el("span", null, "主会话"), el("small", null, waiting ? "待确认" : conversation.busy ? "执行中" : "空闲"));
  list.append(main);
  let running = conversation.busy ? 1 : 0;
  for (const [name, a] of agents) {
    if (a.state === "working") running++;
    const li = el("li"); li.append(el("i", "dot" + (a.state === "working" ? " run" : " ok")), el("span", null, name), el("small", null, a.note));
    list.append(li);
  }
  const sum = $("agentsum"); sum.replaceChildren();
  if (waiting) { sum.append(el("span", "g", "1 项待确认")); sum.append(" · "); }
  sum.append(`${running} 个执行中`);
  if (scene) scene.setAgents();
}

export {
  drawAgents, setMcp, setPlan, setTodos, setUsage,
};
