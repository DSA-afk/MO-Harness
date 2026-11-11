"""V2-03 后置 Hook 存储：单次登记与完成回滚，不执行外部 Hook。"""

import asyncio
import json
import sqlite3
from dataclasses import asdict
from datetime import UTC, datetime

import pytest

from mo_harness.core import events as ev
from mo_harness.runtime.executor import prepare_tool_run, run_posttool_hook
from mo_harness.security.hooks import HookEngine, HookOutcome, HookRegistration
from mo_harness.security.permissions import Permissions
from mo_harness.storage.database import Database
from mo_harness.storage.event_store import EventStore
from mo_harness.storage.execution_store import ExecutionConflict, ExecutionStore
from mo_harness.storage.task_store import TaskStore
from mo_harness.tasks.models import JsonObject, SessionRecord, ToolInvocation
from mo_harness.tools.base import ToolResult
from mo_harness.tools.files import Read


@pytest.fixture
def completed_call(tmp_path):
    database = Database(tmp_path / "posttool.sqlite3")
    database.initialize()
    tasks = TaskStore(database)
    now = datetime(2026, 11, 8, tzinfo=UTC)
    tasks.create_session(SessionRecord(
        session_id="session", requested_cwd=str(tmp_path), cwd=str(tmp_path),
        transcript_path=str(tmp_path / "session.jsonl"), config_version="fixture",
        created_at=now, updated_at=now,
    ))
    task = tasks.submit_task("session", "核对后置 Hook 返回与真实结果分离").task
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
    # 真实权限与存储入口建立完成快照；不执行 Read 或任何外部 Hook。
    running = prepare_tool_run(
        execution, saved.invocation_id, expected_version=saved.version,
        permissions=Permissions("default", tmp_path), tool=Read(),
        pre=HookOutcome(), hooks_may_approve=False,
    )
    result = ToolResult("已经确认的工具正文", False)
    completed = execution.record_tool_result(running, result=result)
    return execution, completed, result


def counts(execution):
    with execution.database.read() as connection:
        return tuple(connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                     for table in ("posttool_runs", "task_events", "outbox"))


def test_posttool_reopens_pending_then_completed_without_changing_tool_result(completed_call):
    execution, completed, result = completed_call
    assert execution.get_posttool_run(completed.invocation_id) is None
    before = counts(execution)
    posttool_id = execution.begin_posttool_run(completed, permission_mode="default")
    reopened = ExecutionStore(Database(execution.database.path))
    pending = reopened.get_posttool_run(completed.invocation_id).as_dict()
    assert pending == {
        "posttool_id": posttool_id, "invocation_id": completed.invocation_id,
        "invocation_version": completed.version, "input_hash": completed.input_hash,
        "result_ref": completed.result_ref, "permission_mode": "default",
        "created_at": pending["created_at"], "completed_at": None, "outcome": None,
    }
    assert pending["created_at"]
    assert counts(reopened) == tuple(value + 1 for value in before)
    # 一旦登记，无论返回是否确认，都不允许借新随机 ID 再次启动。
    with pytest.raises(ExecutionConflict, match="已登记"):
        reopened.begin_posttool_run(completed, permission_mode="default")
    outcome = JsonObject('{"blocked":true,"reasons":["人工核对"],"context":["反馈"]}')
    reopened.complete_posttool_run(posttool_id, outcome=outcome)
    confirmed = ExecutionStore(Database(execution.database.path))
    record = confirmed.get_posttool_run(completed.invocation_id).as_dict()
    assert record["outcome"] == outcome.as_dict() and record["completed_at"]
    assert record["created_at"] == pending["created_at"]
    after = counts(confirmed)
    assert after == (before[0] + 1, before[1] + 2, before[2] + 2)
    confirmed.complete_posttool_run(posttool_id, outcome=outcome)
    with pytest.raises(ExecutionConflict, match="不同返回"):
        confirmed.complete_posttool_run(posttool_id, outcome=JsonObject('{"blocked":false}'))
    with pytest.raises(ExecutionConflict, match="已登记"):
        confirmed.begin_posttool_run(completed, permission_mode="default")
    assert counts(confirmed) == after
    assert confirmed.get_posttool_run(completed.invocation_id).as_dict() == record
    assert confirmed.get_invocation(completed.invocation_id) == completed
    assert confirmed.get_tool_result(completed.invocation_id) == result
    events = [item for item in EventStore(execution.database).read_events(completed.task_id)
              if item.event_type.startswith("tool_posttool_")]
    assert [item.event_type for item in events] == [
        "tool_posttool_started", "tool_posttool_completed",
    ]
    for event in events:
        assert event.attempt_id == completed.attempt_id
        assert event.payload.as_dict() == {
            "posttool_id": posttool_id, "invocation_id": completed.invocation_id,
            "invocation_version": completed.version, "input_hash": completed.input_hash,
            "result_ref": completed.result_ref,
        }


