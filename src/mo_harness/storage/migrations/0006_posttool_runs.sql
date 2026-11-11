-- 记录一次 PostToolUse 聚合调用，工具真实结果仍由 tool_results 保存。
CREATE TABLE posttool_runs (
    posttool_id TEXT PRIMARY KEY NOT NULL
        CHECK(length(trim(posttool_id)) > 0),
    invocation_id TEXT NOT NULL UNIQUE
        REFERENCES tool_invocations(invocation_id),
    invocation_version INTEGER NOT NULL CHECK(
        typeof(invocation_version) = 'integer'
        AND invocation_version >= 1
    ),
    input_hash TEXT NOT NULL CHECK(
        length(input_hash) = 64
        AND input_hash NOT GLOB '*[^0-9a-f]*'
    ),
    result_ref TEXT NOT NULL
        REFERENCES tool_results(result_ref),
    permission_mode TEXT NOT NULL CHECK(permission_mode IN (
        'default', 'acceptEdits', 'bypassPermissions', 'plan'
    )),
    created_at TEXT NOT NULL,
    completed_at TEXT,
    outcome_json TEXT CHECK(
        outcome_json IS NULL
        OR (
            json_valid(outcome_json)
            AND json_type(outcome_json) = 'object'
        )
    ),

    -- 未收到返回与已确认返回严格区分，包括已确认的阻断。
    CHECK((completed_at IS NULL) = (outcome_json IS NULL))
);