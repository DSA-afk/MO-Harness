"""V2-03 策略接缝：真实权限对象、持久输入及必要故障边界。"""

from datetime import UTC, datetime
import json
import sqlite3

import pytest

from mo_harness.runtime.executor import check_tool_permission, merge_pretool_permission
from mo_harness.security.hooks import HookOutcome
from mo_harness.security.permissions import Decision, Permissions
from mo_harness.storage.database import Database
from mo_harness.storage.event_store import EventStore
from mo_harness.storage.execution_store import ExecutionStore, ExecutionStoreError
from mo_harness.storage.task_store import TaskStore, VersionConflict
from mo_harness.tasks.models import InvocationStatus, JsonObject, SessionRecord, ToolInvocation
from mo_harness.tools.files import Read, Write


@pytest.fixture
def prepared(tmp_path):
    database = Database(tmp_path / "policy.sqlite3")
    database.initialize()
    tasks = TaskStore(database)
    now = datetime(2026, 11, 6, tzinfo=UTC)
    tasks.create_session(SessionRecord(
        session_id="session", requested_cwd=str(tmp_path), cwd=str(tmp_path),
        transcript_path=str(tmp_path / "session.jsonl"), config_version="fixture",
        created_at=now, updated_at=now,
    ))
    task = tasks.submit_task("session", "验证策略观察").task
    execution = ExecutionStore(database)
    execution.register_attempt(task.task_id, attempt_id="attempt")
    invocation = ToolInvocation(
        invocation_id="invocation", logical_operation_id="operation",
        task_id=task.task_id, attempt_id="attempt", tool_name="Read",
    )
    execution.record_intent(invocation, proposed_input=JsonObject('{"file_path":"original.txt"}'))
    return database, execution, invocation, Permissions("default", tmp_path)


def save_target(execution, target):
    # JsonObject 的构造参数必须是 JSON 文本，不能直接传入字典。
    return execution.save_final_input(
        "invocation", expected_version=1,
        final_input=JsonObject(json.dumps({"file_path": str(target)}, ensure_ascii=False)),
    )


def policy_events(database, invocation):
    return tuple(event for event in EventStore(database).read_events(invocation.task_id)
                 if event.event_type == "tool_policy_checked")


@pytest.mark.parametrize("case,verdict", [("inside", "allow"), ("outside", "ask"), ("credential", "deny")])
def test_policy_uses_saved_final_input_and_records_real_decision(prepared, tmp_path, case, verdict):
    database, execution, invocation, permissions = prepared
    # 初始参数一直是项目内 original.txt，最终参数分别覆盖三条实际权限路径。
    target = {"inside": tmp_path / "example.txt", "outside": tmp_path.parent / "outside.txt",
              "credential": tmp_path / ".ssh" / "fixture-key"}[case]
    saved = save_target(execution, target)
    decision = check_tool_permission(
        execution, "invocation", expected_version=2, permissions=permissions, tool=Read(),
    )
    assert decision.verdict == verdict
    observed = policy_events(database, invocation)
    assert len(observed) == 1
    assert observed[0].attempt_id == "attempt"
    assert observed[0].payload.as_dict() == {
        "invocation_id": "invocation", "invocation_version": 2,
        "input_hash": saved.input_hash, "permission_mode": "default",
        "verdict": verdict, "reason": decision.reason,
        "source": "unspecified",
    }
    assert execution.get_invocation("invocation") == saved
    assert saved.status == InvocationStatus.PROPOSED


def test_policy_input_change_during_calculation_rejects_stale_record(prepared, monkeypatch):
    database, execution, invocation, permissions = prepared
    save_target(execution, "original.txt")
    actual_decide = permissions.decide

    def decide_then_change_input(name, values, read_only):
        result = actual_decide(name, values, read_only)
        # 从实际策略计算期间走真实存储入口，模拟另一个提交更新了最终输入。
        execution.save_final_input(
            "invocation", expected_version=2,
            final_input=JsonObject('{"file_path":"changed.txt"}'),
        )
        return result

    monkeypatch.setattr(permissions, "decide", decide_then_change_input)
    with pytest.raises(VersionConflict):
        check_tool_permission(execution, "invocation", expected_version=2, permissions=permissions, tool=Read())
    assert execution.get_invocation("invocation").version == 3
    assert policy_events(database, invocation) == ()


