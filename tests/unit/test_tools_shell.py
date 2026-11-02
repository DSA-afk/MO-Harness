"""Bash 工具的参数、结果、取消传播及真实 Shell 调用契约。"""

import asyncio
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from mo_harness.security import sandbox
from mo_harness.tools.base import ToolContext
from mo_harness.tools.shell import Bash


@pytest.fixture
def ctx(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    return ToolContext(project, tmp_path / "scratch", sandbox.Sandbox("off", []))


def run(ctx, **tool_input):
    return asyncio.run(Bash().run(tool_input, ctx))


@pytest.mark.parametrize(
    "timeout, seconds",
    [(None, 120.0), (0, 120.0), (1500, 1.5), (600_000, 600.0), (700_000, 600.0), (-1, -0.001)],
)
def test_timeout_default_upper_bound_and_unit_conversion(ctx, monkeypatch, timeout, seconds):
    boundary = AsyncMock(return_value=sandbox.ShellResult(0, "ok"))
    monkeypatch.setattr(ctx.sandbox, "run", boundary)
    arguments = {} if timeout is None else {"timeout": timeout}
    result = run(ctx, command="original-command", description="仅用于说明", **arguments)
    boundary.assert_awaited_once_with("original-command", ctx.cwd, seconds)
    assert result.content == "ok" and not result.is_error


@pytest.mark.parametrize(
    "shell_result, content, is_error",
    [
        (sandbox.ShellResult(0, "  hello \n"), "  hello", False),
        (sandbox.ShellResult(0, " \n\t"), "(无输出)", False),
        (sandbox.ShellResult(7, "  failed \n"), "failed\n[退出码 7]", True),
        (sandbox.ShellResult(7, ""), "[退出码 7]", True),
        (sandbox.ShellResult(None, ""), "[退出码 None]", True),
        (sandbox.ShellResult(0, " before \n", True), " before\n[在 2000 毫秒后超时，进程已终止]", True),
        (sandbox.ShellResult(9, "", True), "[在 2000 毫秒后超时，进程已终止]", True),
    ],
)
def test_result_branch_priority_whitespace_and_chinese_feedback(ctx, monkeypatch, shell_result, content, is_error):
    monkeypatch.setattr(ctx.sandbox, "run", AsyncMock(return_value=shell_result))
    result = run(ctx, command="original-command", timeout=2000)
    assert result.content == content
    assert result.is_error is is_error


@pytest.mark.parametrize("kind", ["success", "failure", "timeout"])
def test_all_nonempty_result_branches_use_real_cap_and_preserve_complete_text(ctx, monkeypatch, kind):
    ctx.output_cap = 2
    output = "甲乙丙丁戊\n"
    shell_result = sandbox.ShellResult(7 if kind == "failure" else 0, output, kind == "timeout")
    monkeypatch.setattr(ctx.sandbox, "run", AsyncMock(return_value=shell_result))
    result = run(ctx, command="original-command", timeout=2000)
    spill = Path(result.content.rsplit("完整文本已保存至 ", 1)[1].removesuffix("]"))
    expected = "甲乙丙丁戊"
    if kind == "failure":
        expected += "\n[退出码 7]"
    elif kind == "timeout":
        expected += "\n[在 2000 毫秒后超时，进程已终止]"
    assert result.content.startswith("甲乙\n\n[输出已截断至 2 个字符")
    assert spill.parent == ctx.scratch
    assert spill.read_text(encoding="utf-8") == expected
    assert result.is_error is (kind != "success")


@pytest.mark.parametrize("error", [OSError("测试进程创建失败"), RuntimeError("测试执行失败")])
def test_sandbox_exceptions_propagate_without_becoming_tool_results(ctx, monkeypatch, error):
    monkeypatch.setattr(ctx.sandbox, "run", AsyncMock(side_effect=error))
    with pytest.raises(type(error)) as raised:
        run(ctx, command="original-command")
    assert raised.value is error


def test_cancellation_reaches_the_pending_sandbox_call(ctx, monkeypatch):
    async def scenario():
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def pending(*args, **kwargs):
            started.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        monkeypatch.setattr(ctx.sandbox, "run", pending)
        task = asyncio.create_task(Bash().run({"command": "original-command"}, ctx))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert cancelled.is_set()

    asyncio.run(scenario())


@pytest.fixture
def real_ctx(ctx, tmp_path, monkeypatch):
    # 只记录实际启动的 bash 进程，不替换 argv、进程对象或 Sandbox.run。
    launch = sandbox.asyncio.create_subprocess_exec
    processes = []

    async def tracked_launch(*args, **kwargs):
        process = await launch(*args, **kwargs)
        if args and args[0] == "bash":
            processes.append(process)
        return process

    monkeypatch.setattr(sandbox.asyncio, "create_subprocess_exec", tracked_launch)
    yield ctx
    (tmp_path / "bash-pids.json").write_text(
        json.dumps([process.pid for process in processes]), encoding="utf-8"
    )
    assert all(process.returncode is not None for process in processes)


@pytest.mark.parametrize(
    "command, content, is_error",
    [
        (
            "printf 'out-1\\nout-2\\n'; printf 'err-1\\nerr-2\\n' >&2; exit 7",
            "out-1\nout-2\nerr-1\nerr-2\n[退出码 7]",
            True,
        ),
        (":", "(无输出)", False),
    ],
)
def test_real_bash_combines_streams_and_handles_exit_status_or_no_output(real_ctx, command, content, is_error):
    result = run(real_ctx, command=command)
    if is_error:
        rows = result.content.splitlines()
        expected = content.splitlines()
        assert rows[-1] == expected[-1]
        # 合并输出包含每一行且不重复，并保留各流内部顺序；不假定跨流先后。
        assert sorted(rows[:-1]) == sorted(expected[:-1])
        assert [row for row in rows if row.startswith("out-")] == ["out-1", "out-2"]
        assert [row for row in rows if row.startswith("err-")] == ["err-1", "err-2"]
    else:
        assert result.content == content
    assert result.is_error is is_error


def test_real_long_output_is_capped_and_spilled(real_ctx):
    # 保留冻结 test_safety 的原命令、阈值和完整文件读回断言。
    real_ctx.output_cap = 200
    result = run(real_ctx, command="seq 1 500")
    assert not result.is_error
    assert "输出已截断至 200 个字符" in result.content
    spill = Path(result.content.rsplit("完整文本已保存至 ", 1)[1].rstrip("]"))
    full = spill.read_text(encoding="utf-8")
    assert full.splitlines()[-1] == "500"
    assert full == "\n".join(str(number) for number in range(1, 501))


def test_real_bash_timeout_returns_partial_output(real_ctx):
    # 原命令与 Windows/POSIX 超时均保持冻结值，不因环境慢而放宽。
    timeout_ms = 5000 if os.name == "nt" else 500
    result = run(real_ctx, command="echo started; sleep 30", timeout=timeout_ms)
    assert result.is_error
    assert "started" in result.content
    assert f"在 {timeout_ms} 毫秒后超时，进程已终止" in result.content
