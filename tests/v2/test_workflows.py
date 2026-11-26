"""通过真实工作流 CLI、Supervisor 和 Worker 验证依赖复用与异常恢复。"""

import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from test_background_supervisor import prepared  # noqa: F401；共享本机受控模型与进程清理


pytestmark = pytest.mark.skipif(os.name != "nt", reason="使用 Windows 独立进程夹具")
CLI = "mo_harness.tasks.workflows"


def configure(f, stages):
    file = f.root / "workflow.json"
    spec = {"version": 1, "rules_version": "2026-11", "limits": {
        "max_requests": 3, "token_limit": 3000000, "timeout": 30,
    }, "stages": stages}
    file.write_text(json.dumps(spec), encoding="utf-8")
    args = ["draft", "--session", f.session_id]
    assert f.invoke(CLI, "create", *args, "--spec", file)["status"] == "ready"

    def respond(number):
        messages = f.state.calls[number-1]["messages"]
        user = next(m["content"] for m in reversed(messages) if m["role"] == "user")
        output = next(s["artifact"] for s in stages if "在工作区的 " + json.dumps(s["artifact"]) in user)
        used = {call["function"]["name"] for m in messages for call in m.get("tool_calls", [])}
        if (f.root / output).exists() and "Read" not in used and "Write" not in used:
            delta = {"tool_calls": [{"index": 0, "id": f"read-{number}", "function": {
                "name": "Read", "arguments": json.dumps({"file_path": output}),
            }}]}
        elif "Write" not in used:
            delta = {"tool_calls": [{"index": 0, "id": f"call-{number}", "function": {
                "name": "Write", "arguments": json.dumps({"file_path": output, "content": '{"ok":true}'}),
            }}]}
        else:
            delta = {"content": "已生成产物"}
        return [{"choices": [{"delta": delta}], "usage": {"prompt_tokens": 10, "completion_tokens": 5}}]

    f.state.response_chunks = respond
    return args, file


def test_workflow_reuses_independent_branch_and_requires_bound_renewal(prepared):
    f = prepared(gate_at=0)
    stages = [
        {"id": "scan", "goal": "scan", "artifact": "scan.json", "input_files": ["input.txt"]},
        {"id": "independent", "goal": "independent", "artifact": "independent.json"},
        {"id": "report", "goal": "report", "artifact": "report.json", "depends_on": ["scan"]},
    ]
    (f.root / "input.txt").write_text("v1", encoding="utf-8")
    args, _ = configure(f, stages)
    assert f.invoke(CLI, "resume", *args)["status"] == "succeeded"
    first = f.invoke(CLI, "status", *args)["stages"]
    assert len({s["session_id"] for s in first.values()}) == 3
    assert len(f.state.calls) == 6
    assert all(v["status"] == "reused" for v in f.invoke(CLI, "resume", *args)["stages"].values())
    (f.root / "input.txt").write_text("v2", encoding="utf-8")
    refused = f.invoke(CLI, "resume", *args, check=False)
    assert refused.returncode == 1
    states = json.loads(refused.stdout)["stages"]
    assert [states[k]["status"] for k in ("scan", "independent", "report")] == [
        "needs_review", "reused", "blocked",
    ]
    assert len(f.state.calls) == 6
    repaired = f.invoke(CLI, "resume", *args, "--renew", first["scan"]["task_id"],
                        "--renew", first["report"]["task_id"])
    assert repaired["status"] == "succeeded" and len(f.state.calls) == 12
    final = f.invoke(CLI, "status", *args)["stages"]
    assert [final[k]["generation"] for k in ("scan", "independent", "report")] == [2, 1, 2]
    assert final["scan"]["output"]["sha256"] == first["scan"]["output"]["sha256"]
    assert final["report"]["task_id"] != first["report"]["task_id"]
    (f.root / "scan.json").write_text('{"externally":"modified"}', encoding="utf-8")
    invalidated = f.invoke(CLI, "resume", *args, check=False)
    assert json.loads(invalidated.stdout)["stages"]["scan"]["status"] == "needs_review"
    assert len(f.state.calls) == 12
    missing = f.invoke(CLI, "resume", "missing", "--session", f.session_id, check=False)
    assert missing.returncode and "没有该工作流" in missing.stderr


def test_queue_capacity_keeps_pairs_atomic_and_reservations_resumable(prepared, monkeypatch):
    from mo_harness.storage import task_store, workflow_store
    from mo_harness.storage.worker_store import request_cancel
    from mo_harness.tasks.control import control_task
    from mo_harness.tasks.service import TaskService

    f = prepared(gate_at=0)
    stages = [{"id": name, "goal": name, "artifact": name + ".json", "group": "review"}
              for name in ("left", "right")]
    configure(f, stages)
    service = TaskService(f.database)
    profile = service.get_profile(f.session_id)
    pair = [(s, profile, s["id"], {}, s["goal"]) for s in stages]
    # 普通队列剩一席。成对提交第二项失败时，首项及新建会话都必须回滚。
    monkeypatch.setattr(task_store, "MAX_PENDING_TASKS", task_store.DELEGATION_RESERVE + 2)
    with pytest.raises(task_store.TaskQueueFull):
        workflow_store.enqueue_pair(f.database, "draft", 1, pair)
    with f.database.read() as connection:
        assert connection.execute("SELECT count(*) FROM sessions").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM workflow_stages").fetchone()[0] == 0

    def submit(key):
        try:
            return service.submit(f.session_id, key, request_key=key).task
        except task_store.TaskQueueFull:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        winners = [result for result in pool.map(submit, ["one", "two"]) if result]
    winner, = winners
    assert not service.submit(f.session_id, winner.goal, request_key=winner.goal).created
    with pytest.raises(task_store.RequestConflict):
        service.submit(f.session_id, "changed", request_key=winner.goal)
    control_task(f.database, f.session_id, winner.task_id, "pause", "p", 1, source="test")
    assert submit("three") is None
    assert control_task(f.database, f.session_id, winner.task_id, "resume", "r", 2, source="test")["status"] == "queued"
    for task_id in (winner.task_id, f.task_id):
        request_cancel(f.database, f.session_id, task_id, "release")
    left, right = workflow_store.enqueue_pair(f.database, "draft", 1, pair)
    assert (left["task_status"], right["task_status"]) == ("queued", "queued")


