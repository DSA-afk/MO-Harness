"""V2-02 任务存储：只使用本次临时 SQLite 和虚构记录。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
import sqlite3
from threading import Barrier

import pytest

from mo_harness.storage.database import Database
from mo_harness.storage.task_store import (
    RequestConflict,
    TaskStore,
    TaskStoreError,
    VersionConflict,
)
from mo_harness.tasks.models import (
    ContractError,
    JsonObject,
    SessionRecord,
    SessionStatus,
    StepStatus,
    TaskStatus,
    TaskStep,
)


def session_record(session_id="session", **changes):
    stamp = datetime(2026, 11, 4, tzinfo=UTC)
    return replace(SessionRecord(
        session_id=session_id, requested_cwd="D:/entry", cwd="D:/actual",
        transcript_path="D:/fixture/transcript.jsonl", config_version="config-1",
        created_at=stamp, updated_at=stamp,
    ), **changes)


@pytest.fixture
def store(tmp_path):
    database = Database(tmp_path / "任务.sqlite3")
    database.initialize()
    result = TaskStore(database)
    result.create_session(session_record())
    return result


def step(task, step_id="first", **changes):
    return replace(TaskStep(
        step_id=step_id, task_id=task.task_id, description="检查步骤",
    ), **changes)


def save_plan(store, task, steps, **changes):
    values = dict(
        expected_version=task.version, plan="已保存计划",
        budget=JsonObject('{"request_limit":10}'), steps=steps,
    )
    values.update(changes)
    return store.save_plan(task.task_id, **values)


def test_session_registration_reopen_and_identity_conflict(store):
    record = session_record()
    assert store.create_session(record) == record
    reopened = TaskStore(Database(store.database.path))
    assert reopened.get_session("session") == record
    assert reopened.get_session("missing") is None
    with pytest.raises(TaskStoreError, match="已绑定"):
        store.create_session(replace(record, cwd="D:/different"))
    assert reopened.get_session("session") == record
    child = session_record("fork", parent_session_id="session", source_message_seq=0)
    assert store.create_session(child) == child
    assert reopened.get_session("fork") == child


@pytest.mark.parametrize("changes, error", [
    ({"status": SessionStatus.CLOSED}, TaskStoreError),
    ({"message_seq": 1}, TaskStoreError),
    ({"updated_at": datetime(2026, 11, 3, tzinfo=UTC)}, ContractError),
    ({"parent_session_id": "missing"}, TaskStoreError),
    ({"parent_session_id": "session", "source_message_seq": 1}, TaskStoreError),
    ({"parent_session_id": "child"}, TaskStoreError),
])
def test_invalid_session_registration_is_not_saved(store, changes, error):
    with pytest.raises(error):
        store.create_session(session_record("child", **changes))
    assert store.get_session("child") is None


def test_submit_reopen_preserves_fields_and_request_intent(store):
    initial_budget = JsonObject('{"limits":{"tokens":100},"requests_used":0}')
    submitted = store.submit_task(
        "session", "检查任务", request_key="request", plan="初始计划",
        budget=initial_budget,
    )
    task = submitted.task
    assert submitted.created is True
    assert task.status is TaskStatus.QUEUED and task.version == 1
    assert task.root_task_id == task.task_id and task.parent_task_id is None
    assert task.created_at == task.updated_at
    assert task.created_at.utcoffset() == timedelta(0)
    assert task.plan == "初始计划" and task.budget == initial_budget

    reopened = TaskStore(Database(store.database.path))
    assert reopened.get_task(task.task_id) == task
    assert reopened.get_task("missing") is None
    assert reopened.list_steps(task.task_id) == ()
    with pytest.raises(TaskStoreError):
        reopened.list_steps("missing")

    updated = save_plan(store, task, ())
    # 原提交签名不能随当前计划变化；相同请求返回已经更新的任务。
    reused = reopened.submit_task(
        "session", "检查任务", request_key="request", plan="初始计划",
        budget=JsonObject('{"requests_used":0,"limits":{"tokens":100}}'),
    )
    assert reused.created is False and reused.task == updated
    with store.database.read() as connection:
        assert connection.execute("SELECT count(*) FROM tasks").fetchone()[0] == 1


@pytest.mark.parametrize("changes", [
    {"goal": "不同目标"}, {"plan": "不同计划"},
    {"budget": JsonObject('{"requests_used":1}')},
    {"parent_task_id": "missing"},
])
def test_same_request_key_with_different_intent_is_rejected(store, changes):
    original = store.submit_task("session", "检查任务", request_key="request")
    values = dict(goal="检查任务", plan="", budget=JsonObject(), parent_task_id=None)
    values.update(changes)
    with pytest.raises(RequestConflict):
        store.submit_task("session", request_key="request", **values)
    assert store.get_task(original.task.task_id) == original.task
    with store.database.read() as connection:
        assert connection.execute("SELECT count(*) FROM tasks").fetchone()[0] == 1


def test_request_scope_and_intentional_resubmission(store):
    store.create_session(session_record("other"))
    submissions = [
        store.submit_task("session", "同一目标", request_key="request"),
        store.submit_task("other", "同一目标", request_key="request"),
        store.submit_task("session", "同一目标", request_key="new-request"),
        store.submit_task("session", "同一目标"),
        store.submit_task("session", "同一目标"),
    ]
    assert all(result.created for result in submissions)
    assert len({result.task.task_id for result in submissions}) == 5


def test_two_threads_submit_same_request_through_independent_connections(store):
    start = Barrier(2)

    def submit():
        local = TaskStore(Database(store.database.path))
        start.wait(timeout=5)
        return local.submit_task("session", "并发提交", request_key="concurrent")

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(submit)
        second = executor.submit(submit)
        results = (first.result(timeout=10), second.result(timeout=10))

    assert {result.created for result in results} == {True, False}
    assert results[0].task == results[1].task
    with store.database.read() as connection:
        assert connection.execute("SELECT count(*) FROM tasks").fetchone()[0] == 1


def test_closed_session_allows_original_replay_but_not_new_tasks(store):
    original = store.submit_task("session", "检查任务", request_key="request")
    # 仅构造持久事实，不把测试 SQL 当作业务状态迁移入口。
    with store.database.transaction() as connection:
        connection.execute("UPDATE sessions SET status = 'closed'")
    assert store.submit_task("session", "检查任务", request_key="request").task == original.task
    with pytest.raises(TaskStoreError, match="关闭"):
        store.submit_task("session", "检查任务", request_key="new")
    with pytest.raises(TaskStoreError, match="不存在"):
        store.submit_task("missing", "检查任务")


def test_parent_and_root_relationships_are_saved_in_one_session(store):
    root = store.submit_task("session", "根任务").task
    child = store.submit_task("session", "子任务", parent_task_id=root.task_id).task
    grandchild = store.submit_task("session", "后代任务", parent_task_id=child.task_id).task
    assert child.root_task_id == grandchild.root_task_id == root.task_id
    assert grandchild.parent_task_id == child.task_id
    assert store.get_task(grandchild.task_id) == grandchild
    store.create_session(session_record("other"))
    with pytest.raises(TaskStoreError, match="同一会话"):
        store.submit_task("other", "跨会话", parent_task_id=root.task_id)
    with pytest.raises(TaskStoreError, match="父任务不存在"):
        store.submit_task("session", "缺失父任务", parent_task_id="missing")


@pytest.mark.parametrize("status", ["succeeded", "failed", "cancelled"])
def test_terminal_parent_cannot_gain_new_child(store, status):
    parent = store.submit_task("session", "父任务").task
    with store.database.transaction() as connection:
        connection.execute("UPDATE tasks SET status = ? WHERE task_id = ?", (status, parent.task_id))
    with pytest.raises(TaskStoreError, match="终态"):
        store.submit_task("session", "新子任务", parent_task_id=parent.task_id)


def test_invalid_root_ownership_is_rejected(store):
    root = store.submit_task("session", "根任务").task
    child = store.submit_task("session", "子任务", parent_task_id=root.task_id).task
    store.create_session(session_record("other"))
    other_root = store.submit_task("other", "其他根任务").task
    with store.database.transaction() as connection:
        connection.execute("UPDATE tasks SET root_task_id = ? WHERE task_id = ?",
                           (other_root.task_id, child.task_id))
    with pytest.raises(TaskStoreError, match="根关联"):
        store.submit_task("session", "新后代", parent_task_id=child.task_id)


def test_plan_full_snapshot_versions_reopen_and_clear(store):
    task = store.submit_task("session", "检查计划").task
    initial = (
        step(task, "z"),
        step(task, "a", depends_on=("z",)),
    )
    updated = save_plan(store, task, initial)
    assert updated.version == 2 and updated.updated_at >= task.updated_at
    assert updated.created_at == task.created_at and updated.status == task.status
    assert updated.plan == "已保存计划"
    assert updated.budget == JsonObject('{"request_limit":10}')
    reopened = TaskStore(Database(store.database.path))
    persisted = reopened.list_steps(task.task_id)
    assert tuple(item.step_id for item in persisted) == ("a", "z")
    assert persisted[0].depends_on == ("z",)
    assert all(item.version == 1 for item in persisted)
    assert reopened.get_task(task.task_id) == updated
    changed = save_plan(store, updated, (
        replace(persisted[1], description="保留并修改"),
        step(task, "new", depends_on=("z",)),
    ))
    after = {item.step_id: item for item in reopened.list_steps(task.task_id)}
    assert set(after) == {"z", "new"}
    assert after["z"].version == 2 and after["new"].version == 1
    assert after["z"].description == "保留并修改"
    cleared = save_plan(store, changed, ())
    assert cleared.version == 4 and reopened.list_steps(task.task_id) == ()


def test_stale_task_and_step_versions_do_not_change_saved_plan(store):
    task = store.submit_task("session", "检查冲突").task
    initial = (step(task),)
    updated = save_plan(store, task, initial)
    with pytest.raises(VersionConflict, match="任务版本"):
        save_plan(store, task, ())
    current_steps = store.list_steps(task.task_id)
    advanced = save_plan(store, updated, current_steps)
    with pytest.raises(VersionConflict, match="步骤版本"):
        save_plan(store, advanced, current_steps)
    assert store.get_task(task.task_id) == advanced
    assert store.list_steps(task.task_id)[0].version == 2


@pytest.mark.parametrize("kind, error", [
    ("list", ContractError), ("wrong-type", ContractError),
    ("other-task", ContractError), ("duplicate", ContractError),
    ("missing-dependency", ContractError), ("cycle", ContractError),
    ("running", TaskStoreError), ("evidence", TaskStoreError),
    ("new-version", ContractError),
])
def test_invalid_step_snapshots_leave_task_unchanged(store, kind, error):
    task = store.submit_task("session", "检查步骤").task
    one = step(task)
    cases = {
        "list": [one], "wrong-type": ("first",),
        "other-task": (replace(one, task_id="other"),),
        "duplicate": (one, one),
        "missing-dependency": (replace(one, depends_on=("missing",)),),
        "cycle": (replace(one, depends_on=("second",)), step(task, "second", depends_on=("first",))),
        "running": (replace(one, status=StepStatus.RUNNING),),
        "evidence": (replace(one, evidence_refs=("result",)),),
        "new-version": (replace(one, version=2),),
    }
    with pytest.raises(error):
        save_plan(store, task, cases[kind])
    assert store.get_task(task.task_id) == task
    assert store.list_steps(task.task_id) == ()


def test_late_step_insert_failure_rolls_back_task_and_old_steps(store):
    task = store.submit_task("session", "原任务").task
    original = save_plan(store, task, (step(task, "old"),))
    old_steps = store.list_steps(task.task_id)
    other = store.submit_task("session", "另一任务").task
    save_plan(store, other, (step(other, "occupied"),))

    # 更新任务、删除旧步骤并插入首个新步骤后，第二个步骤触发全局唯一约束。
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        save_plan(store, original, (step(task, "first-new"), step(task, "occupied")))
    assert store.get_task(task.task_id) == original
    assert store.list_steps(task.task_id) == old_steps
    assert store.list_steps(other.task_id)[0].step_id == "occupied"
    assert save_plan(store, original, old_steps).version == original.version + 1


@pytest.mark.parametrize("kind", ["task-running", "step-running", "step-evidence"])
def test_plan_cannot_replace_execution_facts(store, kind):
    task = store.submit_task("session", "保护执行事实").task
    updated = save_plan(store, task, (step(task),))
    with store.database.transaction() as connection:
        if kind == "task-running":
            connection.execute("UPDATE tasks SET status = 'running' WHERE task_id = ?", (task.task_id,))
        elif kind == "step-running":
            connection.execute("UPDATE task_steps SET status = 'running'")
        else:
            connection.execute("UPDATE task_steps SET evidence_refs_json = '[\"result\"]'")
    before_task, before_steps = store.get_task(task.task_id), store.list_steps(task.task_id)
    with pytest.raises(TaskStoreError):
        save_plan(store, updated, ())
    assert store.get_task(task.task_id) == before_task
    assert store.list_steps(task.task_id) == before_steps


@pytest.mark.parametrize("version", [True, 0, 1.5])
def test_invalid_expected_versions_are_rejected(store, version):
    task = store.submit_task("session", "检查版本").task
    with pytest.raises(ContractError):
        save_plan(store, task, (), expected_version=version)
    assert store.get_task(task.task_id) == task


def test_missing_task_cannot_save_plan(store):
    with pytest.raises(TaskStoreError, match="不存在"):
        store.save_plan("missing", expected_version=1, plan="", budget=JsonObject(), steps=())
