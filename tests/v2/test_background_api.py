"""后台 HTTP 接线；复用受控 Provider 和真实独立 Supervisor/Worker。"""

import asyncio
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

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
        settings=SimpleNamespace(max_tabs=6), mcp=None, cancel=lambda: None,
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


def test_background_subscription_rejects_unowned_or_unauthorized_cursors(prepared, monkeypatch):
    f = prepared()
    app = app_for(f, monkeypatch)
    origin = "http://127.0.0.1:8765"
    base = "ws://127.0.0.1:8765" + BASE + "/sessions/"
    owner = f.session_id + "/tasks/" + f.task_id + "/subscribe"
    with TestClient(app, base_url=origin) as client:
        for path, headers, token, seq in [
            (owner, {"origin": origin, "host": "other.example"}, "api-fixture", 0),
            (owner, {"origin": "https://other.example"}, "api-fixture", 0),
            (owner, {}, "api-fixture", 0),
            (owner, {"origin": origin}, "wrong-token", 0),
            ("missing/tasks/" + f.task_id + "/subscribe", {"origin": origin}, "api-fixture", 0),
            (owner, {"origin": origin}, "api-fixture", 100),
        ]:
            with pytest.raises(WebSocketDisconnect) as closed:
                with client.websocket_connect(base + path, headers=headers) as ws:
                    ws.send_json({"token": token, "after_seq": seq})
                    ws.receive_json()
            assert closed.value.code == 1008
        with client.websocket_connect(base + owner, headers={"origin": origin}) as ws:
            ws.send_json({"token": "api-fixture", "after_seq": 0})
            first = ws.receive_json()
            assert first["task"]["task_id"] == f.task_id and first["events"]
            ws.send_text("refresh")
            next_page = ws.receive_json()
            assert next_page["events"] == [] and next_page["next_after_seq"] == first["next_after_seq"]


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
            assert (await client.get(wrong + "/snapshot")).status_code == 409
            before = await client.get(path + "/events")
            assert before.headers["cache-control"] == "no-store"
            cursor = before.json()["next_after_seq"]
            receipt = await client.post(path + "/cancel", json={"request_key": "cancel-http"})
            assert receipt.status_code == 202
            repeated = await client.post(path + "/cancel", json={"request_key": "cancel-http"})
            assert repeated.json() == receipt.json()
            # 用页面入口实际计数：状态、终态事件与审批只能来自同一个 SQLite 读事务。
            reads = []
            original_read = Database.read
            def counted_read(database):
                reads.append(database.path)
                return original_read(database)
            with monkeypatch.context() as scoped:
                scoped.setattr(Database, "read", counted_read)
                snapshot = (await client.get(path + f"/snapshot?after_seq={cursor}")).json()
            assert reads == [f.database.path]
            assert snapshot["task"]["status"] == "cancelled" and snapshot["approvals"] == []
            assert [event["event_type"] for event in snapshot["events"]] == [
                "background_cancel_requested", "background_cancel_completed",
            ]
            assert snapshot["events"][0]["payload"]["source"] == "background_web"
            empty = await client.get(path + f"/events?after_seq={snapshot['next_after_seq']}")
            assert empty.json()["events"] == []
            refused = await client.post(path + "/start", json={
                "max_requests": 3, "token_limit": 3 * CONTEXT_WINDOW, "timeout": 30,
            })
            assert refused.status_code == 409
            with f.database.read() as connection:
                assert connection.execute("SELECT COUNT(*) FROM background_runs").fetchone()[0] == 0
                # 未启动 Worker 的取消也应由取消入口确认全部已提交事件的日志投递。
                assert connection.execute(
                    "SELECT count(*) FROM task_events e JOIN outbox o USING(event_id) "
                    "WHERE e.task_id = ? AND o.delivered_at IS NULL", (f.task_id,),
                ).fetchone()[0] == 0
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
                questions = (await client.get(path + f"/snapshot?after_seq={cursor}")).json()["approvals"]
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
            snapshot = (await client.get(path + f"/snapshot?after_seq={cursor}")).json()
            assert snapshot["task"]["status"] == "paused" and snapshot["approvals"] == []
            events = snapshot["events"]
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


