"""通过真实工作流 CLI、Supervisor 和 Worker 验证依赖复用与异常恢复。"""

import json
import os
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
        messages = f.state.calls[-1]["messages"]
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
