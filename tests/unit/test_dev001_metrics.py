import json
import sqlite3
from contextlib import closing

from mo_harness.evaluation.dev001_metrics import assess_dev001_tools, build_dev001_metrics
from mo_harness.tasks.execution_report import build_report


def _event(seq, kind, payload, seconds):
    return {"task_id": "root", "attempt_id": "try1", "event_id": str(seq), "event_type": kind,
            "seq": seq, "occurred_at": f"2026-12-01T00:00:{seconds:02}+00:00", "payload": payload}


def test_report_identifies_request_cap_after_successful_provider_attempt():
    tasks = [{"task_id": "root", "parent_task_id": None, "status": "failed", "config_version": "v1"}]
    events = [
        _event(1, "task_submitted", {}, 1),
        _event(2, "background_worker_claimed", {}, 3),
        _event(3, "background_model_request", {
            "phase": "finished", "attempt_id": "model-attempt", "model": "dev", "status": "completed",
            "request_id": "request", "finish_reasons": ["tool_calls"],
        }, 7),
        _event(4, "background_execution_stopped", {
            "reason": "error", "text": "本轮结束：已请求模型 12 次，仍未生成最终结果",
        }, 8),
    ]
    report = build_report(tasks, [], [], events)
    assert report["termination"]["code"] == "request_limit"
    assert report["termination"]["evidence_event_ids"] == ["4"]
    assert report["model"]["attempt_status_counts"] == {"completed": 1}
    assert report["model"]["logical_requests_observed"] == 1
    metrics = build_dev001_metrics(
        report, requested_at="2026-12-01T00:00:00Z", collected_at="2026-12-01T00:00:10Z",
        scoring_started_at="2026-12-01T00:00:10Z", scoring_finished_at="2026-12-01T00:00:12Z",
        completed_at="2026-12-01T00:00:13Z",
    )
    assert metrics["timing"] == {"queue_seconds": 2, "execution_seconds": 5, "collection_seconds": 2,
                                 "scoring_seconds": 2, "execution_end_to_end_seconds": 10, "end_to_end_seconds": 13}

    # 私有异常正文不进报告，已收尾请求也不能被当作末次失败诊断。
    events[-1]["payload"]["text"] = "secret-token-error"
    report = build_report(tasks, [], [], events)
    assert report["termination"]["code"] == "failed"
    assert "secret-token-error" not in repr(report)


def test_resource_utilization_weights_covered_intervals_by_wall_clock():
    samples = [
        _event(index, "background_resource_sample", {
            "worker_id": "worker", "sample_index": index, "cpu_delta_seconds_known": 0.5,
            "rss_bytes_sum": 1048576, "phase": "periodic", "status": "sampled", "dropped_samples": 0,
            "interval_seconds": interval, "interval_coverage": "continuous_observed_identities",
        }, index) for index, interval in enumerate((1.0, 3.0), start=1)
    ]
    resource = build_report([], [], [], samples)["resources"][0]
    assert resource["cpu_seconds_known"] == 1.0
    assert resource["cpu_percent_known"] == 25.0
    assert resource["cpu_observed_seconds"] == 4.0
    assert resource["cpu_known_intervals"] == 2


def test_cost_estimate_requires_complete_usage_and_keeps_scoring_separate():
    report = {
        "model": {"attempts": [{"model": "candidate", "prompt_tokens": 100,
                                "completion_tokens": 20, "cached_tokens": 25}]},
        "budget": {"reserved_requests": 1, "settled_requests": 1, "settled_tokens_known": 120,
                   "unsettled_reserved_tokens": 0, "unpaired_usage_records": 0},
    }
    pricing = {"model": "candidate", "revision": "test-1", "source": "test fixture", "currency": "CNY",
               "input_per_million": 2, "cached_input_per_million": 1, "output_per_million": 3}
    score_usage = {"model": "judge", "requests": 1, "prompt_tokens": 100,
                   "completion_tokens": 20, "total_tokens": 120}
    metrics = build_dev001_metrics(report, pricing=pricing, score_usage=score_usage,
                                   score_pricing={**pricing, "model": "judge"})
    assert metrics["cost"]["status"] == "estimated"
    assert metrics["cost"]["amount"] == 0.000235
    assert metrics["cost"]["scope"] == "execution"
    assert metrics["scoring_cost"]["status"] == "unknown"

    report["budget"]["unsettled_reserved_tokens"] = 10
    metrics = build_dev001_metrics(report, pricing=pricing, score_usage={"requests": 0})
    assert metrics["cost"]["status"] == "unknown"
    assert metrics["cost"]["known_subtotal"] == 0.000235
    assert metrics["scoring_cost"] == {"status": "actual", "amount": 0, "reason": "no_scoring_model_requests"}


