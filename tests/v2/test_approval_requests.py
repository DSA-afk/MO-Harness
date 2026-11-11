"""V2-03 审批存储：快照、重复请求、回答补存及短事务故障。"""

from datetime import UTC, datetime
import sqlite3

import pytest

from mo_harness.storage.database import Database
from mo_harness.storage.event_store import EventStore
from mo_harness.storage.execution_store import ExecutionConflict, ExecutionStore, ExecutionStoreError
from mo_harness.storage.task_store import TaskStore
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


def test_outbox_failure_rolls_back_answer_and_completion_event(prepared):
    database, execution, saved = prepared
    approval_id = begin(execution, saved)
    before = counts(database)
    with database.transaction() as connection:
        connection.execute(
            "CREATE TRIGGER approval_fixture_failure BEFORE INSERT ON outbox "
            "BEGIN SELECT RAISE(ABORT, 'approval_fixture_failure'); END"
        )

    def write():
        execution.complete_approval_request(approval_id, result=JsonObject('{"allowed":true}'))
        return approval_id

    # 故障发生在回答 UPDATE 及事件 INSERT 之后，验证最晚失败窗口的回滚。
    with pytest.raises(sqlite3.IntegrityError, match="approval_fixture_failure"):
        write()
    assert counts(database) == before
    pending = execution.get_approval_request(approval_id).as_dict()
    assert pending["result"] is None and pending["completed_at"] is None
    with database.transaction() as connection:
        connection.execute("DROP TRIGGER approval_fixture_failure")
    completed_id = write()
    assert counts(database) == tuple(value + increment for value, increment in
                                    zip(before, (0, 1, 1)))
    assert execution.get_approval_request(completed_id).as_dict()["result"] == {"allowed": True}
    assert execution.get_invocation(saved.invocation_id) == saved
