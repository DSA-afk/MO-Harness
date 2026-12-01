import asyncio
from datetime import UTC, datetime, timedelta

from mo_harness.config import ModelSpec, Settings
from mo_harness.core import events
from mo_harness.core.messages import Message, tool_result_block, tool_use_block
from mo_harness.core.streaming import StreamAssembler
from mo_harness.providers.client import ScriptedProvider, chunks_for
from mo_harness.runtime import loop
from mo_harness.tasks.execution_report import build_report


def _event(sequence, kind, seconds, *, task_id="root", execution_id="a", **payload):
    baseline = datetime(2026, 12, 1, tzinfo=UTC)
    return {"event_id": f"{task_id}-{sequence}", "event_type": kind, "task_id": task_id,
            "attempt_id": execution_id, "seq": sequence, "payload": payload,
            "occurred_at": (baseline + timedelta(seconds=seconds)).isoformat()}


def _task(task_id, status, parent=None):
    return {"task_id": task_id, "parent_task_id": parent, "status": status, "config_version": "v1"}


def test_timeline_uses_interval_union_and_keeps_incomplete_boundaries():
    model = {"model": "fixture", "request_id": "request", "attempt_id": "model-attempt"}
    events = [
        _event(1, "task_submitted", 0, execution_id=None),
        _event(2, "background_worker_claimed", 2),
        _event(3, "background_model_request", 2, phase="started", **model),
        _event(4, "background_hook_started", 3, event="PostToolUse", observation_id="hook-a"),
        _event(5, "background_hook_started", 4, event="PostToolUse", observation_id="hook-b"),
        _event(6, "background_hook_returned", 5, event="PostToolUse", observation_id="hook-a"),
        _event(7, "background_waiting_children", 5, child_task_ids=["child"]),
        _event(8, "background_model_request", 6, phase="finished", **model),
        _event(9, "background_child_ready", 8),
        _event(10, "background_review_resumed", 8, execution_id="b"),
        _event(11, "background_stage_started", 8, execution_id="b", stage="mcp_discover", observation_id="discover"),
        _event(12, "background_stage_finished", 9, execution_id="b", stage="mcp_discover", observation_id="discover"),
        _event(13, "tool_running", 8, execution_id="b", invocation_id="mcp-call"),
        _event(14, "tool_result_saved", 9, execution_id="b", invocation_id="mcp-call"),
        _event(15, "background_stage_started", 10, execution_id="b", stage="worker_cleanup", observation_id="cleanup"),
        _event(16, "background_stage_finished", 11, execution_id="b", stage="worker_cleanup", observation_id="cleanup"),
        _event(17, "background_turn_finished", 12, execution_id="b", reason="done"),
    ]
    tool = {"task_id": "root", "execution_attempt_id": "b", "invocation_id": "mcp-call",
            "tool_name": "mcp__fixture__status", "status": "succeeded"}
    report = build_report([_task("root", "paused")], [], [tool], events)["harness_timing"]

    assert report["stages"]["queue"] == {"seconds": 2, "complete": 2, "incomplete": 0}
    assert report["stages"]["hook"] == {"seconds": 2, "complete": 1, "incomplete": 1}
    assert report["stages"]["child_wait"]["seconds"] == 3
    assert report["stages"]["mcp"] == {"seconds": 1, "complete": 2, "incomplete": 0}
    assert report["stages"]["tool"]["seconds"] is None
    assert report["execution"] == {"window_seconds": 10, "covered_seconds": 8,
                                   "overlap_seconds": 4, "unclassified_seconds": 2}


def test_cancel_segments_link_earliest_child_observation_to_root_terminal():
    root = _task("root", "cancelled")
    child = _task("child", "cancelled", "root")
    child_request = {"model": "fixture", "request_id": "child-request", "attempt_id": "child-attempt"}
    events = [
        _event(1, "task_submitted", 0, execution_id=None),
        _event(2, "background_worker_claimed", 2),
        _event(3, "background_cancel_requested", 10, execution_id=None),
        _event(4, "background_cancel_completed", 13),
        _event(1, "background_model_request", 8, task_id="child", phase="started", **child_request),
        _event(2, "background_cancel_observed", 9, task_id="child"),
        _event(3, "background_cancel_observed", 11, task_id="child"),
        _event(4, "background_cancel_observed", 12, task_id="child"),
    ]

    cancel = build_report([root, child], [], [], events, task_id="root")["harness_timing"]["cancel"]
    assert cancel["status"] == "completed"
    assert cancel["request_to_observed_seconds"] == 1
    assert cancel["observed_to_stopped_seconds"] == 2
    assert cancel["request_to_stopped_seconds"] == 3
    assert cancel["evidence_event_ids"] == ["root-3", "child-3", "root-4"]


def test_before_claim_cancel_keeps_worker_segments_unknown():
    events = [
        _event(1, "task_submitted", 0, execution_id=None),
        _event(2, "background_cancel_requested", 1, execution_id=None),
        _event(3, "background_cancel_completed", 2, execution_id=None),
    ]

    timeline = build_report([_task("root", "cancelled")], [], [], events)["harness_timing"]
    cancel = timeline["cancel"]
    assert cancel["status"] == "completed"
    assert cancel["request_to_stopped_seconds"] == 1
    assert cancel["request_to_observed_seconds"] is None
    assert cancel["observed_to_stopped_seconds"] is None
    assert timeline["execution"]["window_seconds"] is None


def test_managed_context_preparation_is_outside_summary_and_main_requests(tmp_path, monkeypatch):
    provider = ScriptedProvider([chunks_for("旧内容摘要"), chunks_for("最终回复")])
    session = loop.Session(tmp_path, ModelSpec("test", "https://test.invalid", "DUMMY",
                                               context_window=10000, soft_budget=2700), provider,
                           settings=Settings(mcp_enabled=False), tools={}, skills={}, commands={}, agents={},
                           hook_settings=[], system_prompt="保留本规则", sessions_dir=tmp_path / "sessions")
    session._add(Message("user", "旧输入" + "a" * 2900))
    session._add(Message("assistant", [tool_use_block("Read", {}, "confirmed")]))
    session._add(Message("user", [tool_result_block("confirmed", "已保存结果")]))
    monkeypatch.setattr(loop, "task_facts", lambda *_: ([], 1, "最新目标"))
    observed = []
    session.bus.subscribe(observed.append)

    asyncio.run(session._stream(StreamAssembler(), execution=object(), task_id="root", prompt="最新目标"))

    trace = []
    for event in observed:
        if isinstance(event, events.HarnessStageUpdated):
            trace.append((event.stage, "finished" if event.finished else "started"))
        elif isinstance(event, events.ModelRequestUpdated) and event.data["phase"] in {"started", "finished"}:
            trace.append((event.data["kind"], event.data["phase"]))
    assert trace == [
        ("context", "started"), ("context", "finished"),
        ("compaction", "started"), ("summary", "started"), ("summary", "finished"), ("compaction", "finished"),
        ("context", "started"), ("context", "finished"),
        ("main", "started"), ("main", "finished"),
    ]
