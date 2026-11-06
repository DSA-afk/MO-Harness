"""V2-03 审批存储：快照、重复请求、回答补存及短事务故障。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime
import sqlite3
from threading import Barrier

import pytest

from mo_harness.storage import database as database_module
from mo_harness.storage.database import Database, DatabaseError
from mo_harness.storage.event_store import EventStore
from mo_harness.storage.execution_store import ExecutionConflict, ExecutionStore, ExecutionStoreError
from mo_harness.storage.task_store import TaskStore, VersionConflict
from mo_harness.tasks.models import InvocationStatus, JsonObject, SessionRecord, ToolInvocation


def prepare(database, directory):
    # 通过实际存储入口创建调用，不用 SQL 伪造正常审批路径。
    tasks = TaskStore(database)
    now = datetime(2026, 11, 6, tzinfo=UTC)
    tasks.create_session(SessionRecord(
        session_id="session", requested_cwd=str(directory), cwd=str(directory),
        transcript_path=str(directory / "session.jsonl"), config_version="fixture",
        created_at=now, updated_at=now,
    ))
    task = tasks.submit_task("session", "核对审批等待事实").task
    execution = ExecutionStore(database)
    execution.register_attempt(task.task_id, attempt_id="attempt")
    invocation = ToolInvocation(
        invocation_id="invocation", logical_operation_id="operation",
        task_id=task.task_id, attempt_id="attempt", tool_name="Read",
    )
    execution.record_intent(invocation, proposed_input=JsonObject())
    saved = execution.save_final_input(
        "invocation", expected_version=1,
        final_input=JsonObject('{"file_path":"snapshot.txt"}'),
    )
    return execution, saved


@pytest.fixture
def prepared(tmp_path):
    database = Database(tmp_path / "approval.sqlite3")
    database.initialize()
    execution, saved = prepare(database, tmp_path)
    return database, execution, saved


def begin(execution, saved, stage="permission_request"):
    return execution.begin_approval_request(
        saved.invocation_id, expected_version=saved.version,
        expected_input_hash=saved.input_hash, permission_mode="default", stage=stage,
    )


def counts(database):
    # 固定测试表名；请求和事件／outbox 必须一起出现或一起回滚。
    with database.read() as connection:
        return tuple(connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                     for table in ("approval_requests", "task_events", "outbox"))


def test_v3_upgrade_preserves_invocation_events_and_readable_backup(tmp_path, monkeypatch):
    current = database_module._MIGRATIONS
    assert [(item.version, item.name) for item in current] == [
        (1, "initial_tasks"), (2, "task_events_and_outbox"),
        (3, "tool_invocations"), (4, "approval_requests"),
    ]
    database = Database(tmp_path / "upgrade.sqlite3")
    with monkeypatch.context() as old:
        old.setattr(database_module, "_MIGRATIONS", current[:3])
        database.initialize()
        _, saved = prepare(database, tmp_path)
        tables = ("schema_migrations", "tasks", "run_attempts", "tool_invocations", "task_events", "outbox")
        with database.read() as connection:
            before = {table: [tuple(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY rowid")]
                      for table in tables}

    with pytest.raises(DatabaseError, match="backup_dir"):
        database.initialize()
    backup = database.initialize(backup_dir=tmp_path / "backups")
    assert backup is not None
    with closing(sqlite3.connect(backup.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        for table in tables:
            assert list(connection.execute(f"SELECT * FROM {table} ORDER BY rowid")) == before[table]
        assert connection.execute("SELECT 1 FROM sqlite_schema WHERE name = 'approval_requests'").fetchone() is None
    with database.read() as connection:
        for table in tables:
            rows = [tuple(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY rowid")]
            if table == "schema_migrations":
                assert rows[:3] == before[table] and len(rows) == 4
            else:
                assert rows == before[table]
    execution = ExecutionStore(Database(database.path))
    assert execution.get_invocation(saved.invocation_id) == saved
    assert begin(execution, saved)


def test_snapshot_reopen_duplicate_steps_and_old_answer_preserve_facts(prepared):
    database, execution, saved = prepared
    assert execution.get_approval_request("missing") is None
    approval_id = begin(execution, saved)
    reopened = ExecutionStore(Database(database.path))
    pending = reopened.get_approval_request(approval_id).as_dict()
    assert pending["result"] is None and pending["completed_at"] is None
    assert pending["final_input"] == saved.final_input.as_dict()
    assert pending["input_hash"] == saved.input_hash
    assert pending["invocation_version"] == saved.version
    assert pending["permission_mode"] == "default"
    before = counts(database)
    with pytest.raises(ExecutionConflict):
        begin(reopened, saved)
    assert counts(database) == before
    # 人工步骤是不同的等待事实，不能和 PermissionRequest 共用一个回答。
    human_id = begin(reopened, saved, "human_approval")
    assert human_id != approval_id
    changed = reopened.save_final_input(
        saved.invocation_id, expected_version=saved.version,
        final_input=JsonObject('{"file_path":"changed.txt"}'),
    )
    assert reopened.get_approval_request(approval_id).as_dict() == pending

    # 旧输入已失效且任务已停止，仍须保留旧请求实际收到的拒绝回答。
    with database.transaction() as connection:
        connection.execute("UPDATE tasks SET status = 'cancelled' WHERE task_id = ?", (saved.task_id,))
    answer = JsonObject('{"allowed":false}')
    reopened.complete_approval_request(approval_id, result=answer)
    completed = reopened.get_approval_request(approval_id).as_dict()
    assert completed["result"] == {"allowed": False}
    assert completed["completed_at"] is not None
    assert completed["final_input"] == pending["final_input"]
    assert reopened.get_invocation(saved.invocation_id) == changed
    assert changed.status == InvocationStatus.PROPOSED
    assert reopened.get_approval_request(human_id).as_dict()["result"] is None
    before = counts(database)
    reopened.complete_approval_request(approval_id, result=answer)
    with pytest.raises(ExecutionConflict):
        reopened.complete_approval_request(approval_id, result=JsonObject('{"allowed":true}'))
    assert counts(database) == before
    assert reopened.get_approval_request(approval_id).as_dict() == completed

    events = EventStore(database).read_events(saved.task_id)
    approvals = [event for event in events if event.event_type.startswith("tool_approval_")]
    assert [event.event_type for event in approvals] == [
        "tool_approval_requested", "tool_approval_requested", "tool_approval_completed",
    ]
    assert all(event.attempt_id == saved.attempt_id for event in approvals)
    assert approvals[-1].payload.as_dict() == {
        "approval_id": approval_id, "invocation_id": saved.invocation_id,
        "invocation_version": saved.version, "input_hash": saved.input_hash,
        "stage": "permission_request",
    }
    assert all(set(event.payload.as_dict()) == set(approvals[-1].payload.as_dict()) for event in approvals)


@pytest.mark.parametrize("case", ["version", "hash", "status", "task"])
def test_request_rejects_stale_binding_or_ineligible_state(prepared, case):
    database, execution, saved = prepared
    version, digest = saved.version, saved.input_hash
    expected = ExecutionStoreError
    if case == "version":
        version -= 1
        expected = VersionConflict
    elif case == "hash":
        digest = "0" * 64
        expected = VersionConflict
    else:
        # 仅准备保护状态的夹具，不把它描述为真实授权或实际取消。
        with database.transaction() as connection:
            statement = ("UPDATE tool_invocations SET status = 'authorized'" if case == "status"
                         else "UPDATE tasks SET status = 'cancelled'")
            connection.execute(statement)
    before = counts(database)
    with pytest.raises(expected):
        execution.begin_approval_request(
            saved.invocation_id, expected_version=version, expected_input_hash=digest,
            permission_mode="default", stage="permission_request",
        )
    assert counts(database) == before


@pytest.mark.parametrize("operation", ["begin", "complete"])
@pytest.mark.parametrize("failed_table", ["task_events", "outbox"])
def test_event_failure_rolls_back_request_or_answer(prepared, operation, failed_table):
    database, execution, saved = prepared
    approval_id = begin(execution, saved) if operation == "complete" else None
    before = counts(database)
    with database.transaction() as connection:
        connection.execute(
            f"CREATE TRIGGER approval_fixture_failure BEFORE INSERT ON {failed_table} "
            "BEGIN SELECT RAISE(ABORT, 'approval_fixture_failure'); END"
        )

    def write():
        if operation == "begin":
            return begin(execution, saved)
        execution.complete_approval_request(approval_id, result=JsonObject('{"allowed":true}'))
        return approval_id

    # 注入故障发生在请求 INSERT／回答 UPDATE 之后，实际验证事务原子性。
    with pytest.raises(sqlite3.IntegrityError, match="approval_fixture_failure"):
        write()
    assert counts(database) == before
    if approval_id is not None:
        pending = execution.get_approval_request(approval_id).as_dict()
        assert pending["result"] is None and pending["completed_at"] is None
    with database.transaction() as connection:
        connection.execute("DROP TRIGGER approval_fixture_failure")
    completed_id = write()
    assert counts(database) == tuple(value + increment for value, increment in
                                    zip(before, (1, 1, 1) if operation == "begin" else (0, 1, 1)))
    if operation == "complete":
        assert execution.get_approval_request(completed_id).as_dict()["result"] == {"allowed": True}
    assert execution.get_invocation(saved.invocation_id) == saved


def test_independent_connections_register_step_only_once(prepared):
    database, _, saved = prepared
    ready = Barrier(2)
    before = counts(database)

    def submit():
        execution = ExecutionStore(Database(database.path))
        ready.wait(timeout=5)
        try:
            return begin(execution, saved)
        except ExecutionConflict:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(submit) for _ in range(2)]
        answers = [job.result(timeout=10) for job in jobs]
    assert answers.count(None) == 1
    assert counts(database) == tuple(value + 1 for value in before)
