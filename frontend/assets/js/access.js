// 从 URL 片段优先读取 token，再回退到会话存储；保存后从地址栏移除片段。
// 保留原版异常范围：仅捕获存储写入失败，不扩展到存储读取或地址栏更新。
const entryParams = new URLSearchParams(location.hash.slice(1));
const openBackgroundOnLoad = entryParams.get("workspace") === "background";
const token = entryParams.get("token") || sessionStorage.getItem("agentforge-token") || "";
if (token) { try { sessionStorage.setItem("agentforge-token", token); } catch (e) {} history.replaceState(null, "", location.pathname); }

export {
  openBackgroundOnLoad, token,
};
