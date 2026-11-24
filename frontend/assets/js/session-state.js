// 以下状态只属于当前浏览器页面；服务端 Session 和审批 Future 仍由 server.py 管理。

const conversation = {
  id: "", tabs: [], snapshot: null, busy: false,
  draft: null, pendingCreation: null, turn: null,
};

// 新建页只保存本地草稿；真实 tab ID 必须由服务端确认后才能用于发送。
const DRAFT_SESSION = "__new_session__";

const composerDrafts = new Map(), sessionStates = new Map(), autoNamedSessions = new Set();

const responseStates = new Map(); // 仅保存页面等待阶段，不写入会话历史或伪造模型内容。

const approvals = [];          // 尚未回答的审批请求队列
const agents = new Map();      // 按 Agent 名称保存 {state, note}

export {
  DRAFT_SESSION, agents, approvals, autoNamedSessions, composerDrafts, conversation,
  responseStates, sessionStates,
};
