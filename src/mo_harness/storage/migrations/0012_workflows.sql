-- 同一运行只绑定一个提交会话。定义正文保留版本历史，恢复必须显式选择运行。
CREATE TABLE workflow_runs (
    run_id TEXT PRIMARY KEY NOT NULL,
    session_id TEXT NOT NULL REFERENCES sessions(session_id),
    current_revision INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL CHECK(status IN ('ready','running','blocked','needs_review','succeeded')),
    created_at TEXT NOT NULL
);
CREATE TABLE workflow_revisions (
    run_id TEXT NOT NULL REFERENCES workflow_runs(run_id),
    revision INTEGER NOT NULL,
    definition_json TEXT NOT NULL CHECK(json_valid(definition_json)),
    PRIMARY KEY(run_id, revision)
);
-- 每次获准重新执行都保存新的任务与操作身份，过去的任务、依赖和验收凭证不覆盖。
CREATE TABLE workflow_stages (
    run_id TEXT NOT NULL,
    stage_id TEXT NOT NULL,
    generation INTEGER NOT NULL,
    revision INTEGER NOT NULL,
    signature TEXT NOT NULL,
    dependencies_json TEXT NOT NULL CHECK(json_valid(dependencies_json)),
    task_id TEXT NOT NULL UNIQUE REFERENCES tasks(task_id),
    output_json TEXT CHECK(output_json IS NULL OR json_valid(output_json)),
    PRIMARY KEY(run_id, stage_id, generation),
    FOREIGN KEY(run_id, revision) REFERENCES workflow_revisions(run_id, revision)
);
