"""V2-02 事务事件／outbox：虚构记录与本次临时 SQLite。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
import sqlite3
from threading import Barrier

import pytest

from mo_harness.storage import database as database_module
from mo_harness.storage.database import Database
from mo_harness.storage.event_store import EventConflict, EventStore, EventStoreError, append_event
from mo_harness.storage.task_store import RequestConflict, TaskStore
from mo_harness.tasks.models import ContractError, JsonObject, SessionRecord, TaskStep


@pytest.fixture
def stores(tmp_path):
    database = Database(tmp_path / "events.sqlite3")
    database.initialize()
    tasks = TaskStore(database)
    stamp = datetime(2026, 11, 5, tzinfo=UTC)
    tasks.create_session(SessionRecord(
        session_id="session", requested_cwd="D:/entry", cwd="D:/actual",
        transcript_path=str(tmp_path / "session.jsonl"), config_version="config-1",
        created_at=stamp, updated_at=stamp,
    ))
    return database, tasks, EventStore(database)


def save_plan(tasks, task):
    return tasks.save_plan(
        task.task_id, expected_version=task.version, plan="提交后的计划",
        budget=JsonObject('{"request_limit":7}'),
        steps=(TaskStep(step_id="step", task_id=task.task_id, description="验证步骤"),),
    )


def counts(database):
    with database.read() as connection:
        return tuple(connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                     for table in ("tasks", "task_events", "outbox"))


def test_task_and_plan_events_reopen_with_ordered_cursor_and_snapshots(stores):
    database, tasks, events = stores
    task = tasks.submit_task("session", "验证事件").task
    updated = save_plan(tasks, task)
    reopened = EventStore(Database(database.path))
    saved = reopened.read_events(task.task_id)
    assert [item.seq for item in saved] == [1, 2]
    assert [item.event_type for item in saved] == ["task_submitted", "task_plan_saved"]
    assert saved[0].payload.as_dict()["task_version"] == 1
    snapshot = saved[1].payload.as_dict()
    assert snapshot["task_version"] == updated.version == 2
    assert snapshot["plan"] == updated.plan
    assert snapshot["budget"] == {"request_limit": 7}
    assert snapshot["steps"][0]["step_id"] == "step"
    assert snapshot["steps"][0]["version"] == 1
    assert reopened.get_event(saved[1].event_id) == saved[1]
    assert reopened.read_events(task.task_id, after_seq=1, limit=1) == (saved[1],)
    assert reopened.read_events(task.task_id, after_seq=2) == ()
    child = tasks.submit_task("session", "子任务", parent_task_id=task.task_id).task
    child_event = events.read_events(child.task_id)[0]
    assert child_event.seq == 1 and child_event.parent_task_id == task.task_id
    assert counts(database) == (2, 3, 3)


def test_duplicate_submission_and_conflict_do_not_create_more_events(stores):
    database, tasks, events = stores
    first = tasks.submit_task("session", "同一请求", request_key="request")
    second = tasks.submit_task("session", "同一请求", request_key="request")
    assert first.created and not second.created and first.task == second.task
    with pytest.raises(RequestConflict):
        tasks.submit_task("session", "不同内容", request_key="request")
    assert counts(database) == (1, 1, 1)
    assert len(events.read_events(first.task.task_id)) == 1


def test_stable_event_replay_keeps_seq_and_delivery_ack(stores):
    database, tasks, events = stores
    task = tasks.submit_task("session", "稳定身份").task
    values = dict(event_id="stable", task_id=task.task_id, occurred_at=task.updated_at,
                  event_type="fixture", payload=JsonObject('{"value":1}'))
    with database.transaction() as connection:
        first = append_event(connection, **values)
        assert append_event(connection, **values) == first
    events.mark_delivered(events.read_events(task.task_id)[0].event_id)
    assert events.mark_delivered("stable") is True
    with database.transaction() as connection:
        assert append_event(connection, **values) == first
    assert first.seq == 2 and counts(database) == (1, 2, 2)
    with database.read() as connection:
        row = connection.execute("SELECT * FROM outbox WHERE event_id = 'stable'").fetchone()
        assert row["attempts"] == 1 and row["delivered_at"] is not None


@pytest.mark.parametrize("changed", ["payload", "time", "type", "task"])
def test_same_event_id_cannot_bind_different_content(stores, changed):
    database, tasks, events = stores
    task = tasks.submit_task("session", "原事件").task
    other = tasks.submit_task("session", "其他任务").task
    values = dict(event_id="stable", task_id=task.task_id, occurred_at=task.updated_at,
                  event_type="fixture", payload=JsonObject())
    with database.transaction() as connection:
        original = append_event(connection, **values)
    values.update({
        "payload": {"payload": JsonObject('{"value":true}')},
        "time": {"occurred_at": task.updated_at + timedelta(seconds=1)},
        "type": {"event_type": "different"}, "task": {"task_id": other.task_id},
    }[changed])
    with pytest.raises(EventConflict):
        with database.transaction() as connection:
            append_event(connection, **values)
    assert events.get_event("stable") == original
    assert counts(database) == (2, 3, 3)


def test_outbox_failure_reopen_order_and_idempotent_ack(stores):
    database, tasks, events = stores
    task = tasks.submit_task("session", "按序投递").task
    save_plan(tasks, task)
    saved = events.read_events(task.task_id)
    pending = events.list_pending()
    assert len(pending) == 1 and pending[0].event == saved[0]
    assert pending[0].transcript_path.endswith("session.jsonl")
    assert events.mark_failed(saved[0].event_id, error_code="write_failed") is True
    reopened = EventStore(Database(database.path))
    retry = reopened.list_pending()[0]
    assert retry.event == saved[0] and retry.attempts == 1
    assert retry.last_error_code == "write_failed"
    with pytest.raises(EventStoreError, match="较早事件"):
        reopened.mark_delivered(saved[1].event_id)
    assert reopened.mark_delivered(saved[0].event_id) is True
    assert reopened.mark_delivered(saved[0].event_id) is False
    assert reopened.mark_failed(saved[0].event_id, error_code="late_failure") is False
    assert reopened.list_pending()[0].event == saved[1]
    with database.read() as connection:
        row = connection.execute("SELECT * FROM outbox WHERE event_id = ?", (saved[0].event_id,)).fetchone()
        assert row["attempts"] == 2 and row["last_error_code"] is None
    reopened.mark_delivered(saved[1].event_id)
    assert reopened.list_pending() == ()
    assert reopened.read_events(task.task_id) == saved


@pytest.mark.parametrize("operation", ["submit", "plan"])
@pytest.mark.parametrize("failed_table", ["task_events", "outbox"])
def test_event_or_outbox_failure_rolls_back_entire_task_transaction(stores, operation, failed_table):
    database, tasks, events = stores
    before_task = before_steps = None
    if operation == "plan":
        task = tasks.submit_task("session", "已有任务").task
        before_task = save_plan(tasks, task)
        before_steps = tasks.list_steps(task.task_id)
    before = counts(database)
    with database.transaction() as connection:
        connection.execute(
            f"CREATE TRIGGER fixture_failure BEFORE INSERT ON {failed_table} "
            "BEGIN SELECT RAISE(ABORT, 'fixture_failure'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="fixture_failure"):
        if operation == "submit":
            tasks.submit_task("session", "失败提交", request_key="request")
        else:
            tasks.save_plan(before_task.task_id, expected_version=before_task.version,
                            plan="不能留下", budget=JsonObject(), steps=())
    assert counts(database) == before
    if before_task is not None:
        assert tasks.get_task(before_task.task_id) == before_task
        assert tasks.list_steps(before_task.task_id) == before_steps
    with database.transaction() as connection:
        connection.execute("DROP TRIGGER fixture_failure")
    if operation == "submit":
        created = tasks.submit_task("session", "失败提交", request_key="request")
        assert created.created and events.read_events(created.task.task_id)[0].seq == 1
    else:
        updated = tasks.save_plan(before_task.task_id, expected_version=before_task.version,
                                  plan="恢复保存", budget=JsonObject(), steps=())
        saved = events.read_events(updated.task_id)
        assert [item.seq for item in saved] == [1, 2, 3]
        assert saved[-1].payload.as_dict()["task_version"] == updated.version


def test_independent_connections_allocate_distinct_task_sequences(stores):
    database, tasks, events = stores
    task = tasks.submit_task("session", "并发序号").task
    start = Barrier(2)

    def append(event_id):
        local = Database(database.path)
        start.wait(timeout=5)
        with local.transaction() as connection:
            return append_event(connection, event_id=event_id, task_id=task.task_id,
                                occurred_at=task.updated_at, event_type="fixture", payload=JsonObject())

    with ThreadPoolExecutor(max_workers=2) as executor:
        first, second = executor.submit(append, "first"), executor.submit(append, "second")
        assert {first.result(timeout=10).seq, second.result(timeout=10).seq} == {2, 3}
    assert [event.seq for event in events.read_events(task.task_id)] == [1, 2, 3]


def test_append_requires_explicit_transaction_and_existing_task(stores):
    database, tasks, events = stores
    task = tasks.submit_task("session", "边界").task
    values = dict(event_id="fixture", task_id=task.task_id, occurred_at=task.updated_at,
                  event_type="fixture", payload=JsonObject())
    with closing(sqlite3.connect(database.path, autocommit=True)) as connection:
        with pytest.raises(EventStoreError, match="写事务"):
            append_event(connection, **values)
    with pytest.raises(EventStoreError, match="任务不存在"):
        with database.transaction() as connection:
            append_event(connection, **dict(values, task_id="missing"))
    assert events.get_event("missing") is None
    with pytest.raises(EventStoreError):
        events.read_events("missing")
    for operation in (events.mark_delivered, lambda event_id: events.mark_failed(event_id, error_code="fixture")):
        with pytest.raises(EventStoreError):
            operation("missing")


@pytest.mark.parametrize("operation", [
    lambda events, task_id: events.read_events(task_id, after_seq=True),
    lambda events, task_id: events.read_events(task_id, after_seq=-1),
    lambda events, task_id: events.read_events(task_id, limit=0),
    lambda events, task_id: events.list_pending(limit=True),
])
def test_invalid_cursor_and_limit_are_rejected(stores, operation):
    _, tasks, events = stores
    task = tasks.submit_task("session", "分页边界").task
    with pytest.raises(ContractError):
        operation(events, task.task_id)


def test_failure_metadata_rejects_raw_error_text(stores):
    _, tasks, events = stores
    task = tasks.submit_task("session", "错误标识").task
    event_id = events.read_events(task.task_id)[0].event_id
    with pytest.raises(ContractError):
        events.mark_failed(event_id, error_code="raw error with details")
    assert events.list_pending()[0].attempts == 0


@pytest.mark.parametrize("statement", [
    "INSERT INTO outbox (event_id) VALUES ('missing')",
    "UPDATE task_events SET seq = 0",
    "UPDATE task_events SET seq = 1 WHERE seq = 2",
    "UPDATE task_events SET payload_json = '[]'",
])
def test_event_and_outbox_database_constraints(stores, statement):
    database, tasks, events = stores
    task = tasks.submit_task("session", "持久约束").task
    save_plan(tasks, task)
    before = events.read_events(task.task_id)
    with pytest.raises(sqlite3.IntegrityError):
        with database.transaction() as connection:
            connection.execute(statement)
    assert events.read_events(task.task_id) == before


def test_upgrade_from_v1_preserves_old_task_without_inventing_history(tmp_path, monkeypatch):
    current = database_module._MIGRATIONS
    database = Database(tmp_path / "upgrade.sqlite3")
    monkeypatch.setattr(database_module, "_MIGRATIONS", (current[0],))
    database.initialize()
    with database.transaction() as connection:
        connection.execute("""INSERT INTO sessions (
            session_id, requested_cwd, cwd, transcript_path, config_version,
            created_at, updated_at, status, schema_version
        ) VALUES ('session', 'entry', 'actual', 'fixture.jsonl', 'config',
                  '2026-11-04T00:00:00+00:00', '2026-11-04T00:00:00+00:00', 'active', 1)""")
        connection.execute("""INSERT INTO tasks (
            task_id, session_id, root_task_id, goal, status, version, plan,
            budget_json, created_at, updated_at, schema_version
        ) VALUES ('old', 'session', 'old', '旧任务', 'queued', 1, '旧计划', '{}',
                  '2026-11-04T00:00:00+00:00', '2026-11-04T00:00:00+00:00', 1)""")
    monkeypatch.setattr(database_module, "_MIGRATIONS", current)
    backup = database.initialize(backup_dir=tmp_path / "backups")
    assert backup is not None
    tasks, events = TaskStore(database), EventStore(database)
    old = tasks.get_task("old")
    assert old.plan == "旧计划" and events.read_events("old") == ()
    updated = tasks.save_plan("old", expected_version=1, plan="新计划", budget=JsonObject(), steps=())
    first = events.read_events("old")[0]
    assert first.seq == 1 and first.payload.as_dict()["task_version"] == updated.version == 2
    monkeypatch.setattr(database_module, "_MIGRATIONS", (current[0],))
    with Database(backup).read() as connection:
        assert connection.execute("SELECT plan FROM tasks WHERE task_id = 'old'").fetchone()[0] == "旧计划"
        assert connection.execute("SELECT count(*) FROM schema_migrations").fetchone()[0] == 1
