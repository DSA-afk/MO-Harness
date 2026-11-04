"""沙箱配置、环境过滤、进程输出及超时/取消清理契约。"""

from __future__ import annotations

import asyncio
import ctypes
import json
import os
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

from mo_harness.security import sandbox


@pytest.mark.parametrize(
    "name",
    ["API_KEY", "APIKEY", "github_token", "MY_SECRET", "PASSWORD", "PASSWD", "CREDENTIALS", "PRIVATE_KEY"],
)
def test_secret_environment_names_are_filtered_without_mutating_parent(monkeypatch, name):
    parent = {"PATH": "测试路径", "PLAIN_SETTING": "保留", name: "虚构密钥"}
    monkeypatch.setattr(sandbox, "os", SimpleNamespace(environ=parent))
    assert sandbox.scrubbed_env() == {"PATH": "测试路径", "PLAIN_SETTING": "保留"}
    assert parent[name] == "虚构密钥"


def test_explicit_secret_names_and_keep_priority_preserve_original_contract(monkeypatch):
    parent = {"MODEL_AUTH": "虚构凭证", "FRED_API_KEY": "显式保留", "GITHUB_TOKEN": "过滤", "PATH": "路径"}
    monkeypatch.setattr(sandbox, "os", SimpleNamespace(environ=parent))
    env = sandbox.scrubbed_env(
        frozenset({"MODEL_AUTH", "FRED_API_KEY"}), keep=frozenset({"FRED_API_KEY"})
    )
    assert env == {"FRED_API_KEY": "显式保留", "PATH": "路径"}
    assert parent["MODEL_AUTH"] == "虚构凭证"


def test_bwrap_probe_does_not_spawn_when_binary_is_missing(monkeypatch):
    monkeypatch.setattr(sandbox.shutil, "which", lambda name: None)
    run = Mock(side_effect=AssertionError("缺少程序时不应创建进程"))
    monkeypatch.setattr(sandbox.subprocess, "run", run)
    assert sandbox.bwrap_works() is False
    run.assert_not_called()


