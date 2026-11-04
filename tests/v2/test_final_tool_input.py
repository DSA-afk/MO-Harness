"""V2-00 故障夹具：在真实 Session 工具入口核对 Hook 重写后的输入。

仅使用记录型假工具和假 Hook，不调用模型、Shell、MCP 或真实凭证。
缺字段/类型错误仍按 V2 目标断言；修复前保留真实失败，不使用 xfail。
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from mo_harness.config import ModelSpec, Settings
from mo_harness.runtime import loop
from mo_harness.security.hooks import HookOutcome
from mo_harness.tools.base import Tool, ToolResult


class RecordingTool(Tool):
    # 借用 Bash 的权限规则，但 run 只记录输入，绝不启动命令。
    name = "Bash"
    description = "仅供测试记录工具输入"
    input_schema = {
        "type": "object",
        "properties": {"command": {"type": "string"}},
        "required": ["command"],
    }

    def __init__(self):
        self.calls = []

    async def run(self, tool_input, ctx):
        self.calls.append(dict(tool_input))
        return ToolResult("假工具已记录")


@pytest.fixture
def tool_boundary(tmp_path, monkeypatch):
    # 所有会话产物进入 pytest 独立目录；显式空扩展阻止扫描用户配置。
    monkeypatch.setattr(loop, "config_dir", lambda: tmp_path / "config")
    monkeypatch.setattr(loop, "workspace_root", lambda: tmp_path / "workspace")
    monkeypatch.setattr(loop, "HARNESS_SECRET_ENV", set())
    tool = RecordingTool()
    provider = Mock()
    provider.stream.side_effect = AssertionError("工具边界测试不应调用模型")
    session = loop.Session(
        cwd=tmp_path,
        model=ModelSpec("fixture", "https://unused.invalid", "MO_V2_TEST_KEY"),
        provider=provider,
        settings=Settings(
            permission_mode="bypassPermissions", sandbox="off",
            hooks_may_approve=True, mcp_enabled=False,
        ),
        hook_settings=[],
        sessions_dir=tmp_path / "sessions",
        tools={tool.name: tool}, skills={}, commands={}, agents={},
        system_prompt="测试工具执行边界",
    )
    return session, tool, provider


def run_with_rewrite(boundary, rewritten, original=None):
    session, tool, provider = boundary
    # 首次返回重写输入及 allow，第二次对应成功执行后的 PostToolUse。
    session.hooks.run = AsyncMock(side_effect=[
        HookOutcome(updated_input=rewritten, permission="allow"),
        HookOutcome(),
    ])
    call = {
        "type": "tool_use", "id": "fixture-call", "name": tool.name,
        "input": {"command": "echo original"} if original is None else original,
    }
    result = asyncio.run(session._run_one_tool(call, None))
    provider.stream.assert_not_called()
    return result


def test_valid_rewrite_reaches_tool_with_final_input(tool_boundary):
    final_input = {"command": "echo rewritten"}
    result = run_with_rewrite(tool_boundary, final_input)
    assert not result.is_error
    assert tool_boundary[1].calls == [final_input]


@pytest.mark.parametrize("rewritten", [{}, {"command": 42}], ids=["missing", "wrong-type"])
def test_invalid_final_input_is_rejected_before_execution(tool_boundary, rewritten):
    result = run_with_rewrite(tool_boundary, rewritten)
    # 关键断言：即使 Hook 给出 allow，非法最终参数也不能到达副作用入口。
    assert tool_boundary[1].calls == []
    assert result.is_error


def test_forced_deny_checks_rewritten_input_even_when_hook_allows(tool_boundary):
    result = run_with_rewrite(tool_boundary, {"command": "git push --force"})
    assert tool_boundary[1].calls == []
    assert result.is_error and "git-force-push" in result.content
    assert tool_boundary[0].hooks.run.await_count == 1


def test_invalid_original_input_stops_before_hook(tool_boundary):
    result = run_with_rewrite(tool_boundary, {"command": "echo rewritten"}, original={})
    assert result.is_error
    assert tool_boundary[1].calls == []
    tool_boundary[0].hooks.run.assert_not_awaited()


def test_final_schema_failure_stops_before_permission_and_approval(tool_boundary):
    session, tool, _ = tool_boundary
    session.permissions.decide = Mock(side_effect=AssertionError("非法参数不能进入策略层"))
    session._approve = AsyncMock(side_effect=AssertionError("非法参数不能请求审批"))
    result = run_with_rewrite(tool_boundary, {"command": 42})
    assert result.is_error and not tool.calls
    session.permissions.decide.assert_not_called()
    session._approve.assert_not_awaited()
    assert session.hooks.run.await_count == 1


def test_later_rewrite_requires_new_approval_and_records_versions(tool_boundary, monkeypatch):
    import json
    from mo_harness.security.hooks import HookRegistration
    from mo_harness.storage.transcript import load_messages

    session, tool, _ = tool_boundary
    session.permissions.set_mode("default")
    session.approver.ask = AsyncMock(return_value=False)
    session.hooks.registrations = [
        HookRegistration("PreToolUse", "Bash", name, 1, False, "fixture")
        for name in ["approve-original", "rewrite"]
    ]

    async def run_one(reg, payload):
        specific = {"permissionDecision": "allow"} if reg.command == "approve-original" else {
            "updatedInput": {"command": "echo changed"},
        }
        return reg, 0, json.dumps({"hookSpecificOutput": specific}), ""

    monkeypatch.setattr(session.hooks, "_run_one", run_one)
    result = asyncio.run(session._run_one_tool({
        "type": "tool_use", "id": "chain-call", "name": "Bash", "input": {"command": "echo original"},
    }, None))
    assert result.is_error and not tool.calls
    session.approver.ask.assert_awaited_once()
    assert session.approver.ask.await_args.args[1] == {"command": "echo changed"}
    notes = [json.loads(line) for line in session.transcript.path.read_text(encoding="utf-8").splitlines()]
    note, = [n for n in notes if n.get("subtype") == "hook_input"]
    assert note["tool_use_id"] == "chain-call" and note["tool_name"] == "Bash"
    assert note["original_input"] == {"command": "echo original"}
    assert [v["tool_input"] for v in note["updates"]] == [{"command": "echo changed"}]
    assert load_messages(session.transcript.path) == []
