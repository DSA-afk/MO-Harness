"""Windows 独立 Worker 人工暂停后原轮续跑和文件回退的 HTTP 验收。"""
import asyncio
import json
import os

import pytest

from tests.v2.test_background_api import BASE, app_for, client_for
from tests.v2.test_background_supervisor import prepared  # noqa: F401


@pytest.mark.skipif(os.name != "nt", reason="Windows 独立进程夹具")
def test_pause_resume_and_rewind_after_write(prepared, monkeypatch):
    f = prepared()
    app = app_for(f, monkeypatch)
    path = f"{BASE}/sessions/{f.session_id}/tasks/{f.task_id}"

    async def scenario():
        async with client_for(app) as client:
            listing = (await client.get(BASE + "/tasks")).json()["tasks"]
            assert [r["task_id"] for r in listing] == [f.task_id]
            args = f.run_args(f.task_id)
            child = f.launch()
            assert f.state.entered.wait(10)
            version = (await client.get(path)).json()["version"]
            pause = {"request_key": "pause-one", "version": version}
            first = await client.post(path + "/control/pause", json=pause)
            assert first.status_code == 200, first.text
            f.state.release.set()
            out, err = child.communicate(timeout=20)
            assert child.returncode == 0, (out, err)
            snapshot = (await client.get(path + "/snapshot")).json()
            assert snapshot["resumable"] and snapshot["task"]["status"] == "paused", snapshot
            assert (await client.post(path + "/control/pause", json=pause)).json() == first.json()
            assert len(f.state.calls) == 1
            resume = {"request_key": "resume-one", "version": snapshot["task"]["version"]}
            assert (await client.post(path + "/control/resume", json=resume)).status_code == 200
            run = f.invoke("mo_harness.tasks.supervisor", "run", *args)
            assert run["task_status"] == "paused"
            final = (await client.get(path + "/snapshot")).json()
            assert not final["resumable"]
            assert len(f.state.calls) == 2 and f.row()["requests_used"] == 2
            assert json.dumps(f.state.calls[1]["messages"], ensure_ascii=False).count("保存独立后台结果") == 1
            refs = (await client.get(path + "/artifacts")).json()["artifacts"]
            assert len(refs) == 1
            rewind = path + "/rewinds/" + refs[0]["invocation_id"]
            before = await client.post(rewind + "/preview", json={})
            assert before.status_code == 200 and before.json()["can_restore"], before.text
            target = f.root / "result.txt"
            original = target.read_bytes()
            target.write_text("后来修改", encoding="utf-8")
            assert (await client.post(rewind, json={})).status_code == 409
            assert target.read_text(encoding="utf-8") == "后来修改"
            target.write_bytes(original)
            assert (await client.post(rewind, json={})).json()["state"] == "restored"
            assert not target.exists()

    asyncio.run(scenario())


@pytest.mark.skipif(os.name != "nt", reason="Windows 独立进程夹具")
def test_handoff_rechecks_previously_read_file_before_overwrite(prepared):
    f = prepared(gate_at=1)
    path = f.root / "notes.txt"
    path.write_text("original", encoding="utf-8")
    def reply(number):
        if number <= 2:
            args = {"file_path": "notes.txt"}
            if number == 2:
                args["content"] = "derived from original"
            delta = {"tool_calls": [{"index": 0, "id": "file-" + str(number), "function": {
                "name": "Read" if number == 1 else "Write", "arguments": json.dumps(args),
            }}]}
        else:
            delta = {"content": "已汇报工具返回"}
        return [{"choices": [{"delta": delta}], "usage": {"prompt_tokens": 5, "completion_tokens": 2}}]
    f.state.response_chunks = reply
    cli = "mo_harness.interfaces.tasks"
    worker = f.launch()
    assert f.state.entered.wait(8)
    current = f.invoke(cli, "status", f.task_id, "--session", f.session_id)
    from mo_harness.tasks.control import control_task
    control_task(f.database, f.session_id, f.task_id, "pause", "pause-after-read", current["version"], source="background_cli")
    f.state.release.set()
    worker.communicate(timeout=15)
    assert worker.returncode == 0 and len(f.state.calls) == 1
    # 暂停时其他编辑者已替换文件。旧读取只能用于聊天历史，不能直接授权覆盖新内容。
    path.write_text("edited while paused", encoding="utf-8")
    paused = f.invoke(cli, "status", f.task_id, "--session", f.session_id)
    control_task(f.database, f.session_id, f.task_id, "resume", "resume-after-edit", paused["version"], source="background_cli")
    f.invoke("mo_harness.tasks.supervisor", "run", *f.run_args())
    assert path.read_text(encoding="utf-8") == "edited while paused"
    assert "先" in f.state.calls[-1]["messages"][-1]["content"]


@pytest.mark.skipif(os.name != "nt", reason="Windows 独立进程夹具")
def test_review_closure_preserves_unknown_and_releases_only_stopped_worker(prepared):
    f = prepared(gate_at=2)
    supervisor = f.launch()
    assert f.state.entered.wait(15)
    actor = f.capture(f.row()["pid"])
    actor.terminate()
    assert actor.wait(5)
    supervisor.communicate(timeout=10)
    cli = "mo_harness.interfaces.tasks"
    original = f.invoke(cli, "status", f.task_id, "--session", f.session_id)
    assert original["status"] == "needs_review"
    cmd = ("close-review", f.task_id, "--session", f.session_id, "--version", str(original["version"]),
           "--request-key", "stop-only", "--note", "已核对本次受控进程，保留在途模型请求未知")
    receipt = f.invoke(cli, *cmd)
    assert receipt["status"] == "failed" and f.invoke(cli, *cmd) == receipt
    assert f.row()["uncertain"] == 1 and f.row()["finished_at"]
    assert len(f.state.calls) == 2
