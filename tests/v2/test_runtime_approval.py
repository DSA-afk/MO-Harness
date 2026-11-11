"""V2-03 审批、授权与运行边界；取消后未知回答保持独立场景。"""

import asyncio
import sqlite3
from datetime import UTC, datetime

import pytest

from mo_harness.runtime.executor import authorize_tool_call, prepare_tool_run, request_tool_approval
from mo_harness.security.hooks import HookEngine, HookOutcome
from mo_harness.security.permissions import Permissions
from mo_harness.storage.database import Database
from mo_harness.storage.event_store import EventStore
from mo_harness.storage.execution_store import ExecutionStore, ExecutionStoreError
from mo_harness.storage.task_store import TaskStore
from mo_harness.tasks.models import InvocationStatus, JsonObject, SessionRecord, ToolInvocation
from mo_harness.tools.files import Write


@pytest.fixture
def prepared(tmp_path):
    database = Database(tmp_path / "runtime-approval.sqlite3")
    database.initialize()
    tasks = TaskStore(database)
    now = datetime(2026, 11, 8, tzinfo=UTC)
    tasks.create_session(SessionRecord(
        session_id="session", requested_cwd=str(tmp_path), cwd=str(tmp_path),
        transcript_path=str(tmp_path / "session.jsonl"), config_version="fixture",
        created_at=now, updated_at=now,
    ))
    task = tasks.submit_task("session", "核对实际审批接缝").task
    execution = ExecutionStore(database)
    execution.register_attempt(task.task_id, attempt_id="attempt")
    execution.record_intent(ToolInvocation(
        invocation_id="invocation", logical_operation_id="operation",
        task_id=task.task_id, attempt_id="attempt", tool_name="Write",
    ), proposed_input=JsonObject())
    saved = execution.save_final_input(
        "invocation", expected_version=1,
        final_input=JsonObject('{"file_path":"target.txt","content":"审批快照"}'),
    )
    hooks = HookEngine([], "session", tmp_path / "session.jsonl", tmp_path)
    return execution, saved, Permissions("default", tmp_path), hooks


def requests(execution):
    # 独立只读连接必须看到提交后的请求，不能仅检查同一连接的未提交写入。
    with execution.database.read() as connection:
        ids = [row[0] for row in connection.execute(
            "SELECT approval_id FROM approval_requests ORDER BY created_at, approval_id"
        )]
    return [execution.get_approval_request(item).as_dict() for item in ids]


def test_human_answer_prepares_running_without_executing_tool(prepared, monkeypatch, tmp_path):
    execution, saved, permissions, hooks = prepared
    report = []

    async def hook_run(event, **fields):
        assert event == "PermissionRequest"
        pending, = requests(execution)
        assert pending["stage"] == "permission_request" and pending["result"] is None
        assert pending["final_input"] == saved.final_input.as_dict()
        assert fields["tool_input"] == saved.final_input.as_dict()
        # 外部 Hook 拿到独立副本，修改它不能改变人工审批的输入。
        fields["tool_input"]["content"] = "Hook 局部变更"
        return HookOutcome()

    class Approver:
        async def ask(self, name, values, reason):
            first, pending = requests(execution)
            assert first["result"]["request_allowed"] is False
            assert pending["stage"] == "human_approval" and pending["result"] is None
            assert name == "Write" and values == saved.final_input.as_dict()
            assert reason == "需要人工审批"
            assert execution.get_invocation(saved.invocation_id) == saved
            return True

    monkeypatch.setattr(hooks, "run", hook_run)
    allowed, approval_ids = asyncio.run(request_tool_approval(
        execution, saved.invocation_id, expected_version=saved.version,
        permissions=permissions, tool=Write(), hooks=hooks, approver=Approver(),
        reason="需要人工审批", report=lambda outcome, event: report.append(event),
    ))
    assert allowed is True and report == ["PermissionRequest"]
    assert execution.get_invocation(saved.invocation_id) == saved
    running = prepare_tool_run(
        execution, saved.invocation_id, expected_version=saved.version,
        permissions=permissions, tool=Write(), pre=HookOutcome(),
        hooks_may_approve=False, approval_ids=approval_ids,
    )
    assert running.status == InvocationStatus.RUNNING
    assert running.version == saved.version + 2
    assert running.final_input == saved.final_input
    assert ExecutionStore(Database(execution.database.path)).get_invocation(saved.invocation_id) == running
    events = EventStore(execution.database).read_events(saved.task_id)
    event, = [item for item in events
              if item.event_type == "tool_authorized"]
    assert event.attempt_id == saved.attempt_id
    assert event.payload.as_dict()["approval_ids"] == list(approval_ids)
    with execution.database.read() as connection:
        assert connection.execute("SELECT count(*) FROM outbox WHERE event_id = ?", (event.event_id,)).fetchone()[0] == 1
        started, = [item for item in events if item.event_type == "tool_running"]
        assert connection.execute("SELECT count(*) FROM outbox WHERE event_id = ?", (started.event_id,)).fetchone()[0] == 1
    assert started.attempt_id == saved.attempt_id
    assert started.payload.as_dict()["authorization_version"] == saved.version + 1
    # 只核对新字段实际透传，不把检查次数或未来合并目标写成断言。
    for observed in events:
        if observed.event_type == "tool_policy_checked":
            assert observed.payload.as_dict()["invocation_id"] == saved.invocation_id
            assert observed.payload.as_dict()["source"] != "unspecified"
    assert not (tmp_path / "target.txt").exists()


