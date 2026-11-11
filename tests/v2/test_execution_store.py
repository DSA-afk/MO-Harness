"""V2-03 首次调用意图：真实短事务、重开与稳定身份。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
import sqlite3
from threading import Barrier

import pytest

from mo_harness.storage import database as database_module
from mo_harness.storage.database import Database, DatabaseError
from mo_harness.storage.event_store import EventStore, EventStoreError, append_event
from mo_harness.storage.execution_store import ExecutionConflict, ExecutionStore, ExecutionStoreError
from mo_harness.storage.task_store import TaskStore, VersionConflict
from mo_harness.tasks.models import InvocationStatus, JsonObject, SessionRecord, ToolInvocation


@pytest.fixture
def records(tmp_path):
    # 只使用本次临时数据库；真实写入口必须在它持有的连接关闭前完成提交。
    database = Database(tmp_path / "execution.sqlite3")
    database.initialize()
    tasks = TaskStore(database)
    now = datetime(2026, 11, 5, tzinfo=UTC)
    tasks.create_session(SessionRecord(
        session_id="session", requested_cwd=str(tmp_path), cwd=str(tmp_path),
        transcript_path=str(tmp_path / "session.jsonl"), config_version="fixture",
        created_at=now, updated_at=now,
    ))
    task = tasks.submit_task("session", "保存调用意图").task
    return database, tasks, task


def test_intent_commit_reopen_and_replay_preserve_identity_and_events(records):
    database, _, task = records
    execution = ExecutionStore(database)
    execution.register_attempt(task.task_id, attempt_id="attempt")
    invocation = ToolInvocation(
        invocation_id="invocation", logical_operation_id="operation",
        task_id=task.task_id, attempt_id="attempt", tool_name="Read",
    )
    original = JsonObject('{"file_path":"example.txt"}')
    assert execution.record_intent(invocation, proposed_input=original) == invocation

    # 重开后从持久记录读取；同身份重放不得新增事件或重置原始参数。
    reopened = Database(database.path)
    assert reopened.initialize() is None
    execution = ExecutionStore(reopened)
    assert execution.get_invocation("invocation") == invocation
    assert execution.get_proposed_input("invocation") == original
    events = EventStore(reopened)
    committed = events.read_events(task.task_id)
    assert [event.event_type for event in committed] == [
        "task_submitted", "attempt_registered", "tool_proposed",
    ]
    assert [event.attempt_id for event in committed] == [None, "attempt", "attempt"]
    execution.register_attempt(task.task_id, attempt_id="attempt")
    assert execution.record_intent(invocation, proposed_input=original) == invocation
    assert events.read_events(task.task_id) == committed

    # 相同调用 ID 不能覆盖不同参数；拒绝后也不能留下额外事件／outbox。
    with pytest.raises(ExecutionConflict):
        execution.record_intent(
            invocation, proposed_input=JsonObject('{"file_path":"changed.txt"}'),
        )
    assert execution.get_proposed_input("invocation") == original
    assert events.read_events(task.task_id) == committed
    with reopened.read() as connection:
        assert connection.execute("SELECT count(*) FROM tool_invocations").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM outbox").fetchone()[0] == 3


def _invocation(task):
    return ToolInvocation(
        invocation_id="invocation", logical_operation_id="operation",
        task_id=task.task_id, attempt_id="attempt", tool_name="Read",
    )


def _execution_counts(database):
    # 表名是固定测试常量，不接受业务输入。
    with database.read() as connection:
        return tuple(
            connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            for table in ("run_attempts", "tool_invocations", "task_events", "outbox")
        )


def test_message_intent_reopens_current_fact_and_rejects_another_execution(records):
    database, _, task = records
    execution = ExecutionStore(database)
    execution.register_attempt(task.task_id, attempt_id="attempt")
    invocation = _invocation(task)
    message = JsonObject('{"assistant_uuid":"assistant","tool_use_id":"toolu_1","call_index":0}')
    original = JsonObject('{"file_path":"original.txt"}')
    assert execution.get_message_invocation("session", "assistant", "toolu_1") is None
    execution.record_intent(invocation, proposed_input=original, message_ref=message)
    # 消息查询必须返回当前事实，不能把最初 proposed 快照误当作恢复结果。
    saved = execution.save_final_input(
        invocation.invocation_id, expected_version=1,
        final_input=JsonObject('{"file_path":"final.txt"}'),
    )
    reopened = ExecutionStore(Database(database.path))
    assert reopened.get_message_invocation("session", "assistant", "toolu_1") == saved
    with database.read() as connection:
        link = dict(connection.execute("SELECT * FROM tool_message_links").fetchone())
    assert link == {"invocation_id": invocation.invocation_id, "session_id": "session",
                    **message.as_dict()}
    events = EventStore(database).read_events(task.task_id)
    proposed, = [item for item in events if item.event_type == "tool_proposed"]
    assert proposed.payload.as_dict()["message_ref"] == message.as_dict()
    assert proposed.attempt_id == invocation.attempt_id
    before = _execution_counts(database)
    assert reopened.record_intent(invocation, proposed_input=original, message_ref=message) == saved
    # 同一消息换随机调用 ID 仍须拒绝，不能变成另一条执行意图。
    with pytest.raises(ExecutionConflict, match="模型消息调用已登记"):
        reopened.record_intent(
            replace(invocation, invocation_id="another", logical_operation_id="another-operation"),
            proposed_input=original, message_ref=message,
        )
    assert reopened.get_invocation("another") is None
    assert _execution_counts(database) == before
    assert EventStore(database).read_events(task.task_id) == events


def test_message_intent_outbox_failure_rolls_back_link_and_intent(records):
    database, _, task = records
    execution = ExecutionStore(database)
    execution.register_attempt(task.task_id, attempt_id="attempt")
    invocation = _invocation(task)
    message = JsonObject('{"assistant_uuid":"assistant","tool_use_id":"toolu_1","call_index":0}')
    before = _execution_counts(database)
    with database.transaction() as connection:
        connection.execute(
            "CREATE TRIGGER message_fixture_failure BEFORE INSERT ON outbox "
            "WHEN EXISTS (SELECT 1 FROM task_events WHERE event_id = NEW.event_id "
            "AND event_type = 'tool_proposed') "
            "BEGIN SELECT RAISE(ABORT, 'message_fixture_failure'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="message_fixture_failure"):
        execution.record_intent(invocation, proposed_input=JsonObject(), message_ref=message)
    reopened = ExecutionStore(Database(database.path))
    assert reopened.get_invocation(invocation.invocation_id) is None
    assert reopened.get_message_invocation("session", "assistant", "toolu_1") is None
    assert _execution_counts(database) == before
    with database.read() as connection:
        assert connection.execute("SELECT count(*) FROM tool_message_links").fetchone()[0] == 0
    with database.transaction() as connection:
        connection.execute("DROP TRIGGER message_fixture_failure")
    # 原事务已全部回滚，可重新提交意图；本场景从未执行工具或 Hook。
    reopened.record_intent(invocation, proposed_input=JsonObject(), message_ref=message)
    assert reopened.get_message_invocation("session", "assistant", "toolu_1") == invocation
    assert _execution_counts(database) == tuple(old + delta for old, delta in zip(before, (0, 1, 1, 1)))


def test_cross_task_attempt_and_invocation_identity_are_rejected(records):
    database, tasks, task = records
    other = tasks.submit_task("session", "另一个任务").task
    execution = ExecutionStore(database)
    execution.register_attempt(task.task_id, attempt_id="attempt")
    execution.register_attempt(other.task_id, attempt_id="other-attempt")
    original = _invocation(task)
    execution.record_intent(original, proposed_input=JsonObject())
    before = _execution_counts(database)

    with pytest.raises(ExecutionConflict):
        execution.register_attempt(other.task_id, attempt_id="attempt")
    with pytest.raises(ExecutionStoreError):
        execution.record_intent(
            replace(original, invocation_id="new", attempt_id="other-attempt"),
            proposed_input=JsonObject(),
        )
    with pytest.raises(ExecutionConflict):
        execution.record_intent(
            replace(original, task_id=other.task_id, attempt_id="other-attempt"),
            proposed_input=JsonObject(),
        )

    # 事件入口也必须拒绝跨任务关联，不能仅靠调用表的前置检查。
    with pytest.raises(EventStoreError):
        with database.transaction() as connection:
            append_event(
                connection, event_id="invalid-event", task_id=task.task_id,
                attempt_id="other-attempt", occurred_at=datetime.now(UTC),
                event_type="fixture", payload=JsonObject(),
            )
    # 数据库复合外键提供最后约束，不能将已保存调用移到其他任务。
    with pytest.raises(sqlite3.IntegrityError):
        with database.transaction() as connection:
            connection.execute(
                "UPDATE tool_invocations SET task_id = ? WHERE invocation_id = ?",
                (other.task_id, original.invocation_id),
            )
    assert _execution_counts(database) == before
    assert execution.get_invocation(original.invocation_id) == original


def test_attempt_outbox_failure_rolls_back_registration(records):
    database, _, task = records
    execution = ExecutionStore(database)
    before = _execution_counts(database)
    with database.transaction() as connection:
        connection.execute(
            "CREATE TRIGGER fixture_failure BEFORE INSERT ON outbox "
            "BEGIN SELECT RAISE(ABORT, 'fixture_failure'); END"
        )

    # 意图及消息绑定的失败由新增场景覆盖；这里仅保留尝试登记的独立路径。
    with pytest.raises(sqlite3.IntegrityError, match="fixture_failure"):
        execution.register_attempt(task.task_id, attempt_id="attempt")
    assert _execution_counts(database) == before
    with database.transaction() as connection:
        connection.execute("DROP TRIGGER fixture_failure")
    execution.register_attempt(task.task_id, attempt_id="attempt")
    changes = tuple(after - old for after, old in zip(_execution_counts(database), before))
    assert changes == (1, 0, 1, 1)


def test_terminal_task_replays_existing_records_but_rejects_new_records(records):
    database, _, task = records
    execution = ExecutionStore(database)
    execution.register_attempt(task.task_id, attempt_id="attempt")
    invocation = _invocation(task)
    execution.record_intent(invocation, proposed_input=JsonObject())
    # 这里只准备终态存储夹具来验证入口门禁，不模拟取消执行或清理完成。
    with database.transaction() as connection:
        connection.execute("UPDATE tasks SET status = 'cancelled' WHERE task_id = ?", (task.task_id,))
    before = _execution_counts(database)
    execution.register_attempt(task.task_id, attempt_id="attempt")
    assert execution.record_intent(invocation, proposed_input=JsonObject()) == invocation
    with pytest.raises(ExecutionStoreError):
        execution.register_attempt(task.task_id, attempt_id="new-attempt")
    with pytest.raises(ExecutionStoreError):
        execution.record_intent(replace(invocation, invocation_id="new"), proposed_input=JsonObject())
    assert _execution_counts(database) == before


def test_independent_connections_replay_same_execution_identity_once(records):
    database, _, task = records
    invocation = _invocation(task)
    ready = Barrier(2)

    def submit():
        execution = ExecutionStore(Database(database.path))
        ready.wait(timeout=5)
        execution.register_attempt(task.task_id, attempt_id="attempt")
        return execution.record_intent(invocation, proposed_input=JsonObject())

    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(submit) for _ in range(2)]
        assert [job.result(timeout=10) for job in jobs] == [invocation, invocation]
    assert _execution_counts(database) == (1, 1, 3, 3)
    assert [event.seq for event in EventStore(database).read_events(task.task_id)] == [1, 2, 3]


def test_upgrade_v2_preserves_task_events_and_readable_backup(tmp_path, monkeypatch):
    current = database_module._MIGRATIONS
    monkeypatch.setattr(database_module, "_MIGRATIONS", current[:2])
    database = Database(tmp_path / "upgrade.sqlite3")
    database.initialize()
    tasks = TaskStore(database)
    now = datetime(2026, 11, 5, tzinfo=UTC)
    tasks.create_session(SessionRecord(
        session_id="session", requested_cwd=str(tmp_path), cwd=str(tmp_path),
        transcript_path=str(tmp_path / "session.jsonl"), config_version="fixture",
        created_at=now, updated_at=now,
    ))
    tasks.submit_task("session", "升级前任务", request_key="request")
    tables = ("schema_migrations", "tasks", "task_events", "outbox")
    with database.read() as connection:
        before = {table: [tuple(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY rowid")]
                  for table in tables}

    monkeypatch.setattr(database_module, "_MIGRATIONS", current)
    with pytest.raises(DatabaseError):
        database.initialize()
    backup = database.initialize(backup_dir=tmp_path / "backups")
    assert backup is not None
    # 备份用只读独立连接重开，必须确实是升级前版本及原始事实。
    with closing(sqlite3.connect(backup.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        for table in tables:
            assert list(connection.execute(f"SELECT * FROM {table} ORDER BY rowid")) == before[table]
        assert connection.execute("SELECT 1 FROM sqlite_schema WHERE name = 'run_attempts'").fetchone() is None
    with database.read() as connection:
        for table in tables:
            rows = [tuple(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY rowid")]
            if table == "schema_migrations":
                assert rows[:2] == before[table] and len(rows) == len(current)
            else:
                assert rows == before[table]
        assert connection.execute("SELECT count(*) FROM run_attempts").fetchone()[0] == 0
        assert connection.execute("SELECT count(*) FROM tool_invocations").fetchone()[0] == 0


@pytest.fixture
def proposed(records):
    database, _, task = records
    execution = ExecutionStore(database)
    execution.register_attempt(task.task_id, attempt_id="attempt")
    invocation = _invocation(task)
    original = JsonObject('{"file_path":"original.txt"}')
    execution.record_intent(invocation, proposed_input=original)
    return database, execution, invocation, original


def test_final_input_reopen_noop_stale_version_and_intent_replay(proposed):
    database, execution, invocation, original = proposed
    final = JsonObject('{"file_path":"rewritten.txt"}')
    saved = execution.save_final_input("invocation", expected_version=1, final_input=final)
    assert saved == replace(invocation, final_input=final, input_hash=final.sha256, version=2)
    assert saved.status == InvocationStatus.PROPOSED
    reopened = ExecutionStore(Database(database.path))
    assert reopened.get_invocation("invocation") == saved
    assert reopened.get_proposed_input("invocation") == original
    events = EventStore(database)
    committed = events.read_events(invocation.task_id)
    assert committed[-1].event_type == "tool_input_saved"
    assert committed[-1].attempt_id == "attempt"
    assert committed[-1].payload.as_dict() == {
        "invocation_id": "invocation", "invocation_version": 2, "input_hash": final.sha256,
    }
    # 版本检查必须早于参数相等检查，旧写入不能被同参数掩盖。
    with pytest.raises(VersionConflict):
        reopened.save_final_input("invocation", expected_version=1, final_input=final)
    assert reopened.save_final_input("invocation", expected_version=2, final_input=final) == saved
    assert events.read_events(invocation.task_id) == committed

    newer = JsonObject('{"file_path":"newer.txt"}')
    changed = reopened.save_final_input("invocation", expected_version=2, final_input=newer)
    assert changed.version == 3 and changed.input_hash == newer.sha256
    # 旧意图重放只核验原始身份，不得覆盖后续保存的最终输入和版本。
    assert reopened.record_intent(invocation, proposed_input=original) == changed
    assert reopened.get_proposed_input("invocation") == original
    assert [event.seq for event in events.read_events(invocation.task_id)] == [1, 2, 3, 4, 5]


def test_final_input_authorized_record_rejects_even_identical_input(proposed):
    database, execution, _, _ = proposed
    final = JsonObject('{"file_path":"final.txt"}')
    saved = execution.save_final_input("invocation", expected_version=1, final_input=final)
    # 准备受保护状态的存储夹具，只验证此入口门禁，不代表执行过真实审批。
    with database.transaction() as connection:
        connection.execute("UPDATE tool_invocations SET status = 'authorized' WHERE invocation_id = 'invocation'")
    before = execution.get_invocation("invocation")
    counts = _execution_counts(database)
    with pytest.raises(ExecutionStoreError):
        execution.save_final_input("invocation", expected_version=saved.version, final_input=final)
    assert execution.get_invocation("invocation") == before
    assert _execution_counts(database) == counts


def test_final_input_terminal_task_allows_read_noop_but_rejects_new_value(proposed):
    database, execution, invocation, _ = proposed
    final = JsonObject('{"file_path":"final.txt"}')
    saved = execution.save_final_input("invocation", expected_version=1, final_input=final)
    # 仅准备任务终态，不模拟取消资源清理。
    with database.transaction() as connection:
        connection.execute("UPDATE tasks SET status = 'cancelled' WHERE task_id = ?", (invocation.task_id,))
    before = _execution_counts(database)
    assert execution.save_final_input("invocation", expected_version=2, final_input=final) == saved
    with pytest.raises(ExecutionStoreError):
        execution.save_final_input("invocation", expected_version=2, final_input=JsonObject())
    assert execution.get_invocation("invocation") == saved
    assert _execution_counts(database) == before


@pytest.mark.parametrize("failed_table", ["task_events", "outbox"])
def test_final_input_event_failure_rolls_back_value_hash_and_version(proposed, failed_table):
    database, execution, invocation, _ = proposed
    before = _execution_counts(database)
    with database.transaction() as connection:
        connection.execute(
            f"CREATE TRIGGER fixture_failure BEFORE INSERT ON {failed_table} "
            "BEGIN SELECT RAISE(ABORT, 'fixture_failure'); END"
        )
    final = JsonObject('{"file_path":"final.txt"}')
    with pytest.raises(sqlite3.IntegrityError, match="fixture_failure"):
        execution.save_final_input("invocation", expected_version=1, final_input=final)
    assert execution.get_invocation("invocation") == invocation
    assert _execution_counts(database) == before
    with database.transaction() as connection:
        connection.execute("DROP TRIGGER fixture_failure")
    assert execution.save_final_input("invocation", expected_version=1, final_input=final).version == 2


def test_final_input_independent_connections_accept_one_current_version(proposed):
    database, execution, invocation, _ = proposed
    ready = Barrier(2)
    inputs = [JsonObject('{"file_path":"first.txt"}'), JsonObject('{"file_path":"second.txt"}')]

    def submit(final):
        store = ExecutionStore(Database(database.path))
        ready.wait(timeout=5)
        try:
            return store.save_final_input("invocation", expected_version=1, final_input=final)
        except VersionConflict:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(submit, final) for final in inputs]
        results = [job.result(timeout=10) for job in jobs]
    accepted = [value for value in results if value is not None]
    assert len(accepted) == 1 and results.count(None) == 1
    assert execution.get_invocation("invocation") == accepted[0]
    assert accepted[0].version == 2 and accepted[0].final_input in inputs
    assert _execution_counts(database) == (1, 1, 4, 4)
    assert [event.seq for event in EventStore(database).read_events(invocation.task_id)] == [1, 2, 3, 4]
