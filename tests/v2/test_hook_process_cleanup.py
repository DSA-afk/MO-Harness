"""Hook 超时／取消：验证有界回收、异常语义与 Windows 真实进程树。"""

from __future__ import annotations

import asyncio
import ctypes
import json
import os
import subprocess
import sys
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from mo_harness.security import hooks


def engine(tmp_path, registrations=()):
    return hooks.HookEngine(list(registrations), "cleanup-fixture", tmp_path / "transcript", tmp_path)


def registration(timeout=1):
    return hooks.HookRegistration("PreToolUse", "*", "fixture", timeout, False, "fixture")


@pytest.fixture
def windows_process(monkeypatch):
    # 平台对象只替换模块本地引用，虚构 PID 不接触主机进程。
    monkeypatch.setattr(hooks, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(hooks.processes.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    process = SimpleNamespace(pid=43210, returncode=None, kill=Mock(),
                              communicate=AsyncMock(return_value=(b"", b"")),
                              wait=AsyncMock(return_value=1))
    killer = SimpleNamespace(kill=Mock(), wait=AsyncMock(return_value=0))
    spawn = AsyncMock(return_value=killer)
    monkeypatch.setattr(hooks.asyncio, "create_subprocess_exec", spawn)
    return process, killer, spawn


def test_windows_tree_cleanup_drains_pipes_and_waits(windows_process):
    process, killer, spawn = windows_process
    order = []

    async def tree_stopped():
        order.append("tree")
        process.returncode = 1
        return 0

    async def drain():
        order.append("pipes")
        return b"", b""

    async def waited():
        order.append("wait")
        return 1

    killer.wait.side_effect = tree_stopped
    process.communicate.side_effect = drain
    process.wait.side_effect = waited
    assert asyncio.run(hooks._cleanup(process)) == ""
    spawn.assert_awaited_once_with(
        "taskkill", "/PID", "43210", "/T", "/F",
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        creationflags=0x08000000,
    )
    assert order == ["tree", "pipes", "wait"]
    process.kill.assert_not_called()


@pytest.mark.parametrize("failure", [FileNotFoundError("missing"), PermissionError("denied")])
def test_taskkill_start_failure_keeps_diagnostic_after_fallback(windows_process, failure):
    process, _, spawn = windows_process
    spawn.side_effect = failure
    message = asyncio.run(hooks._cleanup(process))
    assert "无法启动 taskkill" in message
    process.kill.assert_called_once_with()
    process.communicate.assert_awaited_once_with()
    process.wait.assert_awaited_once_with()


@pytest.mark.parametrize("code", [1, 128])
def test_taskkill_failure_is_not_hidden_by_main_process_fallback(windows_process, code):
    process, killer, _ = windows_process
    killer.wait.return_value = code
    assert f"taskkill 退出码为 {code}" in asyncio.run(hooks._cleanup(process))
    process.kill.assert_called_once_with()
    process.wait.assert_awaited_once_with()


def test_taskkill_deadline_also_reaps_the_cleanup_helper(windows_process):
    process, killer, _ = windows_process
    killer.wait.side_effect = [TimeoutError(), 1]
    assert "taskkill 未完成" in asyncio.run(hooks._cleanup(process))
    killer.kill.assert_called_once_with()
    assert killer.wait.await_count == 2
    process.kill.assert_called_once_with()
    process.wait.assert_awaited_once_with()


def test_all_cleanup_waits_have_deadlines_even_when_every_process_hangs(windows_process, monkeypatch):
    async def scenario():
        process, killer, _ = windows_process
        deadlines = []
        real_wait_for = asyncio.wait_for

        async def bounded(awaitable, timeout):
            deadlines.append(timeout)
            return await real_wait_for(awaitable, .01)

        async def hangs():
            await asyncio.Future()

        killer.wait.side_effect = hangs
        process.communicate.side_effect = hangs
        process.wait.side_effect = hangs
        monkeypatch.setattr(hooks.asyncio, "wait_for", bounded)
        message = await real_wait_for(hooks._cleanup(process), 1)
        assert deadlines == [5.0, 2.0, 2.0, 2.0]
        assert all(part in message for part in ["taskkill 未完成", "taskkill 回收失败", "管道回收失败", "主进程回收失败"])
        killer.kill.assert_called_once_with()
        process.kill.assert_called_once_with()

    asyncio.run(scenario())


def test_exited_shell_pid_is_not_passed_to_taskkill(windows_process):
    process, _, spawn = windows_process
    process.returncode = 0
    assert "Shell 已退出" in asyncio.run(hooks._cleanup(process))
    spawn.assert_not_awaited()
    process.kill.assert_not_called()
    process.wait.assert_awaited_once_with()


def test_fallback_permission_and_pipe_errors_remain_visible(windows_process):
    process, killer, _ = windows_process
    killer.wait.return_value = 1
    process.kill.side_effect = PermissionError("denied")
    process.communicate.side_effect = TimeoutError()
    process.wait.side_effect = TimeoutError()
    message = asyncio.run(hooks._cleanup(process))
    assert all(part in message for part in ["taskkill 退出码", "停止主进程失败", "管道回收失败", "主进程回收失败"])
    process.wait.assert_awaited_once_with()


def test_posix_retains_sigkill_group_then_drains_and_waits(monkeypatch):
    monkeypatch.setattr(hooks, "os", SimpleNamespace(name="posix"))
    kill = Mock()
    monkeypatch.setattr(hooks, "_kill", kill)
    process = SimpleNamespace(communicate=AsyncMock(return_value=(b"", b"")), wait=AsyncMock())
    assert asyncio.run(hooks._cleanup(process)) == ""
    kill.assert_called_once_with(process)
    process.communicate.assert_awaited_once_with()
    process.wait.assert_awaited_once_with()


@pytest.mark.parametrize("initial_timeout", [False, True])
def test_repeated_cancel_waits_for_cleanup_and_preserves_cancel_message(tmp_path, monkeypatch, initial_timeout):
    async def scenario():
        started, cleaning, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def communicate(owned, payload, *, limit):
            assert owned is process
            started.set()
            if initial_timeout:
                raise TimeoutError()
            await asyncio.Future()

        process = SimpleNamespace(pid=43210, communicate=communicate)
        monkeypatch.setattr(hooks.asyncio, "create_subprocess_shell", AsyncMock(return_value=process))
        # 当前采集入口已替代 communicate；保留重复取消与最初消息的原断言。
        monkeypatch.setattr(hooks.processes, "communicate_bounded", communicate)

        async def cleanup(owned):
            assert owned is process
            cleaning.set()
            await release.wait()
            return ""

        monkeypatch.setattr(hooks, "_cleanup", cleanup)
        task = asyncio.create_task(engine(tmp_path)._run_one(registration(), {}))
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

    asyncio.run(scenario())


@pytest.mark.parametrize("cancelled", [False, True])
def test_cleanup_failure_is_visible_without_replacing_original_outcome(tmp_path, monkeypatch, caplog, cancelled):
    error = asyncio.CancelledError("original") if cancelled else TimeoutError()
    process = SimpleNamespace(pid=43210, communicate=AsyncMock(side_effect=error))
    monkeypatch.setattr(hooks.asyncio, "create_subprocess_shell", AsyncMock(return_value=process))
    monkeypatch.setattr(hooks.processes, "communicate_bounded", AsyncMock(side_effect=error))
    monkeypatch.setattr(hooks, "_cleanup", AsyncMock(return_value="fixture cleanup failure"))
    runner = engine(tmp_path, [registration()])
    if cancelled:
        with pytest.raises(asyncio.CancelledError, match="original"):
            asyncio.run(runner.run("PreToolUse"))
    else:
        outcome = asyncio.run(runner.run("PreToolUse"))
        assert len(outcome.notices) == 1
        assert "运行超时" in outcome.notices[0] and "进程清理未完成" in outcome.notices[0]
    assert "fixture cleanup failure" in caplog.text


def windows_kernel():
    # 用句柄等待本用例记录的进程对象，避免仅查询可能复用的 PID。
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel.WaitForSingleObject.restype = ctypes.c_uint32
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    return kernel


@pytest.mark.skipif(os.name != "nt", reason="需要 Windows 原生 Shell、taskkill 和进程句柄")
@pytest.mark.parametrize("cancelled", [False, True], ids=["timeout", "cancel"])
def test_real_windows_hook_stops_shell_parent_child_and_grandchild(tmp_path, monkeypatch, cancelled):
    async def scenario():
        folder = tmp_path / "hook scripts"
        folder.mkdir()
        marker = folder / "pids.json"
        script = folder / "process tree.py"
        # 持续输出保持在 8 MiB 内，让本用例验证超时／取消，而非先触发输出超限。
        leaf = "import os,time; b=b'x'*4096\nwhile True: os.write(1,b); time.sleep(.02)"
        child = (
            "import json,os,subprocess,sys,time; "
            f"p=subprocess.Popen([sys.executable,'-I','-B','-c',{leaf!r}]); "
            f"open({str(marker)!r},'w').write(json.dumps([os.getppid(),os.getpid(),p.pid])); "
            "time.sleep(60)"
        )
        script.write_text(
            "import subprocess,sys,time\n"
            "sys.stdin.read()\n"
            f"subprocess.Popen([sys.executable,'-I','-B','-c',{child!r}])\n"
            "time.sleep(60)\n", encoding="utf-8",
        )
        kernel = windows_kernel()
        owned = {}

        def track(pid):
            if pid not in owned:
                handle = kernel.OpenProcess(0x00100000, False, pid)
                assert handle, ctypes.WinError(ctypes.get_last_error())
                owned[pid] = handle

        real_spawn = asyncio.create_subprocess_shell
        spawned = []

        async def spawn(*args, **kwargs):
            process = await real_spawn(*args, **kwargs)
            spawned.append(process)
            track(process.pid)
            return process

        monkeypatch.setattr(hooks.asyncio, "create_subprocess_shell", spawn)
        reg = hooks.HookRegistration("PreToolUse", "*", subprocess.list2cmdline(
            [sys.executable, "-I", "-B", str(script)]), 30 if cancelled else 3, False, "fixture")
        task = asyncio.create_task(engine(tmp_path)._run_one(reg, {"fixture": "中文"}))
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
            assert len(pids) == 3, "临时进程树未在限定时间内就绪"
            pids.insert(0, spawned[0].pid)
            assert len(set(pids)) == 4
            for pid in pids:
                track(pid)
            if cancelled:
                task.cancel("real-hook-cancel")
                with pytest.raises(asyncio.CancelledError, match="real-hook-cancel"):
                    await asyncio.wait_for(task, 15)
            else:
                result = await asyncio.wait_for(task, 15)
                assert result == (reg, None, "", "运行超时，已等待 3 秒")
            assert spawned[0].returncode is not None
            # 产品清理返回时即核对四个原始句柄；断言在夹具兜底清理之前。
            assert [kernel.WaitForSingleObject(owned[pid], 0) for pid in pids] == [0] * 4
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            # 仅兜底本次拥有的 PID，句柄若已退出则不再向可能复用的 PID 发命令。
            for pid, handle in owned.items():
                if kernel.WaitForSingleObject(handle, 0) == 258:
                    await asyncio.to_thread(subprocess.run,
                        ["taskkill", "/PID", str(pid), "/T", "/F"],
                        capture_output=True, timeout=5, check=False,
                        creationflags=subprocess.CREATE_NO_WINDOW)
            for handle in owned.values():
                kernel.CloseHandle(handle)

    asyncio.run(scenario())
