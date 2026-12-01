"""从后台任务库的同一只读快照汇总队列、执行槽和投递健康。"""

from __future__ import annotations

import math
import time
from datetime import UTC, datetime, timedelta

from mo_harness.storage.database import Database
from mo_harness.storage.task_store import (
    DELEGATION_RESERVE,
    MAX_PENDING_TASKS,
    TaskQueueFull,
    require_queue_slot,
)
from mo_harness.tasks.execution_report import elapsed_seconds
from mo_harness.tasks.models import TaskStatus

_QUEUE_ENTRY_EVENTS = (
    "task_submitted", "managed_child_queued", "background_resume_queued", "background_child_ready",
)
_SLOT_CAPACITY = 2  # SQLite 槽位约束为 0/1，仅兼容的复核或工作流执行可并发。
_WINDOW_SECONDS = 3600
_BUCKET_SECONDS = 600
_RECOVERY_EVENTS = {
    "background_recovery_required": "required",
    "background_supervisor_recovery_required": "required",
    "background_child_recovery_required": "required",
    "managed_child_recovery_required": "required",
    "background_needs_review": "needs_review",
    "background_supervisor_needs_review": "needs_review",
    "background_child_needs_review": "needs_review",
    "managed_child_needs_review": "needs_review",
    "background_review_closed": "reviewed",
}


def _queue(connection, stamp):
    states = dict.fromkeys((status.value for status in TaskStatus), 0)
    states.update(connection.execute("SELECT status, count(*) FROM tasks GROUP BY status"))

    # 修改计划也会更新 tasks.updated_at；当前排队时间取最近一次实际入队事件。
    marks = ",".join("?" for _ in _QUEUE_ENTRY_EVENTS)
    queued_since = connection.execute(
        "SELECT COALESCE((SELECT e.occurred_at FROM task_events e WHERE e.task_id=t.task_id "
        f"AND e.event_type IN ({marks}) ORDER BY e.seq DESC LIMIT 1), "
        "CASE WHEN t.version=1 THEN t.created_at END) "
        "FROM tasks t WHERE t.status='queued'",
        _QUEUE_ENTRY_EVENTS,
    )
    ages = [age for (started_at,) in queued_since if (age := elapsed_seconds(started_at, stamp)) is not None]
    try:
        # 复用提交条件，包含仍占位的手动暂停任务及子任务预留，避免显示虚假的可接单。
        require_queue_slot(connection)
    except TaskQueueFull:
        accepts_new = False
    else:
        accepts_new = True
    return {
        "depth": states["queued"],
        "oldest_wait_seconds": max(ages, default=None) if len(ages) == states["queued"] else None,
        "age_known": len(ages),
        "states": states,
        "admission_capacity": MAX_PENDING_TASKS - DELEGATION_RESERVE,
        "accepts_new": accepts_new,
    }


def _deadline_delta(value, now):
    return value - now if isinstance(value, (int, float)) and math.isfinite(value) else None


def _slots(connection, now):
    active = connection.execute(
        "SELECT r.slot, r.lease_until, r.deadline, r.uncertain, t.parent_task_id, p.task_id AS paired "
        "FROM background_runs r JOIN tasks t USING(task_id) LEFT JOIN workflow_pairs p USING(task_id) "
        "WHERE r.finished_at IS NULL ORDER BY r.slot",
    )
    layout = []
    for row in active:
        lease = _deadline_delta(row["lease_until"], now)
        deadline = _deadline_delta(row["deadline"], now)
        # 待人工核对的槽继续占位；过期不会自动放行，也不等同仍有存活 Worker。
        uncertain = bool(row["uncertain"])
        expired = not uncertain and lease is not None and lease <= 0
        overdue = not uncertain and deadline is not None and deadline <= 0
        invalid = not uncertain and (lease is None or deadline is None)
        layout.append({
            "slot": row["slot"],
            "role": "child" if row["parent_task_id"] else ("workflow_pair" if row["paired"] else "root"),
            "lease_remaining_seconds": lease,
            "deadline_remaining_seconds": deadline,
            "uncertain": uncertain,
            "lease_expired": expired,
            "deadline_exceeded": overdue,
            "invalid_lease": invalid,
            "status": "blocked" if uncertain or expired or overdue or invalid else "active",
        })
    active_workers = sum(row["status"] == "active" for row in layout)
    return {
        "capacity": _SLOT_CAPACITY,
        "occupied": len(layout),
        "expired_leases": sum(row["lease_expired"] for row in layout),
        "uncertain": sum(row["uncertain"] for row in layout),
        "active_workers": active_workers,
        "blocked": len(layout) - active_workers,
        "deadline_exceeded": sum(row["deadline_exceeded"] for row in layout),
        "invalid_leases": sum(row["invalid_lease"] for row in layout),
        "layout": layout,
    }


