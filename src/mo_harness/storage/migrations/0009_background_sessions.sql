-- 后台会话的配置身份；与 sessions 登记共用同一事务。
CREATE TABLE background_sessions (
    session_id TEXT PRIMARY KEY NOT NULL REFERENCES sessions(session_id),
    runtime_json TEXT NOT NULL
        CHECK(json_valid(runtime_json)
              AND json_type(runtime_json) = 'object')
);