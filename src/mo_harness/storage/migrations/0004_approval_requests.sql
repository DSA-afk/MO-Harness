-- 审批步骤的登记快照；记录回答不代表工具已经获准执行。
CREATE TABLE approval_requests (
    approval_id TEXT PRIMARY KEY NOT NULL
        CHECK(length(trim(approval_id)) > 0),
    invocation_id TEXT NOT NULL
        REFERENCES tool_invocations(invocation_id),

    -- 这是登记时的版本，不外键绑定到仍会变化的当前调用版本。
    invocation_version INTEGER NOT NULL
        CHECK(typeof(invocation_version) = 'integer' AND invocation_version >= 1),
    input_hash TEXT NOT NULL CHECK(
        length(input_hash) = 64
        AND input_hash NOT GLOB '*[^0-9a-f]*'
    ),
    final_input_json TEXT NOT NULL CHECK(
        json_valid(final_input_json)
        AND json_type(final_input_json) = 'object'
    ),
    permission_mode TEXT NOT NULL CHECK(permission_mode IN (
        'default', 'acceptEdits', 'bypassPermissions', 'plan'
    )),
    stage TEXT NOT NULL CHECK(stage IN (
        'permission_request', 'human_approval'
    )),
    created_at TEXT NOT NULL,
    completed_at TEXT,
    result_json TEXT CHECK(
        result_json IS NULL
        OR (json_valid(result_json) AND json_type(result_json) = 'object')
    ),

    -- 新随机 ID 不能绕过同一调用版本、同一步骤的重复登记限制。
    UNIQUE(invocation_id, invocation_version, stage),
    -- 未确认回答与已确认的拒绝分开；JSON 内的 false 仍是一个已知结果。
    CHECK((completed_at IS NULL) = (result_json IS NULL))
);