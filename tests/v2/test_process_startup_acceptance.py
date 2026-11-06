"""0079 固定清单：启动放弃、最终关闭与共用清理的取消语义。"""

from __future__ import annotations

import asyncio
import os
import shlex
import signal
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from mo_harness.extensions import mcp_client as mcp
from mo_harness.security import hooks, processes, sandbox


@pytest.mark.parametrize("kind", ["shell", "hook", "mcp"])
@pytest.mark.parametrize("finish", ["cancel", "close"])
def test_late_real_process_is_cleaned_instead_of_delivered(tmp_path, monkeypatch, kind, finish):
    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()
        script = tmp_path / "late process.py"
        script.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
        argv = [sys.executable, "-I", "-B", str(script)]
        owned = []
        api = "create_subprocess_shell" if kind == "hook" else "create_subprocess_exec"
        original = getattr(asyncio, api)

        async def delayed(*args, **kwargs):
            if args[0] == "taskkill":
                return await original(*args, **kwargs)
            entered.set()
            await release.wait()
            process = await original(*args, **kwargs)
            owned.append(process)
            return process

        monkeypatch.setattr(asyncio, api, delayed)
        if kind == "shell":
            owner = sandbox.Sandbox("off", [tmp_path])
            monkeypatch.setattr(owner, "argv", lambda _: argv)
            call = owner.run("fixture", tmp_path, 10)

            async def close():
                assert await processes.shutdown_startups(owner) == ""
        elif kind == "hook":
            command = subprocess.list2cmdline(argv) if os.name == "nt" else shlex.join(argv)
            reg = hooks.HookRegistration("PreToolUse", "", command, 10, False, "fixture")
            owner = hooks.HookEngine([reg], "late", tmp_path / "transcript", tmp_path)
            call = owner.run("PreToolUse")
            close = owner.close
        else:
            owner = mcp.StdioConnection(mcp.ServerConfig("late", "stdio", command=argv[0], args=argv[1:]))
            call = owner.start()
            close = owner.close

        task = asyncio.create_task(call)
        closing = None
        try:
            await asyncio.wait_for(entered.wait(), 2)
            if finish == "cancel":
                task.cancel("first-startup-cancel")
                await asyncio.sleep(0)
                task.cancel("second-startup-cancel")
            else:
                closing = asyncio.create_task(close())
                # 先等关闭标记建立，再放行迟到的真实启动结果。
                for _ in range(20):
                    if any(r.owner is owner and r.abandoned for r in processes._startups):
                        break
                    await asyncio.sleep(0)
                assert any(r.owner is owner and r.abandoned for r in processes._startups)
            release.set()
            expected = asyncio.CancelledError if finish == "cancel" or kind == "hook" else (
                mcp.McpError if kind == "mcp" else processes.StartupAborted)
            with pytest.raises(expected) as raised:
                await asyncio.wait_for(task, 12)
            if finish == "cancel":
                assert raised.value.args == ("first-startup-cancel",)
            if closing is not None:
                await asyncio.wait_for(closing, 12)
            else:
                await close()
            assert len(owned) == 1 and owned[0].returncode is not None
            assert not any(record.owner is owner for record in processes._startups)
            if kind == "mcp":
                assert owner._process is owner._reader is owner._stderr_reader is None
        finally:
            release.set()
            await asyncio.gather(task, *([closing] if closing is not None else []), return_exceptions=True)
            # 产品断言在兜底前完成；失败时仅回收本用例实际取得的进程对象。
            for process in owned:
                if process.returncode is None:
                    process.kill()
                    await asyncio.wait_for(process.wait(), 5)

    asyncio.run(scenario())


def test_repeated_cancellation_waits_for_all_cleanup_and_preserves_first_message():
    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()
        seen = []

        async def first():
            entered.set()
            await release.wait()
            seen.append("first")
            raise RuntimeError("first-close-error")

        async def second():
            seen.append("second")

        task = asyncio.create_task(processes.run_cleanup(first, second))
        await entered.wait()
        task.cancel("original-cancel")
        await asyncio.sleep(0)
        task.cancel("later-cancel")
        await asyncio.sleep(0)
        assert not task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError, match="original-cancel") as raised:
            await task
        assert seen == ["first", "second"]
        assert any("first-close-error" in note for note in raised.value.__notes__)

    asyncio.run(scenario())


def test_business_error_remains_primary_when_all_cleanup_steps_fail():
    async def scenario():
        seen = []

        async def close():
            seen.append("close")
            raise RuntimeError("close-error")

        original = ValueError("business-error")
        with pytest.raises(ValueError) as raised:
            async with processes.cleanup_on_exit(close, close):
                raise original
        assert raised.value is original and seen == ["close", "close"]
        assert any("close-error" in note for note in original.__notes__)

    asyncio.run(scenario())


@pytest.mark.parametrize("outcome", ["missing", "nonzero", "exited"])
def test_windows_taskkill_keeps_diagnostics_without_reusing_exited_pid(monkeypatch, outcome):
    async def scenario():
        from unittest.mock import AsyncMock

        process = SimpleNamespace(pid=43210, returncode=0 if outcome == "exited" else None)
        spawn = AsyncMock(side_effect=FileNotFoundError("fixture-missing")) if outcome == "missing" else (
            AsyncMock(return_value=SimpleNamespace(wait=AsyncMock(return_value=128))))
        monkeypatch.setattr(processes.asyncio, "create_subprocess_exec", spawn)
        monkeypatch.setattr(processes.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
        result = await processes.taskkill_tree(process)
        if outcome == "exited":
            spawn.assert_not_awaited()
            assert "主进程已退出" in result
        elif outcome == "missing":
            assert "无法启动 taskkill" in result and "fixture-missing" in result
        else:
            assert "128" in result
            assert spawn.call_args.args == ("taskkill", "/PID", "43210", "/T", "/F")

    asyncio.run(scenario())


def test_posix_group_escalates_even_after_leader_exits(monkeypatch):
    async def scenario():
        process = SimpleNamespace(pid=43210, returncode=0)
        signals, active = [], [True]

        def killpg(pid, sig):
            assert pid == process.pid
            if sig:
                signals.append(sig)
                if sig == signal.SIGKILL:
                    active[0] = False
            elif not active[0]:
                raise ProcessLookupError()

        # 只模拟 POSIX 信号，不向 Windows 或任何真实 PID 发信号。
        monkeypatch.setattr(processes.os, "killpg", killpg, raising=False)
        monkeypatch.setattr(processes.signal, "SIGKILL", 9, raising=False)
        assert await processes.stop_posix_group(process, term_timeout=.01, kill_timeout=.1) == ""
        assert signals == [signal.SIGTERM, signal.SIGKILL]

    asyncio.run(scenario())


def test_exited_main_with_open_output_fails_and_keeps_incomplete_marker():
    async def scenario():
        class OwnedProcess:
            returncode = 0
            stdin = None
            stderr = None

        process = OwnedProcess()
        process.stdout = asyncio.StreamReader()
        process.stdout.feed_data(b"partial")
        close = Mock(side_effect=process.stdout.feed_eof)
        process._transport = SimpleNamespace(get_pipe_transport=lambda fd: SimpleNamespace(close=close) if fd == 1 else None)
        with pytest.raises(processes.OutputDrainTimeout):
            await processes.communicate_bounded(process, None, limit=1024)
        first = processes.close_output_pipes(process)
        assert process.stdout.at_eof() and close.called
        assert "无法确认后代已退出" in first
        # 重试时本地 EOF 不得抹掉首次输出不完整的事实。
        assert processes.close_output_pipes(process) == first
        assert not [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]

    asyncio.run(scenario())