def test_policy_mode_change_rejects_old_result_and_next_call_rechecks(prepared, tmp_path, monkeypatch):
    database, execution, invocation, permissions = prepared
    saved = save_target(execution, tmp_path.parent / "outside.txt")
    actual_decide = permissions.decide

    def decide_then_change_mode(name, values, read_only):
        result = actual_decide(name, values, read_only)
        assert result.verdict == "ask"
        permissions.set_mode("bypassPermissions")
        return result

    with monkeypatch.context() as changed:
        changed.setattr(permissions, "decide", decide_then_change_mode)
        with pytest.raises(ExecutionStoreError, match="权限模式"):
            check_tool_permission(execution, "invocation", expected_version=2, permissions=permissions, tool=Read())
    assert policy_events(database, invocation) == ()
    result = check_tool_permission(execution, "invocation", expected_version=2, permissions=permissions, tool=Read())
    assert result.verdict == "allow"
    assert policy_events(database, invocation)[0].payload.as_dict()["permission_mode"] == "bypassPermissions"
    assert execution.get_invocation("invocation") == saved


@pytest.mark.parametrize("wrong", ["project", "tool"])
def test_policy_rejects_mismatched_project_or_tool(prepared, tmp_path, wrong):
    database, execution, invocation, permissions = prepared
    saved = save_target(execution, "original.txt")
    tool = Read()
    if wrong == "project":
        permissions = Permissions("bypassPermissions", tmp_path / "other-project")
    else:
        tool = Write()
    with pytest.raises(ExecutionStoreError):
        check_tool_permission(execution, "invocation", expected_version=2, permissions=permissions, tool=tool)
    assert policy_events(database, invocation) == ()
    assert execution.get_invocation("invocation") == saved


def test_policy_outbox_failure_propagates_and_does_not_leave_partial_event(prepared):
    database, execution, invocation, permissions = prepared
    saved = save_target(execution, "original.txt")
    before = EventStore(database).read_events(invocation.task_id)
    with database.transaction() as connection:
        connection.execute(
            "CREATE TRIGGER fixture_failure BEFORE INSERT ON outbox "
            "BEGIN SELECT RAISE(ABORT, 'fixture_failure'); END"
        )
    # 即使真实策略给出 allow，审计事务失败也不能向调用方返回这个结果。
    with pytest.raises(sqlite3.IntegrityError, match="fixture_failure"):
        check_tool_permission(execution, "invocation", expected_version=2, permissions=permissions, tool=Read())
    assert EventStore(database).read_events(invocation.task_id) == before
    assert execution.get_invocation("invocation") == saved
    with database.transaction() as connection:
        connection.execute("DROP TRIGGER fixture_failure")
    assert check_tool_permission(
        execution, "invocation", expected_version=2, permissions=permissions, tool=Read(),
    ).verdict == "allow"
    assert len(policy_events(database, invocation)) == 1


@pytest.mark.parametrize("policy,pre,expected", [
    (Decision("deny", "强制拒绝"), HookOutcome(permission="allow"), Decision("deny", "强制拒绝")),
    (Decision("allow"), HookOutcome(permission="deny", permission_reason="Hook 拒绝"), Decision("deny", "Hook 拒绝")),
    (Decision("allow"), HookOutcome(blocked=True, reasons=["阻断原因"], permission_reason="其他原因"), Decision("deny", "阻断原因")),
])
def test_merge_pretool_deny_precedence_preserves_original(policy, pre, expected):
    before = Decision(policy.verdict, policy.reason)
    result = merge_pretool_permission(policy, pre, hooks_may_approve=True)
    assert result == expected
    assert result is not policy and policy == before


@pytest.mark.parametrize("enabled,expected", [(False, "ask"), (True, "allow")])
def test_merge_pretool_hook_allow_requires_existing_switch(enabled, expected):
    policy = Decision("ask", "原始策略要求审批")
    result = merge_pretool_permission(policy, HookOutcome(permission="allow"), hooks_may_approve=enabled)
    assert result == Decision(expected, "原始策略要求审批")
    assert policy == Decision("ask", "原始策略要求审批") and result is not policy


def test_merge_pretool_hook_ask_tightens_policy_allow():
    policy = Decision("allow", "原始策略允许")
    result = merge_pretool_permission(
        policy, HookOutcome(permission="ask", permission_reason="Hook 要求人工核对"),
        hooks_may_approve=True,
    )
    assert result == Decision("ask", "Hook 要求人工核对")
    assert policy == Decision("allow", "原始策略允许") and result is not policy
