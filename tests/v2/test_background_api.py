"""后台 HTTP 接线；复用受控 Provider 和真实独立 Supervisor/Worker。"""

import asyncio
import os
import sqlite3
from types import SimpleNamespace

import httpx
import pytest

from mo_harness.interfaces.web import server
from mo_harness.config import CONTEXT_WINDOW, CONTEXT_SOFT_BUDGET, load_models
from mo_harness.storage.database import Database
from tests.v2.test_background_supervisor import prepared  # noqa: F401


pytestmark = pytest.mark.skipif(os.name != "nt", reason="本批复用 Windows 独立进程夹具")

BASE = "/api/background"
HEADERS = {"Authorization": "Bearer api-fixture"}


def app_for(f, monkeypatch, *, with_task_db=True):
    # 与已有进程夹具使用同一临时环境；不读取真实用户配置或凭证。
    for key, value in {
        "AGENTFORGE_HARNESS_CONFIG": str(f.root / "config"),
        "AGENTFORGE_WORKSPACE": str(f.root),
        "AGENTFORGE_SESSIONS_DIR": str(f.root / "sessions"),
        "MO_PROCESS_FIXTURE_KEY": "fixture-only",
        "NO_PROXY": "127.0.0.1,localhost",
        "PYTHONUTF8": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.chdir(f.root)
    # 普通交互标签不启动；后台 API 使用真实路由、存储及独立启动器。
    session = SimpleNamespace(
        settings=SimpleNamespace(max_tabs=6), mcp=None,
        bus=SimpleNamespace(subscribe=lambda callback: None),
        requested_cwd=f.root, model=SimpleNamespace(id="process-fixture"),
    )
    return server.create_app(
        session, {"process-fixture": session.model}, "api-fixture", 8765,
        manage_session=False, task_db=f.database.path if with_task_db else None,
    )


def client_for(app):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1:8765", headers=HEADERS,
    )


def test_page_enable_is_explicit_authenticated_and_idempotent(tmp_path, monkeypatch):
    f = SimpleNamespace(root=tmp_path, database=Database(tmp_path / "unused.db"))
    app = app_for(f, monkeypatch, with_task_db=False)
    database = Database(tmp_path / ".local" / "tasks.db")

    async def scenario():
        async with client_for(app) as client:
            assert (await client.get(BASE + "/context")).json()["enabled"] is False
            assert not database.path.exists()
            for headers in ({"Authorization": ""}, {"Origin": "https://untrusted.example"}):
                assert (await client.post(BASE + "/enable", json={}, headers=headers)).status_code == 403
            assert (await client.post(BASE + "/sessions", json={})).status_code == 503
            # 客户端不能借启用操作选择或覆盖其他数据库。
            assert (await client.post(BASE + "/enable", json={"path": "other.db"})).status_code == 422
            assert not database.path.exists()
            enabled = await client.post(BASE + "/enable", json={})
            assert enabled.status_code == 200 and enabled.json()["enabled"] is True
            retry = await client.post(BASE + "/enable", json={})
            assert retry.json() == enabled.json()
            assert (await client.get(BASE + "/context")).json() == enabled.json()
            with database.read() as connection:
                assert connection.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
                assert connection.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0
    asyncio.run(scenario())


def test_page_enable_refuses_foreign_database(tmp_path, monkeypatch):
    target = tmp_path / ".local" / "tasks.db"
    target.parent.mkdir()
    with sqlite3.connect(target) as connection:
        connection.execute("CREATE TABLE original_data (value TEXT)")
        connection.execute("INSERT INTO original_data VALUES ('keep')")
    f = SimpleNamespace(root=tmp_path, database=Database(tmp_path / "unused.db"))
    app = app_for(f, monkeypatch, with_task_db=False)

    async def scenario():
        async with client_for(app) as client:
            assert (await client.post(BASE + "/enable", json={})).status_code == 503
            assert (await client.get(BASE + "/context")).json()["enabled"] is False
    asyncio.run(scenario())
    with sqlite3.connect(target) as connection:
        assert connection.execute("SELECT value FROM original_data").fetchall() == [("keep",)]
        assert connection.execute("SELECT name FROM sqlite_schema WHERE name = 'tasks'").fetchone() is None


def test_global_context_policy_overrides_legacy_model_limits(tmp_path):
    models_file = tmp_path / "models.toml"
    models_file.write_text(
        '[defaults]\nbase_url="https://invalid.local"\nkey_env="FIXTURE_KEY"\n'
        'context_window=4096\nsoft_budget=3000\n'
        '[models.first]\ncontext_window=16384\nsoft_budget=12000\n'
        '[models.second]\ncontext_window=131072\nsoft_budget=90000\n', encoding="utf-8",
    )
    models = load_models([models_file])
    assert len(models) == 2
    assert all(spec.context_window == CONTEXT_WINDOW == 1_000_000 for spec in models.values())
    assert all(spec.soft_budget == CONTEXT_SOFT_BUDGET == 800_000 for spec in models.values())


async def submitted(client, f):
    response = await client.post(BASE + "/sessions")
    assert response.status_code == 201, response.text
    session_id = response.json()["session_id"]
    response = await client.post(BASE + f"/sessions/{session_id}/tasks", json={
        "goal": "保存 HTTP 后台结果", "request_key": "http-submit",
    })
    assert response.status_code == 201, response.text
    f.session_id, f.task_id = session_id, response.json()["task"]["task_id"]
    return BASE + f"/sessions/{session_id}/tasks/{f.task_id}"


