-- 小文件原始字节直接保存在受控任务库；事件只携带调用引用。
CREATE TABLE file_checkpoints (
    seq INTEGER PRIMARY KEY,
    invocation_id TEXT NOT NULL UNIQUE REFERENCES tool_invocations(invocation_id),
    running_version INTEGER NOT NULL CHECK(running_version >= 1),
    input_hash TEXT NOT NULL CHECK(length(input_hash) = 64),
    path TEXT NOT NULL,
    -- NULL 表示原先不存在；空 BLOB 表示原先是空文件。
    before_bytes BLOB CHECK(before_bytes IS NULL OR typeof(before_bytes) = 'blob'),
    before_hash TEXT,
    expected_hash TEXT NOT NULL CHECK(length(expected_hash) = 64),
    size_bytes INTEGER NOT NULL CHECK(size_bytes BETWEEN 0 AND 8388608),
    written_hash TEXT,
    written_at TEXT,
    state TEXT NOT NULL CHECK(state IN ('prepared', 'written', 'restoring', 'restored')),
    CHECK(
        (before_bytes IS NULL AND before_hash IS NULL)
        OR (before_bytes IS NOT NULL AND length(before_bytes) <= 8388608
            AND before_hash IS NOT NULL AND length(before_hash) = 64)
    ),
    CHECK(
        (state = 'prepared' AND written_hash IS NULL AND written_at IS NULL)
        OR (state != 'prepared' AND written_hash IS NOT NULL
            AND written_hash = expected_hash AND written_at IS NOT NULL)
    )
);
CREATE INDEX file_checkpoints_path_seq ON file_checkpoints(path, seq);