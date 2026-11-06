"""Shell 原版缺陷回归：清理失败、有界等待、重复取消和真实 Windows 进程树。"""

from __future__ import annotations

import asyncio
import ctypes
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from mo_harness.security import sandbox


@pytest.fixture
def windows_process(monkeypatch):
    # 虚构 PID 只交给模拟清理工具，不允许操作主机进程。
    monkeypatch.setattr(sandbox, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(sandbox.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    process = SimpleNamespace(pid=43210, returncode=None, kill=Mock(), wait=AsyncMock(return_value=1))
    killer = SimpleNamespace(kill=Mock(), wait=AsyncMock(return_value=0))
    spawn = AsyncMock(return_value=killer)
    monkeypatch.setattr(sandbox.asyncio, "create_subprocess_exec", spawn)
    return process, killer, spawn


@pytest.mark.parametrize("error", [FileNotFoundError("missing"), PermissionError("denied")])
def test_taskkill_start_error_keeps_tree_failure_and_reaps_main(windows_process, error):
    process, _, spawn = windows_process
    spawn.side_effect = error
    message = asyncio.run(sandbox._kill_group(process))
    assert "无法启动 taskkill" in message
    process.kill.assert_called_once_with()
    process.wait.assert_awaited_once_with()


def test_taskkill_nonzero_is_not_erased_by_main_process_fallback(windows_process):
    process, killer, _ = windows_process
    killer.wait.return_value = 128
    assert "taskkill 退出码为 128" in asyncio.run(sandbox._kill_group(process))
    process.kill.assert_called_once_with()
    process.wait.assert_awaited_once_with()


def test_exited_main_pid_is_not_sent_to_taskkill(windows_process):
    process, _, spawn = windows_process
    process.returncode = 0
    assert "主进程已退出" in asyncio.run(sandbox._kill_group(process))
    spawn.assert_not_awaited()
    process.kill.assert_not_called()
    process.wait.assert_awaited_once_with()


def test_every_windows_wait_is_bounded_even_if_killer_and_main_hang(windows_process, monkeypatch):
    async def scenario():
        process, killer, _ = windows_process
        real_wait_for = asyncio.wait_for
        deadlines = []

        async def bounded(awaitable, timeout):
            deadlines.append(timeout)
            return await real_wait_for(awaitable, .01)

        async def hangs():
            await asyncio.Future()

        killer.wait.side_effect = hangs
        process.wait.side_effect = hangs
        monkeypatch.setattr(sandbox.asyncio, "wait_for", bounded)
        message = await real_wait_for(sandbox._kill_group(process), .3)
        assert deadlines == [5.0, 2.0, 2.0]
        assert all(part in message for part in ["taskkill 未完成", "taskkill 回收失败", "主进程回收失败"])
        killer.kill.assert_called_once_with()
        process.kill.assert_called_once_with()

    asyncio.run(scenario())


def test_posix_exhausted_escalation_reports_incomplete_cleanup(monkeypatch):
    monkeypatch.setattr(sandbox, "os", SimpleNamespace(name="posix", killpg=Mock()))
    monkeypatch.setattr(sandbox.processes, "os", sandbox.os)
    monkeypatch.setattr(sandbox.processes, "signal", SimpleNamespace(SIGTERM=15, SIGKILL=9))
    process = SimpleNamespace(pid=43210, wait=AsyncMock(side_effect=TimeoutError()))
    assert "主进程回收失败" in asyncio.run(sandbox._kill_group(process))
    assert process.wait.await_count == 2


@pytest.mark.parametrize("initial_timeout", [False, True])
def test_repeated_cancel_does_not_interrupt_cleanup(tmp_path, monkeypatch, initial_timeout):
    async def scenario():
        started, cleaning, release, pump_stopped = (asyncio.Event() for _ in range(4))

        async def wait(owned):
            assert owned is process
            started.set()
            if initial_timeout:
                raise TimeoutError()
            await asyncio.Future()

        async def read(size):
            try:
                await asyncio.Future()
            finally:
                pump_stopped.set()

        async def cleanup(process):
            cleaning.set()
            await release.wait()
            return ""

        process = SimpleNamespace(pid=43210, stdout=SimpleNamespace(read=read), wait=wait)
        monkeypatch.setattr(sandbox.asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
        # 本项只模拟等待与树清理；输出 transport 由独立采集／真实进程用例验证。
        monkeypatch.setattr(sandbox.processes, "wait_exit", wait)
        monkeypatch.setattr(sandbox.processes, "close_output_pipes", Mock(return_value=""))
        monkeypatch.setattr(sandbox, "_kill_group", cleanup)
        task = asyncio.create_task(sandbox.Sandbox("off", [tmp_path]).run("fixture", tmp_path, 1))
        try:
            await asyncio.wait_for(started.wait(), 1)
            if not initial_timeout:
                task.cancel("original-cancel")
            await asyncio.wait_for(cleaning.wait(), 1)
            task.cancel("cleanup-cancel")
            await asyncio.sleep(0)
            assert not task.done()
            release.set()
            with pytest.raises(asyncio.CancelledError) as result:
                await task
            assert result.value.args == (("cleanup-cancel",) if initial_timeout else ("original-cancel",))
            assert pump_stopped.is_set()
        finally:
            release.set()
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


@pytest.mark.parametrize("cancelled", [False, True])
def test_cleanup_failure_is_visible_and_output_pump_is_joined(tmp_path, monkeypatch, caplog, cancelled):
    async def scenario():
        stopped = asyncio.Event()

        async def read(size):
            try:
                await asyncio.Future()
            finally:
                stopped.set()

        error = asyncio.CancelledError("original") if cancelled else TimeoutError()
        process = SimpleNamespace(pid=43210, returncode=None, stdout=SimpleNamespace(read=read),
                                  wait=AsyncMock(side_effect=error))
        monkeypatch.setattr(sandbox.asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
        monkeypatch.setattr(sandbox.processes, "wait_exit", AsyncMock(side_effect=error))
        monkeypatch.setattr(sandbox.processes, "close_output_pipes", Mock(return_value=""))
        monkeypatch.setattr(sandbox, "_kill_group", AsyncMock(return_value="fixture tree failure"))
        expected = asyncio.CancelledError if cancelled else RuntimeError
        with pytest.raises(expected, match="original" if cancelled else "进程清理未完成"):
            await sandbox.Sandbox("off", [tmp_path]).run("fixture", tmp_path, 1)
        assert stopped.is_set()
        assert "fixture tree failure" in caplog.text

    asyncio.run(scenario())


def test_cancel_while_draining_output_is_not_swallowed(tmp_path, monkeypatch):
    async def scenario():
        reading = asyncio.Event()

        async def read(size):
            reading.set()
            await asyncio.Future()

        process = SimpleNamespace(pid=43210, returncode=0, stdout=SimpleNamespace(read=read),
                                  wait=AsyncMock(return_value=0))
        monkeypatch.setattr(sandbox.asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
        monkeypatch.setattr(sandbox.processes, "close_output_pipes", Mock(return_value=""))
        cleanup = AsyncMock(return_value="主进程已退出")
        monkeypatch.setattr(sandbox, "_kill_group", cleanup)
        task = asyncio.create_task(sandbox.Sandbox("off", [tmp_path]).run("fixture", tmp_path, 1))
        await asyncio.wait_for(reading.wait(), 1)
        await asyncio.sleep(0)
        task.cancel("drain-cancel")
        with pytest.raises(asyncio.CancelledError, match="drain-cancel"):
            await task
        cleanup.assert_awaited_once_with(process)

    asyncio.run(scenario())


def windows_kernel():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel.WaitForSingleObject.restype = ctypes.c_uint32
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    return kernel


@pytest.mark.skipif(os.name != "nt", reason="验证 Windows 的真实 Bash 和 taskkill 进程树")
@pytest.mark.parametrize("cancelled", [False, True], ids=["timeout", "cancel"])
def test_real_bash_timeout_and_cancel_reap_owned_tree(tmp_path, monkeypatch, cancelled):
    async def scenario():
        # 本机默认 bash 是 WSL 桥接器；这里显式使用已经安装的 Windows Git Bash。
        # 仅替换本测试实例的 Shell 路径，不修改 PATH、WSL 或业务配置。
        git = shutil.which("git")
        if not git:
            pytest.skip("真实 Windows 进程树用例需要已安装的 Git Bash")
        git_bash = Path(git).parent.parent / "bin" / "bash.exe"
        if not git_bash.is_file():
            pytest.skip("未找到 Git 安装目录内的 Windows Bash")
        folder = tmp_path / "shell scripts"
        folder.mkdir()
        marker = folder / "pids.json"
        script = folder / "process tree.py"
        # 持续输出保持在 8 MiB 内；输出超限由单独用例验证，不遮蔽本项超时断言。
        child = "import os,time; b=b'x'*4096\nwhile True: os.write(1,b); time.sleep(.02)"
        script.write_text(
            "import json,os,pathlib,subprocess,sys,time\n"
            f"child=subprocess.Popen([sys.executable,'-I','-B','-c',{child!r}])\n"
            f"pathlib.Path({str(marker)!r}).write_text(json.dumps([os.getpid(),child.pid]))\n"
            "print('shell-tree-ready',flush=True)\ntime.sleep(60)\n", encoding="utf-8",
        )
        runner = sandbox.Sandbox("off", [tmp_path])
        monkeypatch.setattr(runner, "argv", lambda command: [str(git_bash), "-c", command])
        command = shlex.join([sys.executable.replace("\\", "/"), "-I", "-B", script.as_posix()])
        kernel = windows_kernel()
        owned = {}
        spawned = []
        real_spawn = asyncio.create_subprocess_exec

        def track(pid):
            if pid not in owned:
                handle = kernel.OpenProcess(0x00100000, False, pid)
                assert handle, ctypes.WinError(ctypes.get_last_error())
                owned[pid] = handle

        async def spawn(*args, **kwargs):
            process = await real_spawn(*args, **kwargs)
            if args[0] == str(git_bash):
                spawned.append(process)
                track(process.pid)
            return process

        monkeypatch.setattr(sandbox.asyncio, "create_subprocess_exec", spawn)
        task = asyncio.create_task(runner.run(command, tmp_path, 30 if cancelled else 3))
        pids = []
        try:
            deadline = time.monotonic() + 8
            while not pids and not task.done() and time.monotonic() < deadline:
                if marker.exists():
                    try:
                        pids = json.loads(marker.read_text())
                    except json.JSONDecodeError:
                        pass
                await asyncio.sleep(.02)
            assert len(pids) == 2, "真实 Bash 测试进程未就绪"
            for pid in pids:
                track(pid)
            if cancelled:
                task.cancel("real-shell-cancel")
                with pytest.raises(asyncio.CancelledError, match="real-shell-cancel"):
                    await asyncio.wait_for(task, 15)
            else:
                result = await asyncio.wait_for(task, 15)
                assert result.timed_out and "shell-tree-ready" in result.output
                assert result.exit_code is not None and result.exit_code != 0
            assert spawned[0].returncode is not None
            assert all(kernel.WaitForSingleObject(handle, 0) == 0 for handle in owned.values())
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            for pid, handle in owned.items():
                if kernel.WaitForSingleObject(handle, 0) == 258:
                    await asyncio.to_thread(subprocess.run,
                        ["taskkill", "/PID", str(pid), "/T", "/F"],
                        capture_output=True, timeout=5, check=False,
                        creationflags=subprocess.CREATE_NO_WINDOW)
            for handle in owned.values():
                kernel.CloseHandle(handle)

    asyncio.run(scenario())
