import sqlite3

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mo_harness.interfaces.web import runtime_monitor
from mo_harness.interfaces.web.runtime_monitor import RuntimeMonitor
from mo_harness.interfaces.web.task_api import background_router
from mo_harness.storage.database import Database
from mo_harness.storage.diagnostics import observe_process


def test_monitor_is_authenticated_and_reports_uninitialized_and_locked_storage(tmp_path, monkeypatch):
    database = Database(tmp_path / "tasks.db")
    monitor = RuntimeMonitor(database)
    app = FastAPI()
    app.include_router(background_router(database, cwd=tmp_path, model_id="fixture", token="test-token",
                                         origins={"http://127.0.0.1:8765"}, monitor=monitor))
    with TestClient(app) as client:
        path = "/api/background/monitor"
        headers = {"Authorization": "Bearer test-token"}
        assert client.get(path).status_code == 403
        initial = client.get(path, headers=headers).json()
        assert initial["health"]["state"] == "disabled"
        assert not database.path.exists()
        assert client.post("/api/background/enable", json={}, headers=headers).status_code == 200
        snapshot = client.get(path, headers=headers).json()
        assert snapshot["health"]["accepting_tasks"] is True
        assert snapshot["queue"]["depth"] == 0
        with database.transaction():
            locked = monitor.refresh({"connections": 1, "queued_messages": 101, "max_pending_per_connection": 101})
        assert locked["storage"]["readable"] is True and locked["storage"]["writable"] is False
        assert locked["health"]["reason"] == "database_not_writable"
        assert locked["health"]["accepting_tasks"] is False
        assert {entry["code"] for entry in locked["alerts"]} == {"database_not_writable", "web_event_backlog"}

        def full_queue(db):
            snapshot = read_scheduler(db)
            snapshot["queue"]["accepts_new"] = False
            return snapshot

        read_scheduler = runtime_monitor.read_scheduler_metrics
        monkeypatch.setattr(runtime_monitor, "read_scheduler_metrics", full_queue)
        full = monitor.refresh()
        assert full["health"]["accepting_tasks"] is False
        assert full["health"]["execution_available"] is True


def test_monitor_reopens_write_history_and_supervisor_exit_after_restart(tmp_path):
    database = Database(tmp_path / "tasks.db")
    database.initialize()

    with observe_process(database.path, "supervisor", periodic=False) as observer:
        with database.transaction() as connection:
            connection.execute("SELECT 1")
        with pytest.raises(sqlite3.OperationalError), database.transaction() as connection:
            connection.execute("INSERT INTO missing_table VALUES(1)")
        observer.finish("failed", 1)

    monitor = RuntimeMonitor(database)
    snapshot = monitor.current()
    writes = snapshot["storage"]["writes"]
    assert (writes["attempts"], writes["failed"], writes["error_rate"]) == (2, 1, 0.5)
    assert writes["average_seconds"] >= writes["average_commit_seconds"] >= 0
    supervisor, = snapshot["processes"]["supervisors"]
    assert (supervisor["status"], supervisor["exit_code"]) == ("failed", 1)
    assert snapshot["health"]["accepting_tasks"] is True
    assert {alert["code"] for alert in snapshot["alerts"]} == {"sqlite_writes", "process_exit"}
    assert RuntimeMonitor(database).current()["trends"][-1]["sqlite_error_rate"] == 0.5