@pytest.mark.parametrize("returncode", [0, 1])
def test_bwrap_probe_checks_real_capability_with_bounded_probe(monkeypatch, returncode):
    monkeypatch.setattr(sandbox.shutil, "which", lambda name: "/fake/bwrap")
    run = Mock(return_value=SimpleNamespace(returncode=returncode))
    monkeypatch.setattr(sandbox.subprocess, "run", run)
    assert sandbox.bwrap_works() is (returncode == 0)
    run.assert_called_once_with(
        ["/fake/bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "true"],
        capture_output=True, timeout=10, check=False,
    )


@pytest.mark.parametrize("error", [OSError("不可执行"), subprocess.TimeoutExpired("bwrap", 10)])
def test_bwrap_probe_handles_os_error_and_timeout(monkeypatch, error):
    monkeypatch.setattr(sandbox.shutil, "which", lambda name: "/fake/bwrap")
    monkeypatch.setattr(sandbox.subprocess, "run", Mock(side_effect=error))
    assert sandbox.bwrap_works() is False


@pytest.mark.parametrize(
    "mode,available,enabled,warning",
    [
        ("off", False, False, False),
        ("off", True, False, False),
        ("auto", False, False, True),
        ("auto", True, True, False),
        ("bwrap", True, True, False),
    ],
)
def test_mode_selection_probe_order_and_fallback_warning(tmp_path, monkeypatch, mode, available, enabled, warning):
    probe = Mock(return_value=available)
    monkeypatch.setattr(sandbox, "bwrap_works", probe)
    runner = sandbox.Sandbox(mode, [tmp_path / "sub" / ".."])
    assert runner.enabled is enabled and runner.mode == mode
    assert runner.writable == [tmp_path.resolve()]
    assert bool(runner.warning) is warning
    assert probe.call_count == (0 if mode == "off" else 1)
    if warning:
        assert runner.warning == (
            "当前环境无法运行 bubblewrap，Shell 命令将不受沙箱隔离 "
            '（sandbox = auto）。请安装 bubblewrap；或设置 sandbox = "off" 明确关闭沙箱'
        )


def test_explicit_bwrap_fails_and_invalid_mode_does_not_probe(tmp_path, monkeypatch):
    probe = Mock(return_value=False)
    monkeypatch.setattr(sandbox, "bwrap_works", probe)
    with pytest.raises(ValueError, match="sandbox 必须为 auto、bwrap 或 off"):
        sandbox.Sandbox("unknown", [tmp_path])
    probe.assert_not_called()
    with pytest.raises(RuntimeError, match="当前环境无法运行 bubblewrap"):
        sandbox.Sandbox("bwrap", [tmp_path])
    probe.assert_called_once_with()


def test_disabled_sandbox_passes_command_as_one_bash_argument(tmp_path):
    command = 'printf "%s" "含空格的内容"; echo next'
    assert sandbox.Sandbox("off", [tmp_path]).argv(command) == ["bash", "-c", command]


def test_bwrap_argv_preserves_private_directory_order_and_existing_writable_mounts(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox, "bwrap_works", lambda: True)
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", lambda: home)
    for name in sandbox.PRIVATE_DIRS:
        (home / name).mkdir(parents=True)
    project = tmp_path / "project"
    project.mkdir()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    runner = sandbox.Sandbox("bwrap", [project, tmp_path / "missing", scratch])
    expected = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc"]
    for name in sandbox.PRIVATE_DIRS:
        expected += ["--tmpfs", str(home / name)]
    for path in (project, scratch):
        expected += ["--bind", str(path.resolve()), str(path.resolve())]
    expected += ["--die-with-parent", "bash", "-c", "echo ok"]
    assert runner.argv("echo ok") == expected


@pytest.mark.parametrize("writable,hidden", [(".ssh", False), (".ssh/sub", False), (".ssh-other", True), ("project", True)])
def test_explicit_private_writable_exceptions_use_path_ancestry(tmp_path, monkeypatch, writable, hidden):
    monkeypatch.setattr(sandbox, "bwrap_works", lambda: True)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    (tmp_path / ".ssh").mkdir()
    target = tmp_path / writable
    target.mkdir(parents=True, exist_ok=True)
    argv = sandbox.Sandbox("auto", [target]).argv("true")
    assert ("--tmpfs" in argv) is hidden
    assert argv[argv.index("--bind") + 1] == str(target.resolve())


def test_run_passes_process_options_and_decodes_chunks_after_collection(tmp_path, monkeypatch):
    async def scenario():
        reader = SimpleNamespace(read=AsyncMock(side_effect=[b"\xe4", b"\xb8\xad\xff", b""]))
        process = SimpleNamespace(stdout=reader, returncode=17, wait=AsyncMock(return_value=17))
        spawn = AsyncMock(return_value=process)
        monkeypatch.setattr(sandbox.asyncio, "create_subprocess_exec", spawn)
        monkeypatch.setattr(sandbox, "os", SimpleNamespace(environ={"PATH": "路径", "MODEL_AUTH": "过滤"}))
        runner = sandbox.Sandbox("off", [tmp_path], secret_env=frozenset({"MODEL_AUTH"}))
        result = await runner.run("echo ok", tmp_path, 5)
        assert result.exit_code == 17 and result.output == "中\ufffd" and not result.timed_out
        spawn.assert_awaited_once_with(
            "bash", "-c", "echo ok", cwd=str(tmp_path), env={"PATH": "路径"},
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT, start_new_session=True,
        )
        assert reader.read.await_args_list == [call(65536)] * 3

    asyncio.run(scenario())


def test_process_creation_failure_propagates(tmp_path, monkeypatch):
    spawn = AsyncMock(side_effect=FileNotFoundError("测试 shell 不存在"))
    monkeypatch.setattr(sandbox.asyncio, "create_subprocess_exec", spawn)
    with pytest.raises(FileNotFoundError, match="测试 shell 不存在"):
        asyncio.run(sandbox.Sandbox("off", [tmp_path]).run("echo ok", tmp_path, 5))


def test_output_pump_is_cancelled_if_pipe_stays_open_after_parent_exit(tmp_path, monkeypatch):
    async def scenario():
        cancelled = asyncio.Event()

        async def read(size):
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        process = SimpleNamespace(stdout=SimpleNamespace(read=read), returncode=0, wait=AsyncMock(return_value=0))
        monkeypatch.setattr(sandbox.asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
        result = await sandbox.Sandbox("off", [tmp_path]).run("echo ok", tmp_path, 5)
        assert cancelled.is_set()
        assert result.output == "" and result.exit_code == 0 and not result.timed_out

    asyncio.run(scenario())


def python_runner(tmp_path, monkeypatch, **kwargs):
    # 仅替换测试实例的 argv，真实执行本项目 Python，保留 run 与清理逻辑。
    runner = sandbox.Sandbox("off", [tmp_path], **kwargs)
    monkeypatch.setattr(runner, "argv", lambda command: [sys.executable, "-I", "-B", "-c", command])
    return runner


def test_real_child_receives_filtered_env_cwd_closed_stdin_and_merged_stderr(tmp_path, monkeypatch):
    monkeypatch.setenv("MO_SANDBOX_MODEL_AUTH", "虚构模型凭证")
    monkeypatch.setenv("MO_SANDBOX_API_KEY", "虚构自动过滤凭证")
    monkeypatch.setenv("MO_SANDBOX_KEEP_TOKEN", "keep-value")
    runner = python_runner(
        tmp_path, monkeypatch, secret_env=frozenset({"MO_SANDBOX_MODEL_AUTH"}),
        env_keep=frozenset({"MO_SANDBOX_KEEP_TOKEN"}),
    )
    command = (
        "import json, os, sys; "
        "print(json.dumps({'cwd': os.getcwd(), 'stdin': sys.stdin.read(), "
        "'model': os.getenv('MO_SANDBOX_MODEL_AUTH'), 'auto': os.getenv('MO_SANDBOX_API_KEY'), "
        "'keep': os.getenv('MO_SANDBOX_KEEP_TOKEN')}), flush=True); "
        "sys.stderr.write('stderr-marker\\n'); sys.stderr.flush(); sys.exit(7)"
    )
    result = asyncio.run(runner.run(command, tmp_path, 10))
    line, stderr = result.output.splitlines()
    assert json.loads(line) == {"cwd": str(tmp_path), "stdin": "", "model": None, "auto": None, "keep": "keep-value"}
    assert stderr == "stderr-marker"
    assert result.exit_code == 7 and result.timed_out is False
    assert os.environ["MO_SANDBOX_MODEL_AUTH"] == "虚构模型凭证"


def test_real_large_output_is_complete_and_invalid_utf8_is_replaced(tmp_path, monkeypatch):
    runner = python_runner(tmp_path, monkeypatch)
    result = asyncio.run(runner.run("import sys; sys.stdout.buffer.write(b'x' * 140000 + b'\\xff')", tmp_path, 10))
    assert result.output == "x" * 140000 + "\ufffd"
    assert result.exit_code == 0 and not result.timed_out


def process_is_running(pid):
    if os.name == "nt":
        # 只查询本测试创建的 PID，不枚举主机其他进程。
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        kernel.OpenProcess.restype = ctypes.c_void_p
        kernel.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            error = ctypes.get_last_error()
            if error == 87:
                return False
            raise ctypes.WinError(error)
        try:
            exit_code = ctypes.c_uint32()
            if not kernel.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                raise ctypes.WinError(ctypes.get_last_error())
            return exit_code.value == 259
        finally:
            kernel.CloseHandle(handle)
    stat = Path(f"/proc/{pid}/stat")
    if stat.exists() and stat.read_text().rsplit(")", 1)[1].split()[0] == "Z":
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def cleanup_owned_processes(pids):
    # 断言失败时也仅清理本用例记录的测试进程，不让夹具遗留长驻进程。
    for pid in pids:
        if process_is_running(pid):
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=5, check=False)
            else:
                os.kill(pid, signal.SIGKILL)


def sleeper_tree_command(marker):
    return (
        "import json, os, pathlib, subprocess, sys, time; "
        "child = subprocess.Popen([sys.executable, '-I', '-B', '-c', 'import time; time.sleep(60)'], "
        "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); "
        f"pathlib.Path({str(marker)!r}).write_text(json.dumps([os.getpid(), child.pid])); "
        "print('started', flush=True); time.sleep(60)"
    )


async def assert_owned_processes_stopped(pids):
    deadline = time.monotonic() + 5
    while any(process_is_running(pid) for pid in pids) and time.monotonic() < deadline:
        await asyncio.sleep(0.02)
    assert all(not process_is_running(pid) for pid in pids), pids


def test_real_timeout_preserves_output_and_stops_parent_and_child(tmp_path, monkeypatch):
    async def scenario():
        marker = tmp_path / "timeout-pids.json"
        runner = python_runner(tmp_path, monkeypatch)
        pids = []
        try:
            result = await runner.run(sleeper_tree_command(marker), tmp_path, 3)
            pids = json.loads(marker.read_text())
            assert len(pids) == 2
            assert result.timed_out is True and "started" in result.output
            assert result.exit_code is not None and result.exit_code != 0
            await assert_owned_processes_stopped(pids)
        finally:
            if marker.exists() and not pids:
                pids = json.loads(marker.read_text())
            cleanup_owned_processes(pids)

    asyncio.run(scenario())


def test_real_cancellation_propagates_after_parent_and_child_cleanup(tmp_path, monkeypatch):
    async def scenario():
        marker = tmp_path / "cancel-pids.json"
        runner = python_runner(tmp_path, monkeypatch)
        task = asyncio.create_task(runner.run(sleeper_tree_command(marker), tmp_path, 20))
        pids = []
        try:
            deadline = time.monotonic() + 8
            while not marker.exists() and not task.done() and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
            assert marker.exists(), "测试进程未在限定时间内就绪"
            pids = json.loads(marker.read_text())
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            await assert_owned_processes_stopped(pids)
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if marker.exists() and not pids:
                pids = json.loads(marker.read_text())
            cleanup_owned_processes(pids)

    asyncio.run(scenario())


@pytest.mark.parametrize("returncode,kill_error", [(0, None), (None, None), (None, ProcessLookupError()), (None, PermissionError())])
def test_windows_cleanup_uses_taskkill_then_fallback_and_always_waits(monkeypatch, returncode, kill_error):
    process = SimpleNamespace(pid=43210, returncode=None, kill=Mock(side_effect=kill_error), wait=AsyncMock())

    async def tree_attempted():
        # 从存活主进程开始，模拟 taskkill 完成后主进程是否仍需兜底终止。
        process.returncode = returncode
        return 0

    killer = SimpleNamespace(wait=AsyncMock(side_effect=tree_attempted))
    spawn = AsyncMock(return_value=killer)
    monkeypatch.setattr(sandbox, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(sandbox.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(sandbox.asyncio, "create_subprocess_exec", spawn)
    asyncio.run(sandbox._kill_group(process))
    spawn.assert_awaited_once_with(
        "taskkill", "/PID", "43210", "/T", "/F",
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    killer.wait.assert_awaited_once_with()
    assert process.kill.call_count == (1 if returncode is None else 0)
    process.wait.assert_awaited_once_with()


@pytest.mark.parametrize(
    "wait_effects,signal_error,signals",
    [([0], None, [15]), ([TimeoutError(), 0], None, [15, 9]),
     ([TimeoutError(), TimeoutError()], None, [15, 9]),
     ([0], ProcessLookupError(), [15]), ([0], PermissionError(), [15])],
)
def test_posix_cleanup_preserves_signal_order_and_bounded_waits(monkeypatch, wait_effects, signal_error, signals):
    process = SimpleNamespace(pid=43210, wait=AsyncMock(side_effect=wait_effects))
    killpg = Mock(side_effect=signal_error)
    monkeypatch.setattr(sandbox, "os", SimpleNamespace(name="posix", killpg=killpg))
    monkeypatch.setattr(sandbox.processes, "os", sandbox.os)
    # Windows 没有 SIGKILL；仅替换该模块的信号对象，不改主机平台信息。
    monkeypatch.setattr(sandbox.processes, "signal", SimpleNamespace(SIGTERM=15, SIGKILL=9))
    asyncio.run(sandbox._kill_group(process))
    assert killpg.call_args_list == [call(43210, sig) for sig in signals]
    assert process.wait.await_count == len(signals)


def test_real_bash_smoke_preserves_stdout_stderr_and_exit_status(tmp_path):
    runner = sandbox.Sandbox("off", [tmp_path])
    command = "printf 'MO_SANDBOX_BASH_OK\\n'; printf 'MO_SANDBOX_STDERR\\n' >&2; exit 7"
    result = asyncio.run(runner.run(command, tmp_path, 10))
    assert "MO_SANDBOX_BASH_OK" in result.output, result.output
    assert "MO_SANDBOX_STDERR" in result.output, result.output
    assert result.exit_code == 7 and not result.timed_out


def test_real_bwrap_blocks_writes_outside_project(tmp_path):
    # 沿用原版按真实能力判断的隔离验收门槛，不用参数模拟代替实际隔离。
    if not sandbox.bwrap_works():
        pytest.skip("当前主机无法运行 bubblewrap，真实隔离未验收")
    project = tmp_path / "project"
    project.mkdir()
    outside = tmp_path / "outside.txt"
    runner = sandbox.Sandbox("bwrap", [project])
    result = asyncio.run(runner.run(f"echo x > {shlex.quote(str(outside))}; echo y > inside.txt", project, 10))
    assert "Read-only file system" in result.output
    assert not outside.exists()
    assert (project / "inside.txt").read_text() == "y\n"
