"""V2-03 显式受管理轮次：模型结果配对及后置等待中的取消。"""

import asyncio
from copy import deepcopy
import json
from datetime import UTC, datetime

import pytest

from mo_harness.config import ModelSpec, Settings
from mo_harness.core import events as ev
from mo_harness.runtime import loop
from mo_harness.runtime.recovery import RecoveryRequired
from mo_harness.security.hooks import HookRegistration
from mo_harness.storage import transcript as transcript_module
from mo_harness.storage.database import Database
from mo_harness.storage.event_store import EventStore
from mo_harness.storage.execution_store import ExecutionStore
from mo_harness.storage.task_store import TaskStore
from mo_harness.tasks.models import InvocationStatus, SessionRecord
from mo_harness.tools.base import Tool, ToolResult


class ControlledRead(Tool):
    name = "Read"
    description = "返回受控正文，不读取真实文件"
    read_only = True
    input_schema = {"type": "object", "required": ["file_path"],
                    "properties": {"file_path": {"type": "string"}}}


class CallsThenAnswer:
    def __init__(self, paths):
        self.paths = paths
        self.requests = []

    async def stream(self, spec, system, messages, tools):
        # 保留真实 _stream／StreamAssembler，只替换网络提供商。
        self.requests.append(deepcopy(messages))
        if len(self.requests) == 1:
            delta = {"tool_calls": [
                {"index": index, "id": f"call-{index}", "function": {
                    "name": "Read", "arguments": json.dumps({"file_path": path}),
                }} for index, path in enumerate(self.paths)
            ]}
        else:
            delta = {"content": "受控轮次完成"}
        yield {"choices": [{"delta": delta}],
               "usage": {"prompt_tokens": 20, "completion_tokens": 5}}


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "config_dir", lambda: tmp_path / "config")
    monkeypatch.setattr(loop, "workspace_root", lambda: tmp_path)
    monkeypatch.setattr(transcript_module, "project_slug", lambda _: "fixture")
    session = loop.Session(
        cwd=tmp_path, model=ModelSpec("fixture", "https://invalid.local", "MO_FIXTURE_KEY"),
        provider=object(), settings=Settings(sandbox="off", hooks_may_approve=True),
        tools={"Read": ControlledRead()}, skills={}, commands={}, agents={},
        hook_settings=[], sessions_dir=tmp_path / "transcripts", system_prompt="受控轮次联调",
    )
    database = Database(tmp_path / "managed.sqlite3")
    database.initialize()
    tasks = TaskStore(database)
    now = datetime(2026, 11, 9, tzinfo=UTC)
    tasks.create_session(SessionRecord(
        session_id=session.transcript.session_id,
        requested_cwd=str(session.requested_cwd), cwd=str(session.cwd),
        transcript_path=str(session.transcript.path), config_version="fixture",
        created_at=now, updated_at=now,
    ))
    task = tasks.submit_task(session.transcript.session_id, "核对受管理轮次入口").task
    execution = ExecutionStore(database)
    execution.register_attempt(task.task_id, attempt_id="attempt")
    session.hooks.registrations = [
        HookRegistration(event, "Read", "fixture", 1.0, False, "fixture")
        for event in ("PreToolUse", "PostToolUse")
    ]
    return session, execution, task


def assistant_entry(session):
    entries = [json.loads(line) for line in session.transcript.path.read_text(encoding="utf-8").splitlines()]
    return next(item for item in entries if item.get("type") == "assistant"
                and any(block.get("type") == "tool_use" for block in item["message"]["content"]))


def test_send_runs_ordered_calls_persists_denial_and_returns_paired_results_to_model(prepared, monkeypatch):
    session, execution, task = prepared
    provider = CallsThenAnswer(["a.txt", "deny.txt", "b.txt"])
    session.provider = provider
    order = []

    async def hook_process(registration, payload):
        path = payload["tool_input"]["file_path"]
        order.append((registration.event, path))
        if registration.event == "PreToolUse":
            target = ".ssh/fixture-key" if path == "deny.txt" else f"final-{path}"
            return registration, 0, json.dumps({"hookSpecificOutput": {
                "updatedInput": {"file_path": target}, "permissionDecision": "allow",
            }}), ""
        return registration, 0, json.dumps({"hookSpecificOutput": {
            "additionalContext": "后置反馈",
        }}, ensure_ascii=False), ""

    async def tool_run(values, context):
        path = values["file_path"]
        order.append(("tool", path))
        assert path != ".ssh/fixture-key"
        entry = assistant_entry(session)
        reopened = ExecutionStore(Database(execution.database.path))
        invocation = reopened.get_message_invocation(
            session.transcript.session_id, entry["uuid"], ev.active_tool_call.get(),
        )
        assert invocation.status == InvocationStatus.RUNNING
        assert invocation.final_input.as_dict() == values and context is session.tool_ctx
        return ToolResult(f"真实正文:{path}")

    monkeypatch.setattr(session.hooks, "_run_one", hook_process)
    monkeypatch.setattr(session.tools["Read"], "run", tool_run)

    async def scenario():
        await session.start()
        try:
            return await session.send("执行受控轮次", execution=execution, task_id=task.task_id, attempt_id="attempt")
        finally:
            await session.close()

    ended = asyncio.run(scenario())
    assert ended.reason == "done" and ended.text == "受控轮次完成"
    assert order == [
        ("PreToolUse", "a.txt"), ("tool", "final-a.txt"), ("PostToolUse", "final-a.txt"),
        ("PreToolUse", "deny.txt"),
        ("PreToolUse", "b.txt"), ("tool", "final-b.txt"), ("PostToolUse", "final-b.txt"),
    ]
    assert len(provider.requests) == 2
    paired = provider.requests[1][-1].blocks()
    assert [item["tool_use_id"] for item in paired] == ["call-0", "call-1", "call-2"]
    assert [item.get("is_error", False) for item in paired] == [False, True, False]
    assert "真实正文:final-a.txt" in paired[0]["content"] and "后置反馈" in paired[0]["content"]
    entry = assistant_entry(session)
    records = [execution.get_message_invocation(session.transcript.session_id, entry["uuid"], f"call-{i}")
               for i in range(3)]
    assert [item.status for item in records] == [
        InvocationStatus.SUCCEEDED, InvocationStatus.DENIED, InvocationStatus.SUCCEEDED,
    ]
    assert execution.get_tool_result(records[0].invocation_id) == ToolResult("真实正文:final-a.txt")
    assert execution.get_tool_result(records[1].invocation_id) is None
    assert execution.get_posttool_run(records[1].invocation_id) is None
    events = EventStore(execution.database).read_events(task.task_id)
    rejected, = [item for item in events if item.event_type == "tool_rejected"]
    assert rejected.payload.as_dict()["stage"] == "policy" and rejected.attempt_id == "attempt"
    initial = [item for item in events if item.event_type == "tool_policy_checked"
               and item.payload.as_dict()["source"] == "initial"]
    assert {item.payload.as_dict()["input_hash"] for item in initial} == {item.input_hash for item in records}
    with execution.database.read() as connection:
        links = connection.execute("SELECT tool_use_id, call_index FROM tool_message_links ORDER BY call_index").fetchall()
    assert [tuple(row) for row in links] == [("call-0", 0), ("call-1", 1), ("call-2", 2)]
    assert session._turn_task is None


