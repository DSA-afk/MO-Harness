-- 只保存模型消息位置与执行调用的关联；正文仍在转录和工具结果表。
CREATE TABLE tool_message_links (
    invocation_id TEXT PRIMARY KEY NOT NULL
        REFERENCES tool_invocations(invocation_id),
    session_id TEXT NOT NULL REFERENCES sessions(session_id),
    assistant_uuid TEXT NOT NULL CHECK(length(trim(assistant_uuid)) > 0),
    tool_use_id TEXT NOT NULL CHECK(length(trim(tool_use_id)) > 0),
    call_index INTEGER NOT NULL CHECK(
        typeof(call_index) = 'integer' AND call_index >= 0
    ),

    -- 同一消息中的一个调用或一个位置，只能对应一条执行意图。
    -- 新尝试也不能靠换 invocation_id 自动重做旧消息中的副作用。
    UNIQUE(session_id, assistant_uuid, tool_use_id),
    UNIQUE(session_id, assistant_uuid, call_index)
);