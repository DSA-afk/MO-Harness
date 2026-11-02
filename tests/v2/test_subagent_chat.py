"""子会话可见事件与审批归属；使用真实 Session/Tab，模型和工具输出替身。"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from mo_harness.config import ModelSpec, Settings
from mo_harness.core import events as ev
from mo_harness.extensions.agents import Agent, TaskTool
from mo_harness.interfaces.web.server import Tab
from mo_harness.runtime.loop import Session
from mo_harness.providers.client import ScriptedProvider, chunks_for
from mo_harness.tools.base import Tool, ToolResult


@pytest.fixture
def context(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTFORGE_HARNESS_CONFIG", str(tmp_path))
    monkeypatch.setenv("AGENTFORGE_WORKSPACE", str(tmp_path))
    model = ModelSpec("sample", "https://invalid.example", "UNUSED_TEST_KEY")
    parent = Session(tmp_path, model, object(), settings=Settings(sandbox="off"),
                     sessions_dir=tmp_path / "sessions", tools={}, skills={},
                     commands={}, agents={"worker": Agent("worker", "inspect", "inspect", tmp_path)},
                     system_prompt="test", hook_settings=[])
    parent.tools["Task"] = TaskTool(parent.agents, parent.run_agent)
    sent = []
    panel = SimpleNamespace(broadcast=sent.append, tabs_payload=lambda: {"type":"Tabs"},
                            models={"sample": model}, mcp=None)
    tab = Tab(panel, "parent-tab", parent, "Parent")
    return parent, tab, sent


def test_real_task_forwarding_snapshot_and_unique_runs(context, monkeypatch):
    parent, tab, sent = context
    children = []

    async def fake_send(child, prompt):
        children.append(child)
        child.bus.emit(ev.TurnStarted(prompt))
        child.bus.emit(ev.ReasoningDelta("查看文件"))
        child.bus.emit(ev.TextDelta("已"))
        child.bus.emit(ev.TextDelta("找到"))
        child.bus.emit(ev.HookContext("PreToolUse", "private"))
        child.bus.emit(ev.ToolStarted("read-1", "Read", {"file_path":"sample.txt"}))
        child.bus.emit(ev.ToolFinished("read-1", "Read", "full output", False))
        child.bus.emit(ev.Notice("warn", "child notice"))
        child.bus.emit(ev.TurnEnded("done", "结果"))
        child.meter.total_prompt = 5
        return ev.TurnEnded("done", "结果")

    monkeypatch.setattr(Session, "send", fake_send)

    async def scenario():
        for call_id in ("task-1", "task-2"):
            result = await parent._run_one_tool({"id":call_id,"name":"Task","input":{
                "description":"检查", "subagent_type":"worker", "prompt":"不要修改文件"}}, None)
            assert not result.is_error and result.content == "结果"
            assert ev.active_tool_call.get() == ev.active_subagent.get() == ""
    asyncio.run(scenario())
    runs = tab.state()["subagents"]
    assert len(runs) == 2 and runs[0]["run_id"] != runs[1]["run_id"]
    assert [r["tool_use_id"] for r in runs] == ["task-1", "task-2"]
    for run in runs:
        assert run["prompt"] == "不要修改文件" and run["status"] == "done"
        assert run["tool_calls"] == 1
        assert [e["text"] for e in run["events"] if e["type"] == "TextDelta"] == ["已找到"]
        assert not any(e["type"] == "HookContext" for e in run["events"])
    assert not any(e["type"] in ("TextDelta", "ReasoningDelta", "ToolStarted", "ToolFinished", "Notice") for e in sent)
    assert parent.meter.total_prompt == 10 and not parent.messages
    assert all(c.permissions.session_allow is parent.permissions.session_allow for c in children)
    assert all(c.tool_ctx.read_files is parent.tool_ctx.read_files for c in children)
    json.dumps(tab.state(), ensure_ascii=False)


@pytest.mark.parametrize("failure", [asyncio.CancelledError, RuntimeError])
def test_failure_preserves_exception_and_resets_scope(context, monkeypatch, failure):
    parent, tab, _ = context
    async def fake_send(child, prompt):
        raise failure("test")
    monkeypatch.setattr(Session, "send", fake_send)
    async def scenario():
        with pytest.raises(failure):
            await parent.run_agent("worker", "inspect")
        assert ev.active_subagent.get() == ""
    asyncio.run(scenario())
    run = next(iter(tab.subagents.values()))
    assert run["status"] == ("cancelled" if failure is asyncio.CancelledError else "error")


@pytest.mark.parametrize("answer,allowed", [("yes",True),("always",True),("no",False)])
def test_concurrent_approvals_keep_run_and_request_identity(context, answer, allowed):
    parent, tab, sent = context
    async def ask(run):
        token = ev.active_subagent.set(run)
        try:
            return await tab.ask("Bash", {"command":run}, "test")
        finally:
            ev.active_subagent.reset(token)
    async def scenario():
        first = asyncio.create_task(ask("child-a"))
        second = asyncio.create_task(ask("child-b"))
        third = asyncio.create_task(tab.ask("Bash", {"command":"parent"}, "test"))
        await asyncio.sleep(0)
        pending = list(tab.pending.values())
        assert [r.get("agent_run_id") for r, _ in pending] == ["child-a", "child-b", None]
        for request, future in reversed(pending):
            future.set_result(answer)
        assert await asyncio.gather(first, second, third) == [allowed] * 3
        assert not tab.pending and ev.active_subagent.get() == ""
    asyncio.run(scenario())
    assert ("Bash" in parent.permissions.session_allow) == (answer == "always")
    assert len([e for e in sent if e["type"] == "ApprovalResolved"]) == 3


def test_cancelled_approval_removed(context):
    _, tab, sent = context
    async def scenario():
        task = asyncio.create_task(tab.ask("Bash", {"command":"sample"}, "test"))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not tab.pending
    asyncio.run(scenario())
    assert any(e["type"] == "ApprovalResolved" for e in sent)


def test_full_parent_child_loop_with_approval(context):
    parent, tab, sent = context
    class SafeShell(Tool):
        name = "Bash"
        description = "测试输出，不执行命令"
        input_schema = {"type":"object", "properties":{"command":{"type":"string"}}, "required":["command"]}
        async def run(self, tool_input, ctx):
            return ToolResult("模拟文件属性")
    parent.tools["Bash"] = SafeShell()
    parent.provider = ScriptedProvider([
        chunks_for("交给子智能体检查。", [("Task", {"description":"检查", "subagent_type":"worker", "prompt":"读取文件属性"})]),
        chunks_for("我将查看文件。", [("Bash", {"command":"read metadata"})], reasoning="先确认目标文件"),
        chunks_for("子任务完成。"),
        chunks_for("父任务完成。"),
    ])
    async def scenario():
        task = asyncio.create_task(parent.send("请检查文件"))
        for _ in range(100):
            if tab.pending or task.done():
                break
            await asyncio.sleep(0)
        assert tab.pending, sent
        request = next(iter(tab.pending.values()))[0]
        run_id = next(iter(tab.subagents))
        assert request["agent_run_id"] == run_id
        # 走真实 Web handle 回填审批 Future，再恢复整个父子执行链。
        await tab.handle({"type":"approval", "id":request["id"], "answer":"yes"}, asyncio.Queue())
        ended = await asyncio.wait_for(task, 2)
        assert ended.reason == "done" and ended.text == "父任务完成。"
        assert ev.active_subagent.get() == ""
    asyncio.run(scenario())
    run = next(iter(tab.subagents.values()))
    assert run["status"] == "done" and run["tool_calls"] == 1
    assert any(e["type"] == "ReasoningDelta" for e in run["events"])
    assert any(e["type"] == "ToolFinished" and e["content"] == "模拟文件属性" for e in run["events"])
    assert not any(e["type"] == "TextDelta" and "子任务完成" in e["text"] for e in sent)
    assert len(parent.provider.requests) == 4
    snapshot = tab.state()["subagents"]
    run["events"].append({"type":"TextDelta", "text":"later"})
    assert snapshot[0]["events"][-1] != run["events"][-1]
