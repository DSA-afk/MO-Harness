"""V2-02 第一批：不可变快照、记录约束与调用结果身份，不涉及数据库或模型。"""

from __future__ import annotations

from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta, timezone
import hashlib

import pytest

from mo_harness.tasks.models import (
    ContractError,
    InvocationStatus,
    JsonObject,
    SessionRecord,
    StepStatus,
    TaskEvent,
    TaskState,
    TaskStep,
    ToolInvocation,
)


@pytest.fixture
def records():
    stamp = datetime(2026, 11, 4, 8, tzinfo=UTC)
    return {
        "session": SessionRecord(
            session_id="session", requested_cwd="D:/selected-entry", cwd="D:/actual",
            transcript_path="D:/fixture/transcript.jsonl", config_version="config-1",
            created_at=stamp, updated_at=stamp,
        ),
        "task": TaskState(
            task_id="task", session_id="session", root_task_id="task", goal="验证契约",
            created_at=stamp, updated_at=stamp, plan="保留已提交计划",
            budget=JsonObject('{"request_limit":10,"requests_used":3}'),
        ),
        "step": TaskStep(
            step_id="step", task_id="task", description="检查当前模块",
            depends_on=("previous",), evidence_refs=("evidence-1",),
        ),
        "invocation": ToolInvocation(
            invocation_id="invocation", logical_operation_id="operation", task_id="task",
            attempt_id="attempt", tool_name="Read",
        ),
        "event": TaskEvent(
            event_id="event", task_id="task", seq=4, occurred_at=stamp,
            event_type="fixture_event", payload=JsonObject('{"text":"中文"}'),
        ),
    }


def test_records_keep_distinct_identities_versions_and_saved_values(records):
    session, task, step, invocation, event = (records[name] for name in records)
    assert session.requested_cwd != session.cwd
    assert task.root_task_id == task.task_id and task.parent_task_id is None
    assert task.plan == "保留已提交计划"
    assert task.budget.as_dict() == {"request_limit": 10, "requests_used": 3}
    assert task.version == task.schema_version == 1 and event.seq == 4
    assert step.depends_on == ("previous",) and step.evidence_refs == ("evidence-1",)
    assert invocation.logical_operation_id != invocation.invocation_id
    assert invocation.final_input is invocation.input_hash is invocation.result_ref is None


def test_json_snapshot_hash_is_stable_and_returned_objects_are_independent():
    first = JsonObject('{"z":[{"v":"中文"}], "a":true}')
    second = JsonObject('{"a":true,"z":[{"v":"中文"}]}')
    expected = '{"a":true,"z":[{"v":"中文"}]}'
    assert first.text == second.text == expected
    assert first.sha256 == second.sha256 == hashlib.sha256(expected.encode("utf-8")).hexdigest()
    exported = first.as_dict()
    exported["z"][0]["v"] = "修改副本"
    assert first.as_dict()["z"][0]["v"] == "中文"
    assert JsonObject('{"x":true}').sha256 != JsonObject('{"x":1}').sha256
    with pytest.raises(FrozenInstanceError):
        first.text = "{}"


@pytest.mark.parametrize("text", [
    "[]", '"scalar"', "null", "{broken",
    '{"a":1,"a":2}', '{"nested":{"a":1,"a":2}}',
    '{"value":NaN}', '{"value":Infinity}', '{"value":1e999}',
    '{"text":"\\ud800"}',
])
def test_invalid_json_never_becomes_a_snapshot(text):
    with pytest.raises(ContractError):
        JsonObject(text)


def test_snapshot_does_not_silently_accept_a_mutable_dictionary():
    with pytest.raises(ContractError):
        JsonObject({"x": 1})


@pytest.mark.parametrize("name,status", [
    ("session", "active"), ("task", StepStatus.RUNNING),
    ("step", "invented"), ("invocation", InvocationStatus.RUNNING.value),
])
def test_records_reject_raw_or_wrong_family_statuses(records, name, status):
    with pytest.raises(ContractError):
        replace(records[name], status=status)


@pytest.mark.parametrize("name,changes", [
    ("task", {"version": True}), ("step", {"version": 0}),
    ("event", {"seq": 0}), ("session", {"message_seq": True}),
    ("task", {"schema_version": 2}), ("event", {"schema_version": True}),
])
def test_counters_and_format_versions_keep_their_own_constraints(records, name, changes):
    with pytest.raises(ContractError):
        replace(records[name], **changes)


@pytest.mark.parametrize("stamp", [
    datetime(2026, 11, 4),
    datetime(2026, 11, 4, tzinfo=timezone(timedelta(hours=8))),
])
def test_event_time_requires_explicit_utc(records, stamp):
    with pytest.raises(ContractError):
        replace(records["event"], occurred_at=stamp)


@pytest.mark.parametrize("changes", [
    {"root_task_id": "different-root"}, {"parent_task_id": "task"},
])
def test_task_rejects_locally_contradictory_ancestry(records, changes):
    with pytest.raises(ContractError):
        replace(records["task"], **changes)


@pytest.mark.parametrize("depends_on", [("step",), ("a", "a"), ["a"]])
def test_step_dependencies_cannot_be_self_duplicate_or_mutable(records, depends_on):
    with pytest.raises(ContractError):
        replace(records["step"], depends_on=depends_on)


def test_source_message_position_requires_parent_session(records):
    with pytest.raises(ContractError):
        replace(records["session"], source_message_seq=1)
    restored = replace(records["session"], parent_session_id="parent", source_message_seq=7)
    assert restored.parent_session_id == "parent" and restored.source_message_seq == 7


@pytest.mark.parametrize("case", [
    "input-only", "hash-only", "wrong-hash", "mutable-input", "running-without-input",
    "success-without-result", "failure-without-result",
])
def test_invocation_rejects_unpaired_input_or_unrecorded_result(records, case):
    value = JsonObject('{"file_path":"fixture.txt"}')
    changes = {
        "input-only": {"final_input": value},
        "hash-only": {"input_hash": value.sha256},
        "wrong-hash": {"final_input": value, "input_hash": "0" * 64},
        "mutable-input": {"final_input": {"x": 1}, "input_hash": value.sha256},
        "running-without-input": {"status": InvocationStatus.RUNNING},
        "success-without-result": {
            "status": InvocationStatus.SUCCEEDED, "final_input": value, "input_hash": value.sha256,
        },
        "failure-without-result": {"status": InvocationStatus.FAILED},
    }[case]
    with pytest.raises(ContractError):
        replace(records["invocation"], **changes)


def test_invocation_can_keep_verified_failure_or_unknown_without_inventing_success(records):
    proposal = records["invocation"]
    failed = replace(proposal, status=InvocationStatus.FAILED, result_ref="schema-error-record")
    unknown = replace(proposal, status=InvocationStatus.UNKNOWN)
    value = JsonObject('{"file_path":"fixture.txt"}')
    succeeded = replace(
        proposal, status=InvocationStatus.SUCCEEDED, final_input=value,
        input_hash=value.sha256, result_ref="saved-result",
    )
    assert failed.final_input is None  # 执行前失败不伪造最终输入。
    assert unknown.result_ref is None and unknown.status is not InvocationStatus.CANCELLED
    assert succeeded.result_ref == "saved-result"
    with pytest.raises(FrozenInstanceError):
        records["task"].status = "succeeded"
