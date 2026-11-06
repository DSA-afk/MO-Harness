-- 本批只登记尝试与任务的归属，不表示领取、授权或开始执行。
CREATE TABLE run_attempts (
    attempt_id TEXT PRIMARY KEY NOT NULL
        CHECK(length(trim(attempt_id)) > 0),
    task_id TEXT NOT NULL REFERENCES tasks(task_id),
    created_at TEXT NOT NULL,

    -- 供调用表使用复合外键，拒绝跨任务绑定尝试。
    UNIQUE(attempt_id, task_id)
);

-- 保存既有 ToolInvocation 契约，并单独保留模型提出的原始参数。
CREATE TABLE tool_invocations (
    invocation_id TEXT PRIMARY KEY NOT NULL
        CHECK(length(trim(invocation_id)) > 0),
    logical_operation_id TEXT NOT NULL
        CHECK(length(trim(logical_operation_id)) > 0),
    task_id TEXT NOT NULL,
    attempt_id TEXT NOT NULL,
    tool_name TEXT NOT NULL
        CHECK(length(trim(tool_name)) > 0),

    proposed_input_json TEXT NOT NULL
        CHECK(json_valid(proposed_input_json)
              AND json_type(proposed_input_json) = 'object'),

    status TEXT NOT NULL CHECK(status IN (
        'proposed', 'authorized', 'running', 'denied',
        'cancelled', 'unknown', 'succeeded', 'failed'
    )),
    final_input_json TEXT
        CHECK(final_input_json IS NULL OR (
            json_valid(final_input_json)
            AND json_type(final_input_json) = 'object'
        )),
    input_hash TEXT
        CHECK(input_hash IS NULL OR (
            length(input_hash) = 64
            AND input_hash NOT GLOB '*[^0-9a-f]*'
        )),
    result_ref TEXT
        CHECK(result_ref IS NULL OR length(trim(result_ref)) > 0),

    version INTEGER NOT NULL
        CHECK(typeof(version) = 'integer' AND version >= 1),
    schema_version INTEGER NOT NULL CHECK(schema_version = 1),
    created_at TEXT NOT NULL,

    FOREIGN KEY(attempt_id, task_id)
        REFERENCES run_attempts(attempt_id, task_id),

    -- 尚未确定最终输入时，两项必须同时缺失。
    CHECK(
        (final_input_json IS NULL) = (input_hash IS NULL)
    ),
    CHECK(
        status NOT IN ('authorized', 'running', 'succeeded')
        OR final_input_json IS NOT NULL
    ),
    CHECK(
        status NOT IN ('succeeded', 'failed')
        OR result_ref IS NOT NULL
    )
);