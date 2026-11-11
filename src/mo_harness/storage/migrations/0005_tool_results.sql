-- 工具实际返回的正文；事件只保存 result_ref，不复制完整输出。
CREATE TABLE tool_results (
    result_ref TEXT PRIMARY KEY NOT NULL
        CHECK(length(trim(result_ref)) > 0),
    invocation_id TEXT NOT NULL UNIQUE
        REFERENCES tool_invocations(invocation_id),

    -- 保存产生结果时的 running 版本，不绑定仍会递增的当前版本。
    running_version INTEGER NOT NULL
        CHECK(typeof(running_version) = 'integer' AND running_version >= 1),
    input_hash TEXT NOT NULL CHECK(
        length(input_hash) = 64
        AND input_hash NOT GLOB '*[^0-9a-f]*'
    ),

    -- 空正文也可能是真实结果，不能用空字符串代表尚未完成。
    content TEXT NOT NULL CHECK(typeof(content) = 'text'),
    is_error INTEGER NOT NULL CHECK(
        typeof(is_error) = 'integer' AND is_error IN (0, 1)
    ),
    completed_at TEXT NOT NULL
);