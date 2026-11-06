-- 保存已提交任务事件；任务内 seq 由持有写事务的存储入口分配。
CREATE TABLE task_events (
    event_id TEXT PRIMARY KEY NOT NULL
        CHECK(length(trim(event_id)) > 0),
    task_id TEXT NOT NULL REFERENCES tasks(task_id),
    parent_task_id TEXT REFERENCES tasks(task_id),
    attempt_id TEXT,
    seq INTEGER NOT NULL
        CHECK(typeof(seq) = 'integer' AND seq >= 1),
    occurred_at TEXT NOT NULL,
    event_type TEXT NOT NULL
        CHECK(length(trim(event_type)) > 0),
    payload_json TEXT NOT NULL
        CHECK(json_valid(payload_json)
              AND json_type(payload_json) = 'object'),
    schema_version INTEGER NOT NULL CHECK(schema_version = 1),
    UNIQUE(task_id, seq)
);

-- 每条事件对应一份投递记录；失败保持待投递，成功后保存确认时间。
-- attempts 统计已登记的投递结果，不代表崩溃窗口内的全部实际尝试。
CREATE TABLE outbox (
    event_id TEXT PRIMARY KEY NOT NULL
        REFERENCES task_events(event_id),
    attempts INTEGER NOT NULL DEFAULT 0
        CHECK(typeof(attempts) = 'integer' AND attempts >= 0),
    delivered_at TEXT,
    last_error_code TEXT
        CHECK(last_error_code IS NULL
              OR length(last_error_code) BETWEEN 1 AND 64),
    CHECK(
        delivered_at IS NULL
        OR (attempts >= 1 AND last_error_code IS NULL)
    )
);

-- 为尚未确认完成的投递记录建立索引。
CREATE INDEX outbox_pending
ON outbox(event_id)
WHERE delivered_at IS NULL;