def _recovery(connection, now):
    # 时间窗按本次采样时刻滚动；固定桶数避免把原始事件放入概览响应。
    end = int(now.timestamp())
    start = end - _WINDOW_SECONDS
    buckets = [
        {"start_at": datetime.fromtimestamp(boundary, UTC).isoformat(), "required": 0,
         "needs_review": 0, "reviewed": 0, "abnormal_worker_exits": 0}
        for boundary in range(start, end, _BUCKET_SECONDS)
    ]
    marks = ",".join("?" for _ in _RECOVERY_EVENTS)
    rows = connection.execute(
        "WITH observed AS ("
        "SELECT event_type, unixepoch(occurred_at) AS happened, "
        "CASE WHEN event_type='background_supervisor_needs_review' "
        "AND json_extract(payload_json,'$.source')='supervised_launcher_exited' "
        "THEN 1 ELSE 0 END AS abnormal_exit "
        f"FROM task_events WHERE event_type IN ({marks})) "
        "SELECT min((happened - ?) / ?, ?) AS bucket, event_type, count(*) AS count, sum(abnormal_exit) AS exits "
        "FROM observed WHERE happened BETWEEN ? AND ? GROUP BY bucket, event_type",
        (*_RECOVERY_EVENTS, start, _BUCKET_SECONDS, len(buckets) - 1, start, end),
    )
    for row in rows:
        bucket = buckets[row["bucket"]]
        bucket[_RECOVERY_EVENTS[row["event_type"]]] += row["count"]
        bucket["abnormal_worker_exits"] += row["exits"]
    return {
        "window_seconds": _WINDOW_SECONDS,
        "recent_count": sum(row["required"] + row["needs_review"] + row["reviewed"] for row in buckets),
        "required_count": sum(row["required"] for row in buckets),
        "review_count": sum(row["needs_review"] for row in buckets),
        "reviewed_count": sum(row["reviewed"] for row in buckets),
        "abnormal_worker_exit_count": sum(row["abnormal_worker_exits"] for row in buckets),
        "source": "persisted_recovery_events",
        "buckets": buckets,
    }


def _projection(connection, now):
    # 待投递时长和确认时延分别计算。时钟反向或缺时间戳时保留缺失计数。
    stamp = now.isoformat()
    pending_count, failed_count, age_count, oldest = connection.execute(
        "WITH pending AS ("
        "SELECT o.last_error_code,(julianday(?) - julianday(e.occurred_at)) * 86400 AS age "
        "FROM outbox o JOIN task_events e USING(event_id) WHERE o.delivered_at IS NULL) "
        "SELECT count(*),count(last_error_code),count(CASE WHEN age >= 0 THEN 1 END), "
        "max(CASE WHEN age >= 0 THEN round(age, 3) END) FROM pending",
        (stamp,),
    ).fetchone()
    delivered_count, known_count, average, maximum = connection.execute(
        "WITH delivered AS ("
        "SELECT (julianday(o.delivered_at) - julianday(e.occurred_at)) * 86400 AS delay "
        "FROM outbox o JOIN task_events e USING(event_id) WHERE o.delivered_at BETWEEN ? AND ?) "
        "SELECT count(*), count(CASE WHEN delay >= 0 THEN 1 END), "
        "round(avg(CASE WHEN delay >= 0 THEN delay END),3), max(CASE WHEN delay >= 0 THEN round(delay,3) END) "
        "FROM delivered",
        ((now - timedelta(seconds=_WINDOW_SECONDS)).isoformat(), stamp),
    ).fetchone()
    return {
        "pending": pending_count,
        "oldest_pending_seconds": oldest if age_count == pending_count else None,
        "pending_age_known": age_count,
        "failed_pending": failed_count,
        "window_seconds": _WINDOW_SECONDS,
        "delivered_count": delivered_count,
        "delivery_delay_avg_seconds": average,
        "delivery_delay_max_seconds": maximum,
        "delay_known": known_count,
        "source": "task_event_outbox",
    }


def read_scheduler_metrics(database: Database) -> dict:
    """返回整个任务库的权威快照，独立于当前会话、模型和工作台筛选。"""
    with database.read() as connection:
        # 高负载时将本轮观测标为不完整，限制大历史窗口查询持有读快照的时间。
        deadline = time.monotonic() + 0.75
        connection.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
        now = datetime.now(UTC)
        try:
            return {
                "queue": _queue(connection, now.isoformat()),
                "slots": _slots(connection, now.timestamp()),
                "recovery": _recovery(connection, now),
                "projection": _projection(connection, now),
            }
        finally:
            connection.set_progress_handler(None, 0)