def test_cancelled_human_wait_stays_unknown_and_cannot_be_omitted(prepared, monkeypatch):
    execution, saved, permissions, hooks = prepared

    async def hook_run(event, **fields):
        return HookOutcome()

    async def scenario():
        entered = asyncio.Event()

        class Approver:
            async def ask(self, name, values, reason):
                assert requests(execution)[-1]["stage"] == "human_approval"
                entered.set()
                await asyncio.Future()

        waiting = asyncio.create_task(request_tool_approval(
            execution, saved.invocation_id, expected_version=saved.version,
            permissions=permissions, tool=Write(), hooks=hooks, approver=Approver(),
            reason="等待用户", report=lambda outcome, event: None,
        ))
        try:
            await asyncio.wait_for(entered.wait(), timeout=2)
        finally:
            waiting.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiting

    monkeypatch.setattr(hooks, "run", hook_run)
    asyncio.run(scenario())
    reopened = ExecutionStore(Database(execution.database.path))
    first, human = requests(reopened)
    assert human["result"] is None and human["completed_at"] is None
    # 即使当前策略已允许，也不能漏传未知的人工请求来绕过已存在的等待事实。
    permissions.session_allow.add("Write")
    assert permissions.decide("Write", saved.final_input.as_dict(), False).verdict == "allow"
    with pytest.raises(ExecutionStoreError, match="全部请求不一致"):
        authorize_tool_call(
            reopened, saved.invocation_id, expected_version=saved.version,
            permissions=permissions, tool=Write(), pre=HookOutcome(),
            hooks_may_approve=False, approval_ids=(first["approval_id"],),
        )
    assert reopened.get_invocation(saved.invocation_id) == saved
    assert not any(item.event_type == "tool_authorized"
                   for item in EventStore(execution.database).read_events(saved.task_id))


def test_running_outbox_failure_preserves_authorization_and_refuses_resume(prepared, tmp_path):
    execution, saved, permissions, hooks = prepared
    permissions.session_allow.add("Write")
    # 故障只发生在 running 事件对应的 outbox INSERT，前面的授权可正常提交。
    with execution.database.transaction() as connection:
        connection.execute(
            "CREATE TRIGGER running_fixture_failure BEFORE INSERT ON outbox "
            "WHEN EXISTS (SELECT 1 FROM task_events "
            "WHERE event_id = NEW.event_id AND event_type = 'tool_running') "
            "BEGIN SELECT RAISE(ABORT, 'running_fixture_failure'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="running_fixture_failure"):
        prepare_tool_run(
            execution, saved.invocation_id, expected_version=saved.version,
            permissions=permissions, tool=Write(), pre=HookOutcome(),
            hooks_may_approve=False,
        )
    reopened = ExecutionStore(Database(execution.database.path))
    authorized = reopened.get_invocation(saved.invocation_id)
    assert authorized.status == InvocationStatus.AUTHORIZED
    assert authorized.version == saved.version + 1
    events = EventStore(execution.database).read_events(saved.task_id)
    assert any(item.event_type == "tool_authorized" for item in events)
    assert not any(item.event_type == "tool_running" for item in events)
    with execution.database.read() as connection:
        assert connection.execute("SELECT count(*) FROM outbox").fetchone()[0] == len(events)
    with execution.database.transaction() as connection:
        connection.execute("DROP TRIGGER running_fixture_failure")
    # 解除故障后，也不能靠重新读取版本让遗留 authorized 自动续跑。
    with pytest.raises(ExecutionStoreError, match="proposed"):
        prepare_tool_run(
            reopened, saved.invocation_id, expected_version=authorized.version,
            permissions=permissions, tool=Write(), pre=HookOutcome(),
            hooks_may_approve=False,
        )
    assert reopened.get_invocation(saved.invocation_id) == authorized
    assert EventStore(execution.database).read_events(saved.task_id) == events
    assert not (tmp_path / "target.txt").exists()