def test_send_cancel_during_posttool_preserves_real_result_and_stops_remaining_calls(prepared, monkeypatch):
    session, execution, task = prepared
    provider = CallsThenAnswer(["first.txt", "remaining.txt"])
    session.provider = provider
    observed = []
    session.bus.subscribe(observed.append)
    executed = []

    async def tool_run(values, context):
        executed.append(values["file_path"])
        return ToolResult("已确认的第一项结果")

    monkeypatch.setattr(session.tools["Read"], "run", tool_run)

    async def scenario():
        entered = asyncio.Event()
        stopped = asyncio.Event()

        async def hook_process(registration, payload):
            if registration.event == "PreToolUse":
                return registration, 0, "", ""
            entry = assistant_entry(session)
            invocation = execution.get_message_invocation(session.transcript.session_id, entry["uuid"], "call-0")
            assert execution.get_tool_result(invocation.invocation_id) == ToolResult("已确认的第一项结果")
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        monkeypatch.setattr(session.hooks, "_run_one", hook_process)
        await session.start()
        waiting = asyncio.create_task(session.send(
            "取消受控轮次", execution=execution, task_id=task.task_id, attempt_id="attempt",
        ))
        try:
            await asyncio.wait_for(entered.wait(), timeout=5)
            assert session.cancel() is True
            ended = await waiting
            assert ended.reason == "cancelled" and stopped.is_set()
        finally:
            await session.close()
            await asyncio.gather(waiting, return_exceptions=True)

    asyncio.run(scenario())
    assert executed == ["first.txt"] and len(provider.requests) == 1
    assert [item.tool_use_id for item in observed if isinstance(item, ev.ToolStarted)] == ["call-0"]
    paired = session.messages[-1].blocks()
    assert [item["tool_use_id"] for item in paired] == ["call-0", "call-1"]
    assert "已确认的第一项结果" in paired[0]["content"] and not paired[0].get("is_error", False)
    assert "尚无确认返回" in paired[0]["content"]
    assert paired[1]["is_error"] is True and "尚未运行" in paired[1]["content"]
    entry = assistant_entry(session)
    reopened = ExecutionStore(Database(execution.database.path))
    invocation = reopened.get_message_invocation(session.transcript.session_id, entry["uuid"], "call-0")
    assert invocation.status == InvocationStatus.SUCCEEDED
    assert reopened.get_tool_result(invocation.invocation_id) == ToolResult("已确认的第一项结果")
    assert reopened.get_posttool_run(invocation.invocation_id).as_dict()["outcome"] is None
    assert reopened.get_message_invocation(session.transcript.session_id, entry["uuid"], "call-1") is None
    assert session._turn_task is None
    # 已有取消配对说明不能让恢复跳过未确认的后置调用。
    transcript_before = session.transcript.path.read_bytes()
    with pytest.raises(RecoveryRequired) as caught:
        loop.Session(
            cwd=session.requested_cwd, model=session.model, provider=provider,
            settings=session.settings, tools=session.tools,
            skills={}, commands={}, agents={}, hook_settings=[],
            sessions_dir=session._sessions_dir, resume_from=session.transcript.path,
            resume_execution=reopened, resume_session_id=session.transcript.session_id,
        )
    recovered = caught.value.messages[-1].blocks()
    assert "已确认的第一项结果" in recovered[0]["content"]
    assert not recovered[0].get("is_error", False)
    assert any(invocation.invocation_id in issue and "后置 Hook" in issue
               for issue in caught.value.issues)
    assert session.transcript.path.read_bytes() == transcript_before
    assert executed == ["first.txt"] and len(provider.requests) == 1
