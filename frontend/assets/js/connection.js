import { token } from "./access.js";
import { $ } from "./dom.js";
import { DRAFT_SESSION, conversation } from "./session-state.js";

let ws = null, retry = 500, reconnecting = false;

// 模型目录是工作台全局状态，刷新请求与当前会话或草稿无关。
function send(message) {
  if (!ws || ws.readyState !== 1) return false;
  if (message.type === "model_catalog_refresh") { ws.send(JSON.stringify(message)); return true; }
  // 草稿不能作为真实 tab 发送。文件只读请求可复用原工作区。
  let target = message.tab || conversation.id;
  if (target === DRAFT_SESSION) {
    if (["tab_new", "tabs"].includes(message.type)) target = "";
    else if (["tree", "open"].includes(message.type) && conversation.tabs.some(t => t.id === conversation.draft?.baseTab)) target = conversation.draft.baseTab;
    else return false;
  }
  ws.send(JSON.stringify(target ? { ...message, tab: target } : message)); return true;
}

// 缺少 token 时停止连接；连接打开后等待快照选定标签，断线按 500ms 起步退避到 8 秒。
// JSON.parse 保留原版未包裹 try/catch 的边界，不额外修复非法消息处理。
function connect(onEvent, onDisconnect) {
  if (!token) { $("conn").textContent = "缺少访问凭证：请打开 mo-harness --web 输出的完整地址"; $("conn").className = "down"; return; }
  ws = new WebSocket(`ws://${location.host}/ws?token=${encodeURIComponent(token)}`);
  ws.onopen = () => { retry = 500; reconnecting = false; if (conversation.id !== DRAFT_SESSION) conversation.id = ""; $("conn").textContent = "已连接"; $("conn").className = ""; };
  ws.onmessage = (m) => onEvent(JSON.parse(m.data));
  ws.onclose = () => { reconnecting = true; $("conn").textContent = "连接已断开，正在重连"; $("conn").className = "down";
    onDisconnect();
    setTimeout(() => connect(onEvent, onDisconnect), retry);
    retry = Math.min(retry * 2, 8000);
  };
}

export {
  connect, reconnecting, send, ws,
};
