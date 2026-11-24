import "./desktop.js";
import "./message-index.js";
import { openBackgroundOnLoad } from "./access.js";
import { syncSubmit } from "./composer.js";
import { connect } from "./connection.js";
import { handleDisconnect, receiveEvent } from "./events.js";
import { showFile } from "./files.js";
import { applyTheme, setWorkspace } from "./navigation.js";
import { drawOutputs } from "./outputs.js";
import { startFrontendReload } from "./reload.js";
import { drawAgents, setMcp, setTodos } from "./session-panels.js";
import { renderSessions } from "./sessions.js";

// 各功能先绑定页面控件，再恢复主题和发送状态，最后连接当前会话。
applyTheme();
syncSubmit();

// 先绘制空状态，再连接服务端；收到 State/Tabs 后进入实际会话显示。
showFile("");
drawOutputs();
setTodos([]);
setMcp([]);
drawAgents();
renderSessions();
connect(receiveEvent, handleDisconnect);
if (openBackgroundOnLoad) setWorkspace("tasks");
startFrontendReload();
