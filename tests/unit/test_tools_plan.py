"""ExitPlanMode 的归一化、等待回调、结果与异常边界。"""

import asyncio
from unittest.mock import AsyncMock

import pytest

from mo_harness.security.permissions import MODES, Permissions
from mo_harness.security.sandbox import Sandbox
from mo_harness.tools.base import ToolContext
from mo_harness.tools.plan import ExitPlanMode


@pytest.fixture
def ctx(tmp_path):
    return ToolContext(tmp_path, tmp_path / "scratch", Sandbox("off", []))


def run(ctx, plan):
    return asyncio.run(ExitPlanMode().run({"plan": plan}, ctx))


def test_spec_preserves_plan_schema_and_chinese_approval_instructions():
    assert ExitPlanMode().spec() == {
        "name": "ExitPlanMode",
        "description": (
            "在规划模式中，将已完成的计划（Markdown）提交给用户审批。"
            "批准后退出规划模式，编辑工具恢复可用；"
            "拒绝后保持规划模式并修改计划。仅在计划完成时调用。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "plan": {"type": "string", "description": "Markdown 格式的计划"}
            },
            "required": ["plan"],
        },
    }


@pytest.mark.parametrize(
    "tool_input, error",
    [
        ({}, "缺少必需参数：plan"),
        ({"plan": None}, "参数 plan 必须为 string 类型"),
        ({"plan": 42}, "参数 plan 必须为 string 类型"),
        ({"plan": ""}, None),
    ],
)
def test_top_level_check_is_separate_from_empty_plan_validation(tool_input, error):
    assert ExitPlanMode().check(tool_input) == error


@pytest.mark.parametrize("plan", ["", "   ", "\t\r\n\u3000"])
def test_empty_plan_is_rejected_before_callback(ctx, plan):
    handler = AsyncMock(return_value=True)
    ctx.plan_handler = handler
    result = run(ctx, plan)
    assert result.content == "计划为空" and result.is_error
    handler.assert_not_awaited()


def test_empty_plan_precedes_missing_handler_and_nonempty_plan_requires_handler(ctx):
    assert ctx.plan_handler is None
    empty = run(ctx, " \n")
    assert empty.content == "计划为空" and empty.is_error
    unavailable = run(ctx, "计划")
    assert unavailable.content == "当前会话无法展示计划" and unavailable.is_error


@pytest.mark.parametrize("approved", [True, False, 1, None])
def test_callback_receives_trimmed_markdown_and_truthiness_selects_exact_result(ctx, approved):
    plan = "# 计划\n\n1. 保留内部空白  \n2. 执行"
    handler = AsyncMock(return_value=approved)
    ctx.plan_handler = handler
    shared = ctx.todos
    item = {"content": "原任务", "status": "pending"}
    shared.append(item)
    ctx.output_cap = 1

    result = run(ctx, " \t\n" + plan + "\n\u3000")
    handler.assert_awaited_once_with(plan)
    if approved:
        assert result.content == "用户已批准计划，规划模式已关闭，可以开始执行。"
        assert not result.is_error
    else:
        assert result.content == (
            "用户已拒绝计划，仍处于规划模式。请询问需要调整的内容，或修改计划。"
        )
        assert result.is_error
    assert ctx.plan_handler is handler
    assert ctx.todos is shared and ctx.todos == [item] and ctx.todos[0] is item
    assert not ctx.scratch.exists()


@pytest.mark.parametrize("value, normalized", [(42, "42"), (None, "None")])
def test_direct_run_keeps_str_conversion_even_if_top_level_check_would_reject(ctx, value, normalized):
    handler = AsyncMock(return_value=True)
    ctx.plan_handler = handler
    assert ExitPlanMode().check({"plan": value}) == "参数 plan 必须为 string 类型"
    result = run(ctx, value)
    handler.assert_awaited_once_with(normalized)
    assert not result.is_error


def test_tool_waits_until_the_async_handler_resolves(ctx):
    async def scenario():
        started = asyncio.Event()
        answer = asyncio.get_running_loop().create_future()
        received = []

        async def handler(plan):
            received.append(plan)
            started.set()
            return await answer

        ctx.plan_handler = handler
        task = asyncio.create_task(ExitPlanMode().run({"plan": "  计划  "}, ctx))
        try:
            await started.wait()
            assert received == ["计划"] and not task.done()
            answer.set_result(True)
            result = await task
            assert not result.is_error
            assert result.content == "用户已批准计划，规划模式已关闭，可以开始执行。"
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


@pytest.mark.parametrize("error", [OSError("审批边界失败"), RuntimeError("回调执行失败")])
def test_handler_exception_propagates_as_the_original_object(ctx, error):
    handler = AsyncMock(side_effect=error)
    ctx.plan_handler = handler
    with pytest.raises(type(error)) as raised:
        run(ctx, "  计划  ")
    assert raised.value is error
    handler.assert_awaited_once_with("计划")


def test_cancellation_reaches_pending_handler_and_propagates(ctx):
    async def scenario():
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def handler(plan):
            assert plan == "计划"
            started.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        ctx.plan_handler = handler
        task = asyncio.create_task(ExitPlanMode().run({"plan": "  计划  "}, ctx))
        try:
            await started.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert task.cancelled() and cancelled.is_set()
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


@pytest.mark.parametrize("mode", MODES)
def test_read_only_permission_allows_entry_but_does_not_resolve_approval(ctx, mode):
    tool = ExitPlanMode()
    permissions = Permissions(mode, ctx.cwd)
    handler = AsyncMock(return_value=True)
    ctx.plan_handler = handler
    assert tool.read_only is True
    decision = permissions.decide(tool.name, {"plan": "计划"}, tool.read_only)
    assert decision.verdict == "allow" and decision.reason == ""
    assert permissions.mode == mode
    handler.assert_not_awaited()
