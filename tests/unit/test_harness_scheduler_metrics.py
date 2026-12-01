from datetime import UTC, datetime, timedelta

import pytest

from mo_harness.storage.database import Database
from mo_harness.storage.event_store import append_event
from mo_harness.storage.task_store import TaskStore
from mo_harness.tasks.models import JsonObject, SessionRecord
from mo_harness.tasks.monitoring import read_scheduler_metrics


@pytest.fixture
def scheduler_db(tmp_path):
    # 两个测试都调用仓库的迁移和提交入口，只为目标时间与故障准备已提交事实。
    database = Database(tmp_path / "tasks.sqlite3")
    database.initialize()
    now = datetime.now(UTC)
    store = TaskStore(database)
    session = store.create_session(SessionRecord(
        session_id="monitor-session", requested_cwd=str(tmp_path), cwd=str(tmp_path),
        transcript_path=str(tmp_path / "history.jsonl"), config_version="monitor-config",
        created_at=now, updated_at=now,
    ))
    return database, store.submit_task(session.session_id, "监控夹具").task, now


def test_scheduler_reads_requeue_age_and_outbox_confirmation(scheduler_db):
    database, task, now = scheduler_db
    with database.transaction() as connection:
        connection.execute("UPDATE task_events SET occurred_at=? WHERE task_id=?",
                           ((now - timedelta(seconds=300)).isoformat(), task.task_id))
        append_event(connection, event_id="fresh-queue", task_id=task.task_id,
                     occurred_at=now - timedelta(seconds=30), event_type="background_resume_queued",
                     payload=JsonObject())
        connection.execute("UPDATE outbox SET attempts=1, delivered_at=? WHERE event_id<>?",
                           ((now - timedelta(seconds=290)).isoformat(), "fresh-queue"))
        connection.execute("UPDATE outbox SET attempts=1, last_error_code='projection_failed' WHERE event_id=?",
                           ("fresh-queue",))

    overview = read_scheduler_metrics(database)
    assert overview["queue"]["depth"] == overview["queue"]["age_known"] == 1
    assert overview["queue"]["oldest_wait_seconds"] == pytest.approx(30, abs=3)
    assert overview["projection"]["pending"] == overview["projection"]["failed_pending"] == 1
    assert overview["projection"]["oldest_pending_seconds"] == pytest.approx(30, abs=3)
    assert overview["projection"]["delivery_delay_avg_seconds"] == pytest.approx(10)
    assert overview["projection"]["delivered_count"] == overview["projection"]["delay_known"] == 1


def test_scheduler_separates_expired_and_unresolved_slots(scheduler_db):
    database, task, now = scheduler_db
    with database.transaction() as connection:
        connection.execute("UPDATE tasks SET status='running' WHERE task_id=?", (task.task_id,))
        connection.execute("INSERT INTO run_attempts VALUES (?, ?, ?)", ("attempt", task.task_id, now.isoformat()))
        connection.execute(
            "INSERT INTO background_runs (task_id,attempt_id,worker_id,pid,task_version,lease_until,deadline,"
            "max_requests,token_limit) VALUES (?,?,?,1,1,?,?,1,10000)",
            (task.task_id, "attempt", "worker-fixture", now.timestamp()-2, now.timestamp()+60),
        )
    expired = read_scheduler_metrics(database)["slots"]
    assert (expired["occupied"], expired["active_workers"], expired["expired_leases"], expired["uncertain"]) == (1, 0, 1, 0)

    with database.transaction() as connection:
        connection.execute("UPDATE tasks SET status='needs_review' WHERE task_id=?", (task.task_id,))
        connection.execute("UPDATE background_runs SET uncertain=1 WHERE task_id=?", (task.task_id,))
        append_event(connection, event_id="observed-exit", task_id=task.task_id, attempt_id="attempt",
                     occurred_at=now - timedelta(seconds=1), event_type="background_supervisor_needs_review",
                     payload=JsonObject('{"source":"supervised_launcher_exited"}'))

    overview = read_scheduler_metrics(database)
    unresolved = overview["slots"]
    assert (unresolved["occupied"], unresolved["blocked"], unresolved["expired_leases"], unresolved["uncertain"]) == (1, 1, 0, 1)
    assert overview["recovery"]["review_count"] == overview["recovery"]["abnormal_worker_exit_count"] == 1