def test_tool_assessment_distinguishes_relevant_read_from_execution_success(tmp_path):
    source = "src/mo_harness/interfaces/tasks.py"
    calls = [
        {"invocation_id": "read-status", "tool_name": "Read", "status": "succeeded"},
        {"invocation_id": "partial-read", "tool_name": "Read", "status": "succeeded"},
        {"invocation_id": "successful-search", "tool_name": "Grep", "status": "succeeded"},
        {"invocation_id": "blocked-skill", "tool_name": "Skill", "status": "denied"},
    ]
    report = {"tools": {"calls": calls[:], "returned": 3}}
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.execute("CREATE TABLE tool_invocations (invocation_id, task_id, tool_name, final_input_json)")
        connection.executemany("INSERT INTO tool_invocations VALUES (?, 'root', 'Read', ?)", [
            (call_id, json.dumps({"file_path": str(tmp_path / source), "offset": 151, "limit": limit}))
            for call_id, limit in (("read-status", 3), ("partial-read", 1))
        ])
        assess_dev001_tools(connection, "root", tmp_path, report, ["Read", "Glob", "Grep"])

    assert report["tools"]["correctness"] == {"correct": 1, "incorrect": 1, "unknown": 2}
    assert report["tools"]["assessments"][0] == {
        "invocation_id": "read-status", "status": "correct", "reason_code": "read_case_source",
        "source": source, "start_line": 151, "end_line": 153,
    }
    assert not any(str(tmp_path) in str(row) for row in report["tools"]["assessments"])
    assert report["tools"]["returned"] == 3


def test_budget_reservation_links_only_to_one_observed_attempt():
    task = {"task_id": "root", "parent_task_id": None, "status": "paused", "config_version": "v1"}
    model = {"attempt_id": "m1", "request_id": "request-1", "model": "candidate"}
    events = [
        _event(1, "background_model_request", {**model, "phase": "started"}, 1),
        _event(3, "background_request_reserved", {"request_number": 1, "reserved_tokens": 1_000_000}, 3),
        _event(4, "background_request_usage", {"request_number": 1, "tokens": 40}, 4),
        _event(6, "background_model_request", {**model, "phase": "finished", "status": "completed"}, 6),
    ]
    report = build_report([task], [], [], events)
    assert report["model"]["attempts"][0]["request_budget"] == {
        "request_number": 1, "reserved_tokens": 1_000_000, "settled_tokens": 40,
        "reservation_event_id": "3", "settlement_event_id": "4",
    }

    other = {**model, "attempt_id": "m2", "request_id": "request-2"}
    events.extend([
        _event(2, "background_model_request", {**other, "phase": "started"}, 2),
        _event(5, "background_model_request", {**other, "phase": "finished", "status": "completed"}, 5),
    ])
    report = build_report([task], [], [], sorted(events, key=lambda event: event["seq"]))
    assert all("request_budget" not in attempt for attempt in report["model"]["attempts"])
    assert report["budget"]["reservations_without_attempt_link"] == 1


def test_budget_reservation_links_only_to_one_observed_attempt():
    task = {"task_id": "root", "parent_task_id": None, "status": "paused", "config_version": "v1"}
    model = {"attempt_id": "m1", "request_id": "request-1", "model": "candidate"}
    events = [
        _event(1, "background_model_request", {**model, "phase": "started"}, 1),
        _event(3, "background_request_reserved", {"request_number": 1, "reserved_tokens": 1_000_000}, 3),
        _event(4, "background_request_usage", {"request_number": 1, "tokens": 40}, 4),
        _event(6, "background_model_request", {**model, "phase": "finished", "status": "completed"}, 6),
    ]
    report = build_report([task], [], [], events)
    assert report["model"]["attempts"][0]["request_budget"] == {
        "request_number": 1, "reserved_tokens": 1_000_000, "settled_tokens": 40,
        "reservation_event_id": "3", "settlement_event_id": "4",
    }

    other = {**model, "attempt_id": "m2", "request_id": "request-2"}
    events.extend([
        _event(2, "background_model_request", {**other, "phase": "started"}, 2),
        _event(5, "background_model_request", {**other, "phase": "finished", "status": "completed"}, 5),
    ])
    report = build_report([task], [], [], sorted(events, key=lambda event: event["seq"]))
    assert all("request_budget" not in attempt for attempt in report["model"]["attempts"])
    assert report["budget"]["reservations_without_attempt_link"] == 1
