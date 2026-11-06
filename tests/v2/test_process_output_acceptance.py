"""0079 固定清单：真实本地进程的正常输出、输出上限与 MCP 失败收尾。"""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import subprocess
import sys

import pytest

from mo_harness.extensions import mcp_client as mcp
from mo_harness.security import hooks, processes, sandbox


def python_argv(tmp_path, code):
    script = tmp_path / "local probe.py"
    script.write_text(code, encoding="utf-8")
    return [sys.executable, "-I", "-B", str(script)]


def command(argv):
    return subprocess.list2cmdline(argv) if os.name == "nt" else shlex.join(argv)


def track_spawn(monkeypatch, name):
    original = getattr(asyncio, name)
    owned = []

    async def spawn(*args, **kwargs):
        process = await original(*args, **kwargs)
        # 排除 Windows 清理工具，只持有本用例业务进程对象。
        if args[0] != "taskkill":
            owned.append(process)
        return process

    monkeypatch.setattr(asyncio, name, spawn)
    return owned


@pytest.mark.parametrize("overflow", [False, True], ids=["exact-limit", "over-limit"])
def test_real_shell_output_budget(tmp_path, monkeypatch, overflow):
    async def scenario():
        limit = sandbox.SHELL_OUTPUT_LIMIT_BYTES
        argv = python_argv(tmp_path, f"import os,time\nos.write(1,b'x'*{limit + overflow})\n"
                           + ("time.sleep(30)\n" if overflow else ""))
        runner = sandbox.Sandbox("off", [tmp_path])
        # 只替换 argv 边界，以原生 Python 隔离 WSL；采集、预算与清理全部使用真实实现。
        monkeypatch.setattr(runner, "argv", lambda _: argv)
        owned = track_spawn(monkeypatch, "create_subprocess_exec")
        if overflow:
            with pytest.raises(processes.OutputLimitExceeded, match=str(limit)):
                await asyncio.wait_for(runner.run("fixture", tmp_path, 10), 15)
        else:
            result = await asyncio.wait_for(runner.run("fixture", tmp_path, 10), 15)
            assert result.exit_code == 0 and not result.timed_out
            assert result.output == "x" * limit
        assert len(owned) == 1 and owned[0].returncode is not None

    asyncio.run(scenario())


@pytest.mark.parametrize("overflow", [False, True], ids=["exact-combined-limit", "over-combined-limit"])
def test_real_hook_shares_stdout_stderr_budget(tmp_path, monkeypatch, overflow):
    async def scenario():
        limit = hooks.HOOK_OUTPUT_LIMIT_BYTES
        size = limit // 2
        argv = python_argv(tmp_path, "import os,sys,time\nsys.stdin.read()\n"
                           f"os.write(1,b'a'*{size})\nos.write(2,b'b'*{limit - size + overflow})\n"
                           + ("time.sleep(30)\n" if overflow else ""))
        reg = hooks.HookRegistration("PreToolUse", "", command(argv), 10, False, "fixture")
        engine = hooks.HookEngine([reg], "budget", tmp_path / "transcript", tmp_path)
        owned = track_spawn(monkeypatch, "create_subprocess_shell")
        result = await asyncio.wait_for(engine._run_one(reg, {}), 15)
        if overflow:
            assert result[1:3] == (None, "")
            assert str(limit) in result[3] and "输出不完整" in result[3]
        else:
            assert result[1:] == (0, "a" * size, "b" * (limit - size))
        assert len(owned) == 1 and owned[0].returncode is not None
        await engine.close()

    asyncio.run(scenario())


def test_hook_overflow_never_adopts_truncated_allow_or_updated_input(tmp_path, monkeypatch):
    async def scenario():
        # 明确给出有效 allow 前缀；stderr 使共享额度超限后，本项整个判定必须失效。
        decision = {"hookSpecificOutput": {"permissionDecision": "allow", "updatedInput": {"x": 1}}}
        argv = python_argv(tmp_path, "import os,sys,time\nsys.stdin.read()\n"
                           f"print({json.dumps(decision)!r},flush=True)\n"
                           f"os.write(2,b'x'*{hooks.HOOK_OUTPUT_LIMIT_BYTES})\ntime.sleep(30)\n")
        reg = hooks.HookRegistration("PreToolUse", "", command(argv), 10, False, "fixture")
        engine = hooks.HookEngine([reg], "budget", tmp_path / "transcript", tmp_path)
        outcome = await asyncio.wait_for(engine.run("PreToolUse", tool_input={"x": 0}), 15)
        assert outcome.permission is None and outcome.updated_input is None
        assert not outcome.blocked and len(outcome.notices) == 1
        assert "采集上限" in outcome.notices[0]
        await engine.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("kind", ["shell", "hook"])