@pytest.mark.parametrize(
    "write_path,content,expected,reason",
    [
        ("report.json", '{"ok":true}', "succeeded", None),
        ("result.txt", "本次只写了其他文件", "paused", "没有本次执行"),
        ("report.json", '{"ok":NaN}', "paused", "不是可解析"),
    ],
    ids=["valid", "stale", "invalid"],
)
def test_http_json_artifact_acceptance(
    prepared, monkeypatch, write_path, content, expected, reason,
):
    # 复用本机受控 Provider。通过真实任务提交入口固定条件，再由独立进程隐式验收。
    f = prepared(gate_at=0)
    f.state.write_path = write_path
    f.state.write_content = content
    if write_path != "report.json":
        (f.root / "report.json").write_text('{"ok":true}', encoding="utf-8")
    app = app_for(f, monkeypatch)

    async def scenario():
        async with client_for(app) as client:
            submit_path = f"{BASE}/sessions/{f.session_id}/tasks"
            body = {
                "goal": "生成验收报告",
                "request_key": "json-report",
                "json_artifact_path": "report.json",
            }
            if expected == "succeeded":
                rejected = await client.post(
                    submit_path, json={**body, "json_artifact_path": "../report.json"},
                )
                assert rejected.status_code == 400
            response = await client.post(submit_path, json=body)
            assert response.status_code == 201
            task_id = response.json()["task"]["task_id"]
            if expected == "succeeded":
                retried = await client.post(submit_path, json=body)
                assert retried.status_code == 200
                assert retried.json()["task"]["task_id"] == task_id
                conflict = await client.post(
                    submit_path, json={**body, "json_artifact_path": "other.json"},
                )
                assert conflict.status_code == 409

            # invoke 同时断言 Supervisor 退出码为 0，并返回真实 Worker 退出码。
            run = f.invoke("mo_harness.tasks.supervisor", "run", *f.run_args(task_id))
            assert run["task_status"] == expected and run["worker_returncode"] == 0
            path = f"{submit_path}/{task_id}"
            assert (await client.get(path)).json()["status"] == expected
            events = (await client.get(path + "/events")).json()["events"]
            turn, acceptance = events[-2:]
            assert turn["event_type"] == "background_turn_finished"
            assert turn["attempt_id"] == acceptance["attempt_id"]
            payload = acceptance["payload"]
            assert payload["path"] == "report.json"
            if expected == "succeeded":
                assert acceptance["event_type"] == "task_succeeded"
                assert payload["sha256"] == hashlib.sha256(content.encode("utf-8")).hexdigest()
                assert payload["artifact_ref"].startswith("file:")
            else:
                assert acceptance["event_type"] == "background_acceptance_failed"
                assert payload["passed"] is False and reason in payload["reason"]

    asyncio.run(scenario())


@pytest.mark.parametrize("scenario", ["pass", "blocked"])
def test_multiple_acceptance_checks_and_safe_audit(prepared, monkeypatch, scenario):
    f = prepared(gate_at=0)
    f.state.write_path = "report.json"
    marker = "private-acceptance-evidence-147"
    f.state.write_content = json.dumps({"report": marker})
    app = app_for(f, monkeypatch)
    script = f.root / "verify_report.py"
    script.write_text("import json\nfrom pathlib import Path\nassert 'report' in json.loads(Path('report.json').read_bytes())\n",
                      encoding="utf-8")
    command = subprocess.list2cmdline([sys.executable, "-B", str(script)])
    config = {"hooks": {"before_task_complete": [{"hooks": [{"type": "command", "command": command}]}]}}
    (f.root / "config/hooks.json").write_text(json.dumps(config), encoding="utf-8")

    async def run():
        async with client_for(app) as client:
            session = (await client.post(BASE + "/sessions")).json()["session_id"]
            submit_path = f"{BASE}/sessions/{session}/tasks"
            checks = [
                {"id": "exists", "kind": "file", "path": "report.json"},
                {"id": "fields", "kind": "json", "path": "report.json", "fields": ["report"]},
                {"id": "body", "kind": "text", "path": "report.json", "contains": marker},
                {"id": "optional", "kind": "file", "path": "missing.txt", "required": False},
                {"id": "test", "kind": "command", "sha256": hashlib.sha256(command.encode()).hexdigest()
                 if scenario == "pass" else "0" * 64},
            ]
            body = {"goal": "生成报告", "request_key": "spec", "acceptance_spec": {"checks": checks}}
            if scenario == "pass":
                body["execution_limits"] = {"max_requests": 3, "token_limit": 3 * CONTEXT_WINDOW, "timeout": 30}
            if scenario == "blocked":
                bad = {"checks": [{"id": "cmd", "kind": "command", "command": "unapproved-command"}]}
                assert (await client.post(submit_path, json={**body, "acceptance_spec": bad})).status_code == 400
            submitted = await client.post(submit_path, json=body)
            assert submitted.status_code == 201, submitted.text
            task_id = submitted.json()["task"]["task_id"]
            path = submit_path + "/" + task_id
            assert (await client.post(submit_path, json=body)).status_code == 200
            if scenario == "pass":
                limits = body["execution_limits"]
                assert (await client.get(path + "/snapshot")).json()["limits"] == limits
                assert (await client.post(path + "/start", json={**limits, "max_requests": 4})).status_code == 409
                assert not f.state.calls
            assert (await client.post(submit_path, json={**body, "acceptance_spec": {"checks": checks[:1]}})).status_code == 409
            args = f.run_args(task_id)
            args[args.index("--session") + 1] = session
            finished = f.invoke("mo_harness.tasks.supervisor", "run", *args)
            assert finished["task_status"] == ("succeeded" if scenario == "pass" else "paused")
            end = (await client.get(path + "/events")).json()["events"][-1]["payload"]
            assert [check["passed"] for check in end["checks"]] == [True, True, True, False, scenario == "pass"]
            assert end["completion_hook"]["status"] == "passed"
            audit = (await client.get(path + "/audit")).json()
            assert marker not in json.dumps(audit) and command not in json.dumps(audit)
            assert any(e.get("input_hash") and e["tool_name"] == "Write" and e["logical_operation_id"]
                       and e["recovery_capability"] == "file_checkpoint" for e in audit["events"])
            assert (await client.get(path + "/audit", params={"after_seq": audit["next_after_seq"]})).json()["events"] == []
    asyncio.run(run())


