"""V2-03 实际 await 接缝：受控工具正常返回与执行中取消。"""

import asyncio
from datetime import UTC, datetime

import pytest

from mo_harness.core import events as ev
from mo_harness.runtime.executor import run_tool_call
from mo_harness.security.hooks import HookOutcome
from mo_harness.security.permissions import Permissions
from mo_harness.security.sandbox import Sandbox
from mo_harness.storage.database import Database
from mo_harness.storage.event_store import EventStore
from mo_harness.storage.execution_store import ExecutionStore
from mo_harness.storage.task_store import TaskStore
from mo_harness.tasks.models import InvocationStatus, JsonObject, SessionRecord, ToolInvocation
from mo_harness.tools.base import Tool, ToolContext, ToolResult


@pytest.fixture
def prepared(tmp_path):
    database = Database(tmp_path / "run-tool-call.sqlite3")
    database.initialize()
    tasks = TaskStore(database)
    now = datetime(2026, 11, 8, tzinfo=UTC)
    tasks.create_session(SessionRecord(
        session_id="session", requested_cwd=str(tmp_path), cwd=str(tmp_path),
        transcript_path=str(tmp_path / "session.jsonl"), config_version="fixture",
        created_at=now, updated_at=now,
    ))
    task = tasks.submit_task("session", "核对实际 await 工具边界").task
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
    context = ToolContext(tmp_path, tmp_path / "scratch", Sandbox("off", [tmp_path]))
    return execution, saved, Permissions("default", tmp_path), context


class ControlledTool(Tool):
    name = "Read"
    read_only = True
    input_schema = {
        "type": "object", "properties": {"file_path": {"type": "string"}},
        "required": ["file_path"],
    }


def test_tool_sees_committed_running_then_result_is_saved_and_context_restored(prepared):
    execution, saved, permissions, context = prepared
    calls = []

    class ReturningTool(ControlledTool):
        async def run(self, values, ctx):
            calls.append(dict(values))
            assert ev.active_tool_call.get() == "model-call"
            assert ctx is context
            assert execution.get_invocation(saved.invocation_id).status == InvocationStatus.RUNNING
            assert values == saved.final_input.as_dict()
            # 工具修改收到的字典，不得改变持久输入；主动让出一次调度。
            values["file_path"] = "tool-local-change.txt"
            await asyncio.sleep(0)
            return ToolResult("受控工具实际返回", False)

    async def scenario():
        scope = ev.active_tool_call.set("outer-call")
        try:
            completed, result = await run_tool_call(
                execution, saved.invocation_id, expected_version=saved.version,
                permissions=permissions, tool=ReturningTool(), tool_ctx=context,
                tool_use_id="model-call", pre=HookOutcome(), hooks_may_approve=False,
            )
            assert ev.active_tool_call.get() == "outer-call"
            return completed, result
        finally:
            ev.active_tool_call.reset(scope)

    completed, result = asyncio.run(scenario())
    assert calls == [saved.final_input.as_dict()]
    assert result == ToolResult("受控工具实际返回", False)
    assert completed.status == InvocationStatus.SUCCEEDED
    assert completed.version == saved.version + 3
    assert completed.final_input == saved.final_input
    reopened = ExecutionStore(Database(execution.database.path))
    assert reopened.get_invocation(saved.invocation_id) == completed
    assert reopened.get_tool_result(saved.invocation_id) == result


def test_cancelled_tool_restores_context_and_leaves_running_without_result(prepared):
    execution, saved, permissions, context = prepared
    calls = []
    restored = []

    async def scenario():
        entered = asyncio.Event()

        class WaitingTool(ControlledTool):
            async def run(self, values, ctx):
                calls.append(ev.active_tool_call.get())
                assert execution.get_invocation(saved.invocation_id).status == InvocationStatus.RUNNING
                entered.set()
                await asyncio.Future()

        async def invoke():
            try:
                await run_tool_call(
                    execution, saved.invocation_id, expected_version=saved.version,
                    permissions=permissions, tool=WaitingTool(), tool_ctx=context,
                    tool_use_id="model-call", pre=HookOutcome(), hooks_may_approve=False,
                )
            finally:
                # 从同一个执行任务检查恢复，不能仅依赖父任务上下文隔离。
                restored.append(ev.active_tool_call.get())

        scope = ev.active_tool_call.set("outer-call")
        try:
            waiting = asyncio.create_task(invoke())
            try:
                await asyncio.wait_for(entered.wait(), timeout=2)
            finally:
                waiting.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await waiting
        finally:
            ev.active_tool_call.reset(scope)

    asyncio.run(scenario())
    assert calls == ["model-call"] and restored == ["outer-call"]
    reopened = ExecutionStore(Database(execution.database.path))
    current = reopened.get_invocation(saved.invocation_id)
    assert current.status == InvocationStatus.RUNNING
    assert current.version == saved.version + 2
    assert current.final_input == saved.final_input
    assert reopened.get_tool_result(saved.invocation_id) is None
    assert not any(item.event_type == "tool_result_saved"
                   for item in EventStore(execution.database).read_events(saved.task_id))
