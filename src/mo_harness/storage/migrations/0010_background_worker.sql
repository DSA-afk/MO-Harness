-- 首条独立 Worker 的执行权及消耗事实；不按租约过期自动重新领取。
CREATE TABLE background_runs (
    token INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    attempt_id TEXT NOT NULL UNIQUE,
    worker_id TEXT NOT NULL UNIQUE,
    pid INTEGER NOT NULL CHECK(pid > 0),
    task_version INTEGER NOT NULL CHECK(task_version >= 1),
    lease_until REAL NOT NULL,
    deadline REAL NOT NULL,
    max_requests INTEGER NOT NULL CHECK(max_requests > 0),
    token_limit INTEGER NOT NULL CHECK(token_limit > 0),
    requests_used INTEGER NOT NULL DEFAULT 0 CHECK(requests_used >= 0),
    tokens_charged INTEGER NOT NULL DEFAULT 0 CHECK(tokens_charged >= 0),
    pending_hooks INTEGER NOT NULL DEFAULT 0 CHECK(pending_hooks >= 0),
    uncertain INTEGER NOT NULL DEFAULT 0 CHECK(uncertain IN (0, 1)),
    cancel_observed_at TEXT,
    finished_at TEXT,
    result_json TEXT CHECK(result_json IS NULL OR json_valid(result_json)),
    FOREIGN KEY(attempt_id, task_id) REFERENCES run_attempts(attempt_id, task_id)
);

-- 首版全局一个有效执行槽；未知退出保留该槽，阻止另一份副作用执行。
CREATE UNIQUE INDEX background_one_active ON background_runs((1))
WHERE finished_at IS NULL;

CREATE TABLE background_cancellations (
    task_id TEXT PRIMARY KEY NOT NULL REFERENCES tasks(task_id),
    request_key TEXT NOT NULL CHECK(length(trim(request_key)) > 0),
    requested_by TEXT NOT NULL,
    requested_at TEXT NOT NULL
);