@pytest.mark.parametrize(
    "case,expected,disposition",
    [
        ("allow", "succeeded", "passed"),
        ("block_async", "paused", "blocked"),
        ("changed_on_close", "paused", "passed"),
        ("timeout", "needs_review", "failed"),
    ],
)
def test_http_background_completion_hook(prepared, monkeypatch, case, expected, disposition):
    f = prepared(gate_at=0)
    f.state.write_path = "report.json"
    f.state.write_content = '{"ok":true}'
    # 配置和命令限定在本次夹具。在登记新会话之前保存，供实际配置指纹消费。
    script = f.root / "completion_probe.py"
    script.write_text(
        "import json, sys, time\n"
        "from pathlib import Path\n"
        "payload = json.load(sys.stdin)\n"
        "if payload['hook_event_name'] == 'SessionEnd':\n"
        "    Path('report.json').write_text('{}', encoding='utf-8')\n"
        "    raise SystemExit(0)\n"
        "Path('completion_payload.json').write_text(json.dumps(payload), encoding='utf-8')\n"
        f"case = {case!r}\n"
        "if case == 'block_async':\n"
        "    print('fixture completion blocked', file=sys.stderr)\n"
        "    raise SystemExit(2)\n"
        "if case == 'timeout':\n"
        "    time.sleep(5)\n",
        encoding="utf-8",
    )
    command = subprocess.list2cmdline([sys.executable, "-B", script.name])
    hooks = {"before_task_complete": [{"hooks": [{
        "type": "command", "command": command,
        "async": case == "block_async", "timeout": 1 if case == "timeout" else 4,
    }]}]}
    if case == "changed_on_close":
        hooks["SessionEnd"] = [{"hooks": [{"type": "command", "command": command, "timeout": 4}]}]
    (f.root / "config/hooks.json").write_text(json.dumps({"hooks": hooks}), encoding="utf-8")
    app = app_for(f, monkeypatch)

    async def scenario():
        async with client_for(app) as client:
            created = await client.post(f"{BASE}/sessions")
            assert created.status_code == 201
            session_id = created.json()["session_id"]
            submit_path = f"{BASE}/sessions/{session_id}/tasks"
            submitted = await client.post(submit_path, json={
                "goal": "生成验收报告", "request_key": "completion-hook",
                "json_artifact_path": "report.json",
            })
            assert submitted.status_code == 201
            task_id = submitted.json()["task"]["task_id"]
            result = f.invoke(
                "mo_harness.tasks.supervisor", "run", task_id, "--session", session_id,
                "--max-requests", 3, "--token-limit", 3 * CONTEXT_WINDOW, "--timeout", 30,
                check=False,
            )
            exit_code = int(case == "timeout")
            assert result.returncode == exit_code, result.stderr
            run = json.loads(result.stdout)
            assert run["task_status"] == expected and run["worker_returncode"] == exit_code
            path = f"{submit_path}/{task_id}"
            assert (await client.get(path)).json()["status"] == expected
            events = (await client.get(path + "/events")).json()["events"]
            end = events[-1]
            hook_runs = [
                event for event in events
                if event["event_type"] == "background_hook_started"
                and event["payload"]["event"] == "before_task_complete"
            ]
            assert len(hook_runs) == 1 and hook_runs[0]["attempt_id"] == end["attempt_id"]
            payload = end["payload"]
            assert payload["completion_hook"]["status"] == disposition

            # 超时的副作用未知，必须保留执行槽，即使 Supervisor 已收回本机进程树。
            if case == "timeout":
                assert end["event_type"] == "background_needs_review"
                with f.database.read() as connection:
                    slot = connection.execute(
                        "SELECT finished_at, pending_hooks, uncertain FROM background_runs "
                        "WHERE task_id = ?", (task_id,),
                    ).fetchone()
                assert tuple(slot) == (None, 1, 1)
                return

            hook_input = json.loads((f.root / "completion_payload.json").read_text(encoding="utf-8"))
            assert hook_input["task_id"] == task_id and hook_input["attempt_id"] == end["attempt_id"]
            assert hook_input["artifact"]["path"] == "report.json"
            assert hook_input["artifact"]["passed"] is True
            assert events[-2]["event_type"] == "background_turn_finished"
            if case == "allow":
                assert end["event_type"] == "task_succeeded" and payload["passed"] is True
            else:
                assert end["event_type"] == "background_acceptance_failed"
                assert payload["passed"] is False
                if case == "block_async":
                    assert payload["artifact_passed"] is True
                    assert payload["reason"] == "fixture completion blocked"
                else:
                    assert payload["artifact_passed"] is False and "不一致" in payload["reason"]
            assert len(f.state.calls) == 2

    asyncio.run(scenario())
