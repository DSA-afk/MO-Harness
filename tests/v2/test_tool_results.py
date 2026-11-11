"""V2-03 结果正文存储：确认事实重读，以及最晚提交失败回滚。"""

from datetime import UTC, datetime
import sqlite3

import pytest

from mo_harness.runtime.executor import prepare_tool_run
from mo_harness.security.hooks import HookOutcome
from mo_harness.security.permissions import Permissions
from mo_harness.storage.database import Database
from mo_harness.storage.event_store import EventStore
from mo_harness.storage.execution_store import ExecutionConflict, ExecutionStore
from mo_harness.storage.task_store import TaskStore
from mo_harness.tasks.models import InvocationStatus, JsonObject, SessionRecord, ToolInvocation
from mo_harness.tools.base import ToolResult
from mo_harness.tools.files import Read


@pytest.fixture
def prepared(tmp_path):
    database = Database(tmp_path / "tool-results.sqlite3")
    database.initialize()
    tasks = TaskStore(database)
    now = datetime(2026, 11, 8, tzinfo=UTC)
    tasks.create_session(SessionRecord(
        session_id="session", requested_cwd=str(tmp_path), cwd=str(tmp_path),
        transcript_path=str(tmp_path / "session.jsonl"), config_version="fixture",
        created_at=now, updated_at=now,
    ))
    task = tasks.submit_task("session", "核对真实结果存储边界").task
    execution = ExecutionStore(database)
    execution.register_attempt(task.task_id, attempt_id="attempt")
    execution.record_intent(ToolInvocation(
        invocation_id="invocation", logical_operation_id="operation",
        task_id=task.task_id, attempt_id="attempt", tool_name="Read",
    ), proposed_input=JsonObject())
    saved = execution.save_final_input(
        "invocation", expected_version=1,
        final_input=JsonObject('{"file_path":"target.txt"}'),
    )
    # 使用真实授权及运行入口建立快照；不执行文件工具，结果正文由场景提供。
    running = prepare_tool_run(
        execution, saved.invocation_id, expected_version=saved.version,
        permissions=Permissions("default", tmp_path), tool=Read(),
        pre=HookOutcome(), hooks_may_approve=False,
    )
    return execution, running


def counts(execution):
    with execution.database.read() as connection:
        return tuple(connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                     for table in ("tool_results", "task_events", "outbox"))


def test_result_reopens_same_submission_reuses_fact_and_conflict_cannot_overwrite(prepared):
    execution, running = prepared
    assert execution.get_tool_result(running.invocation_id) is None
    result = ToolResult("受控结果正文\n保留原始文本", False)
    completed = execution.record_tool_result(running, result=result)
    assert completed.status == InvocationStatus.SUCCEEDED
    assert completed.version == running.version + 1
    assert completed.result_ref is not None
    assert completed.final_input == running.final_input
    reopened = ExecutionStore(Database(execution.database.path))
    assert reopened.get_invocation(running.invocation_id) == completed
    assert reopened.get_tool_result(running.invocation_id) == result
    event, = [item for item in EventStore(execution.database).read_events(running.task_id)
              if item.event_type == "tool_result_saved"]
    assert event.attempt_id == running.attempt_id
    assert event.payload.as_dict() == {
        "invocation_id": running.invocation_id, "running_version": running.version,
        "invocation_version": completed.version, "input_hash": running.input_hash,
        "status": "succeeded", "result_ref": completed.result_ref,
    }
    before = counts(reopened)
    assert reopened.record_tool_result(running, result=result) == completed
    with pytest.raises(ExecutionConflict):
        reopened.record_tool_result(running, result=ToolResult("冲突正文", False))
    assert counts(reopened) == before
    assert reopened.get_tool_result(running.invocation_id) == result


def test_result_outbox_failure_rolls_back_body_state_and_event(prepared):
    execution, running = prepared
    before = counts(execution)
    with execution.database.transaction() as connection:
        connection.execute(
            "CREATE TRIGGER result_fixture_failure BEFORE INSERT ON outbox "
            "WHEN EXISTS (SELECT 1 FROM task_events "
            "WHERE event_id = NEW.event_id AND event_type = 'tool_result_saved') "
            "BEGIN SELECT RAISE(ABORT, 'result_fixture_failure'); END"
        )
    result = ToolResult("受控工具错误返回", True)
    with pytest.raises(sqlite3.IntegrityError, match="result_fixture_failure"):
        execution.record_tool_result(running, result=result)
    reopened = ExecutionStore(Database(execution.database.path))
    assert counts(reopened) == before
    assert reopened.get_invocation(running.invocation_id) == running
    assert reopened.get_tool_result(running.invocation_id) is None
    with execution.database.transaction() as connection:
        connection.execute("DROP TRIGGER result_fixture_failure")
    # 解除故障后只补存内存中的同一返回值，不重跑任何业务工具。
    completed = reopened.record_tool_result(running, result=result)
    assert completed.status == InvocationStatus.FAILED
    assert completed.version == running.version + 1
    assert reopened.get_tool_result(running.invocation_id) == result
    assert counts(reopened) == tuple(value + 1 for value in before)