def test_workflow_rejects_live_owner_and_preserves_unknown_result(prepared):
    f = prepared(gate_at=1)
    args, _ = configure(f, [{"id": "write", "goal": "write", "artifact": "unknown.json"}])
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(f.invoke, CLI, "resume", *args, check=False)
        assert f.state.entered.wait(8)
        live = f.invoke(CLI, "resume", *args, check=False)
        assert live.returncode and "锁" in live.stderr
        handle = f.capture(f.row()["pid"])
        handle.terminate()
        assert handle.wait(5)
        f.state.release.set()
        result = first.result(timeout=10)
    assert result.returncode and json.loads(result.stdout)["status"] == "needs_review"
    stages = f.invoke(CLI, "status", *args)["stages"]
    unknown = stages["write"]
    assert unknown["task_status"] == "needs_review" and unknown["output"] is None
    replay = f.invoke(CLI, "resume", *args, "--renew", unknown["task_id"], check=False)
    assert replay.returncode and len(f.state.calls) == 1


def test_group_runs_two_scoped_workers_without_cross_write(prepared):
    f = prepared(gate_at=0)
    args, _ = configure(f, [
        {"id": name, "goal": name, "artifact": "./" + name + ".json", "group": "review"}
        for name in ("left", "right")
    ])
    meeting = threading.Barrier(2)
    active = []
    def respond(number):
        messages = f.state.calls[number-1]["messages"]
        goal = next(m["content"] for m in messages if m["role"] == "user" and "必需产物" in m["content"])
        own = "left" if "left.json" in goal else "right"
        calls = [c for m in messages for c in m.get("tool_calls", [])]
        if not calls:
            meeting.wait(timeout=8)
            with f.database.read() as c:
                active.append(c.execute("SELECT COUNT(*) FROM background_runs WHERE finished_at IS NULL").fetchone()[0])
        if own == "left" and not calls:
            path = "right.json"
        elif not any(json.loads(c["function"]["arguments"]).get("file_path") == own + ".json" for c in calls):
            path = own + ".json"
        else:
            return [{"choices": [{"delta": {"content": "完成"}}], "usage": {"prompt_tokens": 2, "completion_tokens": 1}}]
        return [{"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "pair" + str(number), "function": {
            "name": "Write", "arguments": json.dumps({"file_path": path, "content": json.dumps({"stage": own})}),
        }}]}}], "usage": {"prompt_tokens": 3, "completion_tokens": 2}}]
    f.state.response_chunks = respond
    output = f.invoke(CLI, "resume", *args)
    assert output["status"] == "succeeded" and active == [2, 2]
    assert json.loads((f.root / "right.json").read_text(encoding="utf-8")) == {"stage": "right"}
    with f.database.read() as c:
        assert c.execute("SELECT count(*) FROM workflow_pairs").fetchone()[0] == 2
        assert not c.execute("SELECT 1 FROM background_runs WHERE finished_at IS NULL").fetchone()
        rejected = c.execute("SELECT i.status FROM tool_invocations i JOIN workflow_stages w USING(task_id) "
                             "WHERE w.stage_id='left' AND json_extract(i.proposed_input_json,'$.file_path')='right.json'").fetchone()
        assert rejected and rejected[0] in {"denied", "failed"}


def test_changed_input_during_group_cannot_be_reused_after_restore(prepared):
    f = prepared(gate_at=1)
    source = f.root / "source.txt"
    source.write_text("v1", encoding="utf-8")
    args, _ = configure(f, [
        {"id":"left", "goal":"left", "artifact":"a.json", "group":"pair", "input_files":["source.txt"]},
        {"id":"right", "goal":"right", "artifact":"b.json", "group":"pair"},
    ])
    # 两个任务已按 v1 登记，第一个真实模型请求发出后再改文件；收尾一定能观察到差异。
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(f.invoke, CLI, "resume", *args, check=False)
        assert f.state.entered.wait(8)
        source.write_text("v2", encoding="utf-8")
        f.state.release.set()
        ended = first.result(timeout=12)
    assert ended.returncode == 1 and json.loads(ended.stdout)["stages"]["left"]["status"] == "needs_review"
    requests = len(f.state.calls)
    source.write_text("v1", encoding="utf-8")
    repeated = f.invoke(CLI, "resume", *args, check=False)
    assert repeated.returncode == 1
    states = json.loads(repeated.stdout)["stages"]
    assert states["left"]["status"] == "needs_review" and states["right"]["status"] == "reused"
    assert len(f.state.calls) == requests
