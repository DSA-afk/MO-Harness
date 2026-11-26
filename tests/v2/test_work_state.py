"""受管理计划与待办从实际 CLI、HTTP 快照到新 Worker 模型请求。"""
import asyncio
import json
import os

import pytest

from tests.v2.test_background_api import BASE, app_for, client_for
from tests.v2.test_background_supervisor import prepared


@pytest.mark.skipif(os.name != "nt", reason="使用 Windows 独立进程夹具")
def test_plan_and_completed_todos_survive_pause_and_fresh_worker(prepared, monkeypatch):
    f = prepared(gate_at=1)
    cli = "mo_harness.interfaces.tasks"
    session = ["--session", f.session_id]
    initial = f.invoke(cli, "status", f.task_id, *session)
    document = {"plan": "先核对订单", "steps": [{"step_id": "match", "description": "核对规格"}]}
    plan_file = f.root / "plan.json"
    plan_file.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    args = ["save-plan", f.task_id, *session, "--version", initial["version"], "--file", plan_file]
    saved = f.invoke(cli, *args)
    assert saved["version"] == initial["version"] + 1
    assert f.invoke(cli, *args, check=False).returncode == 1
    todo = [{"content": "查验 K-19", "status": "in_progress", "activeForm": "正在查验"}]
    def chunks(number):
        if number == 1:
            name, values = "TodoWrite", {"todos": todo}
        elif number == 2:
            name, values = "ExitPlanMode", {"plan": "检查 K-19 的交付凭证"}
        else:
            return [{"choices": [{"delta": {"content": "核对完毕"}, "finish_reason": "stop"}],
                     "usage": {"prompt_tokens": 20, "completion_tokens": 5}}]
        return [{"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "work-" + str(number),
                 "function": {"name": name, "arguments": json.dumps(values, ensure_ascii=False)}}]},
                 "finish_reason": "tool_calls"}], "usage": {"prompt_tokens": 20, "completion_tokens": 5}}]
    f.state.response_chunks = chunks
    app = app_for(f, monkeypatch)
    path = f"{BASE}/sessions/{f.session_id}/tasks/{f.task_id}"
    async def run():
        async with client_for(app) as client:
            process = f.launch()
            assert f.state.entered.wait(10)
            version = (await client.get(path)).json()["version"]
            pause = await client.post(path + "/control/pause", json={"request_key": "pause", "version": version})
            assert pause.status_code == 200, pause.text
            f.state.release.set()
            _, err = process.communicate(timeout=20)
            assert process.returncode == 0, err
            before = (await client.get(path + "/snapshot")).json()
            assert before["resumable"] and len(f.state.calls) == 1
            state = before["work_state"]
            assert state["plan"] == document["plan"] and state["steps"][0]["step_id"] == "match"
            assert state["session"]["todos"]["value"] == todo
            assert not state["unresolved_invocations"]
            resume = await client.post(path + "/control/resume", json={
                "request_key": "resume", "version": before["task"]["version"]})
            assert resume.status_code == 200, resume.text
            assert f.invoke("mo_harness.tasks.supervisor", "run", *f.run_args())["task_status"] == "paused"
            after = (await client.get(path + "/snapshot")).json()["work_state"]
            assert after["session"]["todos"] == state["session"]["todos"]
            assert after["session"]["plan"]["value"] == "检查 K-19 的交付凭证"
            assert after["session"]["plan"]["attempt_id"] != after["session"]["todos"]["attempt_id"]
            wire = json.dumps(f.state.calls[1]["messages"], ensure_ascii=False)
            assert state["session"]["todos"]["result_ref"] in wire and document["plan"] in wire
            assert f.invoke(cli, "status", f.task_id, *session)["work_state"] == after
            assert f.row()["requests_used"] == len(f.state.calls) == 3
    asyncio.run(run())