def test_http_access_scope_retry_and_queued_cancel(prepared, monkeypatch):
    f = prepared()
    original_session = f.session_id
    app = app_for(f, monkeypatch)

    async def scenario():
        async with client_for(app) as client:
            for headers, code in (
                ({"Authorization": ""}, 403),
                ({"Origin": "https://untrusted.example"}, 403),
                ({"Host": "untrusted.example"}, 421),
            ):
                response = await client.post(BASE + "/sessions", headers=headers)
                assert response.status_code == code
            path = await submitted(client, f)
            submission_path = BASE + f"/sessions/{f.session_id}/tasks"
            retry = await client.post(submission_path, json={
                "goal": "保存 HTTP 后台结果", "request_key": "http-submit",
            })
            assert retry.status_code == 200 and retry.json()["created"] is False
            assert retry.json()["task"]["task_id"] == f.task_id
            conflict = await client.post(submission_path, json={
                "goal": "不同正文", "request_key": "http-submit",
            })
            assert conflict.status_code == 409
            wrong = BASE + f"/sessions/{original_session}/tasks/{f.task_id}"
            assert (await client.get(wrong)).status_code == 409
            before = await client.get(path + "/events")
            assert before.headers["cache-control"] == "no-store"
            cursor = before.json()["next_after_seq"]
            receipt = await client.post(path + "/cancel", json={"request_key": "cancel-http"})
            assert receipt.status_code == 202
            repeated = await client.post(path + "/cancel", json={"request_key": "cancel-http"})
            assert repeated.json() == receipt.json()
            assert (await client.get(path)).json()["status"] == "cancelled"
            events = (await client.get(path + f"/events?after_seq={cursor}")).json()
            assert [event["event_type"] for event in events["events"]] == [
                "background_cancel_requested", "background_cancel_completed",
            ]
            assert events["events"][0]["payload"]["source"] == "background_web"
            empty = await client.get(path + f"/events?after_seq={events['next_after_seq']}")
            assert empty.json()["events"] == []
            refused = await client.post(path + "/start", json={
                "max_requests": 3, "token_limit": 3 * CONTEXT_WINDOW, "timeout": 30,
            })
            assert refused.status_code == 409
            with f.database.read() as connection:
                assert connection.execute("SELECT COUNT(*) FROM background_runs").fetchone()[0] == 0
    asyncio.run(scenario())


def test_http_detached_execution_reconnect_and_bound_approval(prepared, monkeypatch):
    f = prepared(permission_mode="default")
    app = app_for(f, monkeypatch)

    async def scenario():
        async with client_for(app) as client:
            path = await submitted(client, f)
            response = await client.post(path + "/start", json={
                "max_requests": 3, "token_limit": 3 * CONTEXT_WINDOW, "timeout": 30,
            })
            assert response.status_code == 202 and response.json()["launch_requested"] is True
            assert f.state.entered.wait(15)
            supervisor = f.capture(response.json()["supervisor_pid"])
            worker = f.capture(f.row()["pid"])
            cursor = (await client.get(path + "/events")).json()["next_after_seq"]
        # 观察客户端已关闭；独立执行者仍在等待受控 Provider。
        assert not supervisor.wait(0) and not worker.wait(0)
        f.state.release.set()
        async with client_for(app) as client:
            deadline = asyncio.get_running_loop().time() + 10
            questions = []
            while asyncio.get_running_loop().time() < deadline:
                questions = (await client.get(path + "/approvals")).json()["approvals"]
                if questions:
                    break
                await asyncio.sleep(0.05)
            assert len(questions) == 1
            approval_path = path + "/approvals/" + questions[0]["approval_id"]
            invalid = await client.post(approval_path, json={"allowed": "false"})
            assert invalid.status_code == 422
            assert not (f.root / "result.txt").exists()
            assert len((await client.get(path + "/approvals")).json()["approvals"]) == 1
            answer = await client.post(approval_path, json={"allowed": True})
            assert answer.status_code == 200 and answer.json()["created"] is True
            retry = await client.post(approval_path, json={"allowed": True})
            assert retry.status_code == 200 and retry.json()["created"] is False
            assert (await client.post(approval_path, json={"allowed": False})).status_code == 409
            assert worker.wait(10) and supervisor.wait(10)
            assert (await client.get(path)).json()["status"] == "paused"
            events = (await client.get(path + f"/events?after_seq={cursor}")).json()["events"]
            assert all(event["seq"] > cursor and event["task_id"] == f.task_id for event in events)
            # Hook 和人工审批共用事件类型；只核对本次人工审批的稳定 ID。
            completed = [
                event for event in events
                if event["event_type"] == "tool_approval_completed"
                and event["payload"]["approval_id"] == questions[0]["approval_id"]
            ]
            assert len(completed) == 1 and completed[0]["payload"]["source"] == "background_web"
            assert completed[0]["payload"]["stage"] == "human_approval"
            assert events[-1]["event_type"] == "background_turn_finished"
            assert events[-1]["payload"]["text"] == "独立后台轮次结束"
        assert (f.root / "result.txt").read_text(encoding="utf-8") == "独立进程已保存的正文\n"
        assert f.row()["finished_at"] is not None and f.row()["requests_used"] == 2
    asyncio.run(scenario())