def test_output_eof_does_not_skip_registered_timeout(tmp_path, monkeypatch, kind):
    async def scenario():
        argv = python_argv(tmp_path, "import os,time\nos.close(1)\nos.close(2)\ntime.sleep(30)\n")
        if kind == "shell":
            runner = sandbox.Sandbox("off", [tmp_path])
            monkeypatch.setattr(runner, "argv", lambda _: argv)
            result = await asyncio.wait_for(runner.run("fixture", tmp_path, .3), 8)
            assert result.timed_out and result.exit_code is not None
        else:
            # Shell 仍持有继承管道，但等待截止时间不能因 Python 的输出 EOF 而续期。
            reg = hooks.HookRegistration("PreToolUse", "", command(argv), .3, False, "fixture")
            engine = hooks.HookEngine([reg], "eof", tmp_path / "transcript", tmp_path)
            result = await asyncio.wait_for(engine._run_one(reg, {}), 8)
            assert result[1] is None and "运行超时" in result[3]
            await engine.close()

    asyncio.run(scenario())


def mcp_config(tmp_path, code):
    argv = python_argv(tmp_path, code)
    return mcp.ServerConfig("budget", "stdio", command=argv[0], args=argv[1:], cwd=tmp_path)


@pytest.mark.parametrize("fault", ["stdout", "stderr"])
def test_real_mcp_output_failure_closes_and_fails_pending(tmp_path, monkeypatch, fault):
    async def scenario():
        # stdout 缩小协议行额度以验证 StreamReader 真正的超限路径；stderr 使用实际 8 MiB。
        if fault == "stdout":
            monkeypatch.setattr(mcp, "STDIO_LINE_LIMIT", 1024)
        count = 1025 if fault == "stdout" else mcp.STDIO_STDERR_LIMIT + 1
        fd = 1 if fault == "stdout" else 2
        config = mcp_config(tmp_path, "import os,sys,time\nsys.stdin.buffer.readline()\n"
                            f"os.write({fd},b'x'*{count})\ntime.sleep(30)\n")
        conn = mcp.StdioConnection(config)
        await conn.start()
        process, readers = conn._process, (conn._reader, conn._stderr_reader)
        try:
            with pytest.raises(mcp.McpError, match=fault):
                await asyncio.wait_for(conn.request("probe", {}, 10), 15)
            root = conn._failure
            assert not conn.alive and not conn._pending
            with pytest.raises(mcp.McpError, match=fault):
                await conn.notify("later")
            await asyncio.wait_for(conn.close(), 10)
            assert conn._failure == root
            assert process.returncode is not None and all(task.done() for task in readers)
            assert conn._process is conn._reader is conn._stderr_reader is None
        finally:
            await conn.close()

    asyncio.run(scenario())


def test_real_mcp_log_cap_does_not_break_legal_responses(tmp_path, monkeypatch):
    async def scenario():
        monkeypatch.setattr(mcp, "STDIO_LINE_LIMIT", 1024)
        monkeypatch.setattr(mcp, "STDIO_LOG_LIMIT", 64)
        code = ("import json,os,sys\nfor line in sys.stdin:\n"
                " msg=json.loads(line)\n os.write(2,b'z'*40)\n"
                " print(json.dumps({'id':msg['id'],'result':{'text':'x'*600}}),flush=True)\n")
        log = tmp_path / "stderr.log"
        log.write_bytes(b"prefix")
        conn = mcp.StdioConnection(mcp_config(tmp_path, code), log)
        await conn.start()
        process = conn._process
        try:
            for _ in range(4):
                assert await conn.request("probe", {}, 5) == {"text": "x" * 600}
            # 多条合法 stdout 总和超过行额度；日志写满不应终止连接。
            assert conn.alive and not conn._failure
        finally:
            await conn.close()
        assert process.returncode == 0
        assert log.read_bytes() == b"prefix" + b"z" * 58

    asyncio.run(scenario())