def test_posttool_completion_outbox_failure_keeps_pending_and_real_result(completed_call):
    execution, completed, result = completed_call
    posttool_id = execution.begin_posttool_run(completed, permission_mode="default")
    pending = execution.get_posttool_run(completed.invocation_id)
    before = counts(execution)
    with execution.database.transaction() as connection:
        connection.execute(
            "CREATE TRIGGER posttool_fixture_failure BEFORE INSERT ON outbox "
            "WHEN EXISTS (SELECT 1 FROM task_events "
            "WHERE event_id = NEW.event_id AND event_type = 'tool_posttool_completed') "
            "BEGIN SELECT RAISE(ABORT, 'posttool_fixture_failure'); END"
        )
    outcome = JsonObject('{"blocked":false,"context":["已返回"]}')
    with pytest.raises(sqlite3.IntegrityError, match="posttool_fixture_failure"):
        execution.complete_posttool_run(posttool_id, outcome=outcome)
    reopened = ExecutionStore(Database(execution.database.path))
    assert counts(reopened) == before
    assert reopened.get_posttool_run(completed.invocation_id) == pending
    assert reopened.get_invocation(completed.invocation_id) == completed
    assert reopened.get_tool_result(completed.invocation_id) == result
    with execution.database.transaction() as connection:
        connection.execute("DROP TRIGGER posttool_fixture_failure")
    # 解除故障后只补存同一内存返回，不重新登记或执行 Hook。
    reopened.complete_posttool_run(posttool_id, outcome=outcome)
    assert reopened.get_posttool_run(completed.invocation_id).as_dict()["outcome"] == outcome.as_dict()
    assert counts(reopened) == (before[0], before[1] + 1, before[2] + 1)


def test_runtime_hook_commits_start_and_return_before_reporting_feedback(completed_call, monkeypatch, tmp_path):
    execution, completed, real_result = completed_call
    registration = HookRegistration("PostToolUse", "Read", "fixture", 1.0, False, "fixture")
    hooks = HookEngine([registration], "session", tmp_path / "session.jsonl", tmp_path)
    bus = ev.EventBus()
    observed = []
    bus.subscribe(observed.append)

    async def controlled_process(item, payload):
        # 保留真实引擎调度与聚合，只替换外部进程；独立连接核对开始已提交。
        reopened = ExecutionStore(Database(execution.database.path))
        pending = reopened.get_posttool_run(completed.invocation_id).as_dict()
        assert pending["outcome"] is None and pending["completed_at"] is None
        assert pending["result_ref"] == completed.result_ref
        assert payload["hook_event_name"] == "PostToolUse"
        assert payload["session_id"] == "session" and payload["permission_mode"] == "default"
        assert payload["tool_name"] == completed.tool_name
        assert payload["tool_input"] == completed.final_input.as_dict()
        assert payload["tool_response"] == asdict(real_result)
        return item, 0, json.dumps({
            "decision": "block", "reason": "需要复核", "systemMessage": "已检查",
            "hookSpecificOutput": {"additionalContext": "请核对产物"},
        }, ensure_ascii=False), ""

    def report(outcome, event):
        # 报告回调执行前，聚合返回必须已持久化，工具事实不能被反馈覆盖。
        reopened = ExecutionStore(Database(execution.database.path))
        confirmed = reopened.get_posttool_run(completed.invocation_id).as_dict()
        assert event == "PostToolUse" and confirmed["completed_at"]
        assert confirmed["outcome"] == asdict(outcome)
        assert reopened.get_invocation(completed.invocation_id) == completed
        assert reopened.get_tool_result(completed.invocation_id) == real_result
        observed.append("reported")

    monkeypatch.setattr(hooks, "_run_one", controlled_process)
    rendered = asyncio.run(run_posttool_hook(
        execution, completed, permissions=Permissions("default", tmp_path),
        hooks=hooks, report=report, bus=bus,
    ))
    assert rendered == ToolResult(
        real_result.content + "\n\n<system-reminder>\nPostToolUse Hook 反馈：\n"
        "需要复核\n\n请核对产物\n</system-reminder>",
        real_result.is_error,
    )
    assert observed == ["reported", ev.HookBlocked("PostToolUse", "需要复核")]
    assert execution.get_tool_result(completed.invocation_id) == real_result


def test_runtime_hook_cancellation_keeps_pending_and_saved_tool_result(completed_call, monkeypatch, tmp_path):
    execution, completed, real_result = completed_call
    registration = HookRegistration("PostToolUse", "Read", "fixture", 1.0, False, "fixture")
    hooks = HookEngine([registration], "session", tmp_path / "session.jsonl", tmp_path)
    observed = []
    bus = ev.EventBus()
    bus.subscribe(observed.append)

    async def scenario():
        entered = asyncio.Event()
        stopped = asyncio.Event()

        async def controlled_process(item, payload):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        monkeypatch.setattr(hooks, "_run_one", controlled_process)
        waiting = asyncio.create_task(run_posttool_hook(
            execution, completed, permissions=Permissions("default", tmp_path),
            hooks=hooks, report=lambda *_: observed.append("reported"), bus=bus,
        ))
        await asyncio.wait_for(entered.wait(), timeout=5)
        waiting.cancel("受控取消")
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert stopped.is_set()

    asyncio.run(scenario())
    reopened = ExecutionStore(Database(execution.database.path))
    pending = reopened.get_posttool_run(completed.invocation_id).as_dict()
    assert pending["outcome"] is None and pending["completed_at"] is None
    assert reopened.get_invocation(completed.invocation_id) == completed
    assert reopened.get_tool_result(completed.invocation_id) == real_result
    assert observed == []
    events = [item.event_type for item in EventStore(execution.database).read_events(completed.task_id)
              if item.event_type.startswith("tool_posttool_")]
    assert events == ["tool_posttool_started"]
