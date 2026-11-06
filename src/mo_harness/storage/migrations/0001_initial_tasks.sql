CREATE TABLE sessions (
    session_id TEXT PRIMARY KEY NOT NULL,
    requested_cwd TEXT NOT NULL,
    cwd TEXT NOT NULL,
    transcript_path TEXT NOT NULL,
    config_version TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    message_seq INTEGER NOT NULL DEFAULT 0
        CHECK(typeof(message_seq) = 'integer' AND message_seq >= 0),
    parent_session_id TEXT REFERENCES sessions(session_id),
    source_message_seq INTEGER
        CHECK(source_message_seq IS NULL OR
              (typeof(source_message_seq) = 'integer'
               AND source_message_seq >= 0)),
    status TEXT NOT NULL CHECK(status IN ('active', 'closed')),
    schema_version INTEGER NOT NULL CHECK(schema_version = 1),
    CHECK(source_message_seq IS NULL OR parent_session_id IS NOT NULL)
);

CREATE TABLE tasks (
    task_id TEXT PRIMARY KEY NOT NULL,
    session_id TEXT NOT NULL REFERENCES sessions(session_id),
    root_task_id TEXT NOT NULL REFERENCES tasks(task_id),
    parent_task_id TEXT REFERENCES tasks(task_id),
    goal TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN (
        'queued', 'running', 'waiting_approval', 'waiting_children',
        'paused', 'recovering', 'needs_review',
        'succeeded', 'failed', 'cancelled'
    )),
    version INTEGER NOT NULL
        CHECK(typeof(version) = 'integer' AND version >= 1),
    plan TEXT NOT NULL,
    budget_json TEXT NOT NULL
        CHECK(json_valid(budget_json)
              AND json_type(budget_json) = 'object'),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    schema_version INTEGER NOT NULL CHECK(schema_version = 1),
    client_request_key TEXT,
    request_hash TEXT,
    UNIQUE(session_id, client_request_key),
    CHECK(
        (client_request_key IS NULL) = (request_hash IS NULL)
    ),
    CHECK(
        client_request_key IS NULL
        OR length(trim(client_request_key)) > 0
    ),
    CHECK(
        request_hash IS NULL
        OR (
            length(request_hash) = 64
            AND request_hash NOT GLOB '*[^0-9a-f]*'
        )
    ),
    CHECK(
        (parent_task_id IS NULL AND root_task_id = task_id)
        OR (
            parent_task_id IS NOT NULL
            AND parent_task_id <> task_id
        )
    )
);

CREATE INDEX tasks_session_created
ON tasks(session_id, created_at, task_id);

CREATE TABLE task_steps (
    step_id TEXT PRIMARY KEY NOT NULL,
    task_id TEXT NOT NULL REFERENCES tasks(task_id),
    description TEXT NOT NULL,
    depends_on_json TEXT NOT NULL
        CHECK(json_valid(depends_on_json)
              AND json_type(depends_on_json) = 'array'),
    evidence_refs_json TEXT NOT NULL
        CHECK(json_valid(evidence_refs_json)
              AND json_type(evidence_refs_json) = 'array'),
    status TEXT NOT NULL CHECK(status IN (
        'pending', 'running', 'succeeded', 'failed', 'cancelled'
    )),
    version INTEGER NOT NULL
        CHECK(typeof(version) = 'integer' AND version >= 1),
    schema_version INTEGER NOT NULL CHECK(schema_version = 1)
);