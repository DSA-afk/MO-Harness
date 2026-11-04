"""本地 MCP 生命周期：请求取消不关闭共享连接，关闭需完成进程与本地资源收尾。"""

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
import httpx

from mo_harness.extensions import mcp_client as mcp


def connection():
    return mcp.StdioConnection(mcp.ServerConfig("fixture", "stdio"))


@pytest.mark.parametrize("error", [mcp.McpError("write failed"), asyncio.CancelledError("write cancelled")])
def test_write_failure_or_cancel_always_removes_pending(monkeypatch, error):
    async def scenario():
        conn = connection()
        monkeypatch.setattr(conn, "_write", AsyncMock(side_effect=error))
        with pytest.raises(type(error)) as raised:
            await conn.request("tools/call", {}, 1)
        assert raised.value is error
        assert conn._pending == {}

    asyncio.run(scenario())


def test_request_deadline_also_covers_stalled_write(monkeypatch):
    async def scenario():
        conn = connection()

        async def write(message):
            await asyncio.Future()

        monkeypatch.setattr(conn, "_write", write)
        monkeypatch.setattr(conn, "notify", AsyncMock())
        with pytest.raises(mcp.McpError, match="超过"):
            await asyncio.wait_for(conn.request("tools/call", {}, .01), .3)
        assert conn._pending == {}

    asyncio.run(scenario())


@pytest.mark.parametrize("cancelled", [False, True])
def test_initialize_never_emits_cancel_notification(monkeypatch, cancelled):
    async def scenario():
        conn = connection()
        written = asyncio.Event()

        async def write(message):
            written.set()

        monkeypatch.setattr(conn, "_write", write)
        notify = AsyncMock()
        monkeypatch.setattr(conn, "notify", notify)
        task = asyncio.create_task(conn.request("initialize", {}, .01 if not cancelled else 1))
        await asyncio.wait_for(written.wait(), 1)
        if cancelled:
            task.cancel("init-cancel")
        with pytest.raises(asyncio.CancelledError if cancelled else mcp.McpError):
            await task
        notify.assert_not_awaited()
        assert not conn._pending

    asyncio.run(scenario())


def test_notification_timeout_does_not_replace_original_cancellation(monkeypatch, caplog):
    async def scenario():
        conn = connection()
        written = asyncio.Event()

        async def write(message):
            written.set()

        monkeypatch.setattr(conn, "_write", write)
        monkeypatch.setattr(conn, "notify", AsyncMock(side_effect=TimeoutError()))
        task = asyncio.create_task(conn.request("tools/call", {}, 1))
        await written.wait()
        task.cancel("original")
        with pytest.raises(asyncio.CancelledError, match="original"):
            await task
        assert not conn._pending
        assert "取消通知" in caplog.text

    asyncio.run(scenario())


def test_cancel_notification_has_its_own_bounded_deadline(monkeypatch):
    async def scenario():
        conn = connection()
        monkeypatch.setattr(conn, "_write", AsyncMock())
        deadlines = []
        real_wait_for = asyncio.wait_for

        async def notify(*args):
            await asyncio.Future()

        async def bounded(awaitable, timeout):
            deadlines.append(timeout)
            return await real_wait_for(awaitable, min(timeout, .01))

        monkeypatch.setattr(conn, "notify", notify)
        monkeypatch.setattr(mcp.asyncio, "wait_for", bounded)
        with pytest.raises(mcp.McpError):
            await real_wait_for(conn.request("tools/call", {}, .01), .3)
        assert 1.0 in deadlines
        assert not conn._pending

    asyncio.run(scenario())


def test_repeated_cancel_waits_for_notification_and_keeps_first_message(monkeypatch):
    async def scenario():
        conn = connection()
        written, notifying, release = (asyncio.Event() for _ in range(3))

        async def write(message):
            written.set()

        async def notify(*args):
            notifying.set()
            await release.wait()

        monkeypatch.setattr(conn, "_write", write)
        monkeypatch.setattr(conn, "notify", notify)
        task = asyncio.create_task(conn.request("tools/call", {}, 10))
        try:
            await asyncio.wait_for(written.wait(), 1)
            task.cancel("first")
            await asyncio.wait_for(notifying.wait(), 1)
            task.cancel("second")
            await asyncio.sleep(0)
            assert not task.done()
            release.set()
            with pytest.raises(asyncio.CancelledError, match="first"):
                await task
            assert not conn._pending
        finally:
            release.set()
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


def test_success_and_rpc_error_keep_response_contract(monkeypatch):
    async def scenario():
        conn = connection()

        async def write(message):
            key = "result" if message["method"] == "ping" else "error"
            value = {"ok": True} if key == "result" else {"code": -1, "message": "fixture rpc error"}
            # 与真实 _read_loop 一样先取出当前请求，再完成其 Future。
            conn._pending.pop(message["id"]).set_result({"id": message["id"], key: value})

        monkeypatch.setattr(conn, "_write", write)
        assert await conn.request("ping", {}, 1) == {"ok": True}
        with pytest.raises(mcp.McpError, match="fixture rpc error"):
            await conn.request("bad", {}, 1)
        assert not conn._pending

    asyncio.run(scenario())


def test_close_finishes_pending_even_when_reader_is_cancelled():
    async def scenario():
        conn = connection()
        future = asyncio.get_running_loop().create_future()
        conn._pending[1] = future
        conn._reader = asyncio.create_task(asyncio.sleep(60))
        reader = conn._reader
        await conn.close()
        assert future.done() and isinstance(future.exception(), mcp.McpError)
        assert not conn._pending and reader.done()
        assert conn._reader is None

    asyncio.run(scenario())


def test_close_failure_still_reaps_reader_log_and_pending(monkeypatch):
    async def scenario():
        conn = connection()
        process = SimpleNamespace(pid=43210, returncode=None, stdin=SimpleNamespace(close=Mock()),
                                  wait=AsyncMock(side_effect=OSError("wait failed")))
        conn._process = process
        conn._reader = asyncio.create_task(asyncio.sleep(60))
        reader = conn._reader
        conn._stderr_file = log = Mock()
        future = asyncio.get_running_loop().create_future()
        conn._pending[1] = future
        monkeypatch.setattr(conn, "_stop_process_tree", AsyncMock(return_value="fixture tree failure"), raising=False)
        with pytest.raises(mcp.McpError, match="清理未完成"):
            await conn.close()
        assert reader.done() and conn._reader is None
        log.close.assert_called_once_with()
        assert conn._stderr_file is None
        assert future.done() and isinstance(future.exception(), mcp.McpError)
        assert not conn._pending
        assert conn._process is process  # 仍可能存活的主进程保留引用，允许后续再清理。

        async def now_stopped():
            process.returncode = 0
            return 0

        process.wait.side_effect = now_stopped
        await conn.close()
        assert conn._process is None

    asyncio.run(scenario())


def test_handshake_error_is_not_replaced_by_close_error(monkeypatch):
    async def scenario():
        server = mcp.McpServer(mcp.ServerConfig("fixture", "stdio"))
        conn = SimpleNamespace(start=AsyncMock(), request=AsyncMock(side_effect=mcp.McpError("handshake failed")),
                               notify=AsyncMock(), close=AsyncMock(side_effect=mcp.McpError("close failed")), alive=False)
        monkeypatch.setattr(mcp, "StdioConnection", lambda *args: conn)
        with pytest.raises(mcp.McpError, match="handshake failed"):
            await server._connect()
        assert server.error == "handshake failed"
        assert server._connection is conn

    asyncio.run(scenario())


@pytest.mark.parametrize("failure", [None, FileNotFoundError("missing"), subprocess.TimeoutExpired("taskkill", 5), 128])
def test_windows_tree_stop_is_bounded_and_keeps_failures(monkeypatch, failure):
    conn = connection()
    process = SimpleNamespace(pid=43210, returncode=None, kill=Mock(), wait=AsyncMock(return_value=1))
    run = Mock(return_value=SimpleNamespace(returncode=failure if isinstance(failure, int) else 0))
    if isinstance(failure, Exception):
        run.side_effect = failure
    monkeypatch.setattr(mcp, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(mcp.processes.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(mcp.processes.subprocess, "run", run)
    message = asyncio.run(conn._stop_process_tree(process))
    assert bool(message) == (failure is not None)
    run.assert_called_once_with(
        ["taskkill", "/PID", "43210", "/T", "/F"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        timeout=5.0, check=False, creationflags=0x08000000,
    )
    process.kill.assert_called_once_with()
    process.wait.assert_awaited_once_with()


def test_exited_windows_pid_is_never_sent_to_taskkill(monkeypatch):
    conn = connection()
    process = SimpleNamespace(pid=43210, returncode=0, kill=Mock(), wait=AsyncMock(return_value=0))
    monkeypatch.setattr(mcp, "os", SimpleNamespace(name="nt"))
    run = Mock()
    monkeypatch.setattr(mcp.processes.subprocess, "run", run)
    assert "主进程已退出" in asyncio.run(conn._stop_process_tree(process))
    run.assert_not_called()
    process.kill.assert_not_called()


def test_posix_mcp_close_keeps_term_then_kill_and_wait_limits(monkeypatch):
    conn = connection()
    killpg = Mock()
    monkeypatch.setattr(mcp, "os", SimpleNamespace(name="posix", killpg=killpg))
    monkeypatch.setattr(mcp.processes, "os", mcp.os)
    monkeypatch.setattr(mcp.processes, "signal", SimpleNamespace(SIGTERM=15, SIGKILL=9))
    process = SimpleNamespace(pid=43210, wait=AsyncMock(side_effect=[TimeoutError(), 0]))
    deadlines = []
    real_wait_for = asyncio.wait_for

    async def bounded(awaitable, timeout):
        deadlines.append(timeout)
        return await real_wait_for(awaitable, timeout)

    monkeypatch.setattr(mcp.asyncio, "wait_for", bounded)
    assert asyncio.run(conn._stop_process_tree(process)) == ""
    assert [args.args for args in killpg.call_args_list] == [(43210, 15), (43210, 9)]
    assert process.wait.await_count == 2
    assert deadlines == [3.0, 2.0]


def test_windows_fallback_and_wait_failures_are_reported(monkeypatch):
    conn = connection()
    process = SimpleNamespace(pid=43210, returncode=None, kill=Mock(side_effect=PermissionError("denied")),
                              wait=AsyncMock(side_effect=TimeoutError()))
    monkeypatch.setattr(mcp, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(mcp.processes.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(mcp.processes.subprocess, "run", Mock(return_value=SimpleNamespace(returncode=128)))
    message = asyncio.run(conn._stop_process_tree(process))
    assert all(part in message for part in ["taskkill 退出码", "停止主进程失败", "主进程回收失败"])


def test_concurrent_close_shares_cleanup_and_cancelled_caller_waits():
    async def scenario():
        conn = connection()
        started, release = asyncio.Event(), asyncio.Event()

        async def wait():
            started.set()
            await release.wait()
            process.returncode = 0
            return 0

        process = SimpleNamespace(pid=43210, returncode=None, stdin=SimpleNamespace(close=Mock()), wait=wait)
        conn._process = process
        first, second = [asyncio.create_task(conn.close()) for _ in range(2)]
        try:
            await asyncio.wait_for(started.wait(), 1)
            first.cancel("first-caller")
            await asyncio.sleep(0)
            assert not first.done() and not second.done()
            assert not conn.alive
            release.set()
            with pytest.raises(asyncio.CancelledError, match="first-caller"):
                await first
            await second
            process.stdin.close.assert_called_once_with()
            assert conn._process is None
        finally:
            release.set()
            await asyncio.gather(first, second, return_exceptions=True)

    asyncio.run(scenario())


def test_manager_close_waits_for_all_servers_before_raising():
    async def scenario():
        manager = mcp.McpManager({})
        finished = asyncio.Event()

        async def slow_close():
            await asyncio.sleep(.01)
            finished.set()

        manager.servers = {
            "broken": SimpleNamespace(close=AsyncMock(side_effect=mcp.McpError("fixture close failed"))),
            "slow": SimpleNamespace(close=slow_close),
        }
        try:
            with pytest.raises(mcp.McpError, match="fixture close failed"):
                await manager.close()
            assert finished.is_set()
        finally:
            await asyncio.sleep(.02)

    asyncio.run(scenario())


@pytest.mark.parametrize("failed", [False, True])
def test_shared_server_handshake_and_manager_close_preserve_http_transport(tmp_path, failed):
    async def scenario():
        seen = []

        def handler(request):
            message = json.loads(request.content)
            seen.append(message["method"])
            if failed:
                return httpx.Response(502)
            if message["method"] == "notifications/initialized":
                return httpx.Response(202)
            result = ({"protocolVersion": "2025-06-18", "serverInfo": {"name": "fixture"}}
                      if message["method"] == "initialize" else {"tools": []})
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": message["id"], "result": result})

        manager = mcp.McpManager(
            {"fixture": mcp.ServerConfig("fixture", "http", url="https://fixture.invalid/mcp")},
            cache_dir=tmp_path / "cache", http_transport=httpx.MockTransport(handler),
        )
        assert await manager.discover() == {}
        server = manager.servers["fixture"]
        if failed:
            assert "HTTP 502" in server.error
        else:
            assert server.running and not server.error
            assert seen == ["initialize", "notifications/initialized", "tools/list"]
        await manager.close()
        assert not server.running

    asyncio.run(scenario())


def server_script(tmp_path, stubborn=False):
    # 本地假 MCP 只处理测试 JSON-RPC，不访问模型、网络、用户项目或凭证。
    script = tmp_path / "fixture server.py"
    marker = tmp_path / "server-pids.json"
    events = tmp_path / "events.jsonl"
    script.write_text(
        "import json,os,pathlib,subprocess,sys,time\n"
        "sys.stdin.reconfigure(encoding='utf-8');sys.stdout.reconfigure(encoding='utf-8')\n"
        f"stubborn={stubborn!r}\n"
        "child = subprocess.Popen([sys.executable,'-I','-B','-c','import time;time.sleep(60)']) if stubborn else None\n"
        f"pathlib.Path({str(marker)!r}).write_text(json.dumps([os.getpid()]+([child.pid] if child else [])))\n"
        f"events=open({str(events)!r},'a',encoding='utf-8')\n"
        "for line in sys.stdin:\n"
        " msg=json.loads(line);events.write(json.dumps(msg)+'\\n');events.flush()\n"
        " if 'id' not in msg: continue\n"
        " if msg['method']=='hold': continue\n"
        " result={'protocolVersion':'2025-06-18','serverInfo':{'name':'fixture'}} if msg['method']=='initialize' else {'echo':msg.get('params')}\n"
        " print(json.dumps({'jsonrpc':'2.0','id':msg['id'],'result':result}),flush=True)\n"
        "if stubborn: time.sleep(60)\n", encoding="utf-8",
    )
    return script, marker, events


@pytest.mark.parametrize("cancelled", [False, True], ids=["timeout", "cancel"])
def test_real_stdio_cancel_only_one_request_and_reuses_server(tmp_path, cancelled):
    async def scenario():
        script, marker, events = server_script(tmp_path)
        conn = mcp.StdioConnection(mcp.ServerConfig("fixture", "stdio", command=sys.executable,
                                   args=["-I", "-B", str(script)], cwd=tmp_path))
        await conn.start()
        holding = None
        try:
            await conn.request("initialize", {}, 5)
            await conn.notify("notifications/initialized")
            pid = conn._process.pid
            holding = asyncio.create_task(conn.request("hold", {}, .1 if not cancelled else 5))
            # 第二项在第一项未完成时成功；第一项取消不能终止服务器或其他请求。
            assert await conn.request("echo", {"text": "中文"}, 5) == {"echo": {"text": "中文"}}
            if cancelled:
                holding.cancel("one-request")
            with pytest.raises(asyncio.CancelledError if cancelled else mcp.McpError):
                await holding
            assert conn.alive and conn._process.pid == pid
            assert await conn.request("echo", {"after": True}, 5) == {"echo": {"after": True}}
            messages = [json.loads(line) for line in events.read_text(encoding="utf-8").splitlines()]
            notification, = [msg for msg in messages if msg["method"] == "notifications/cancelled"]
            request, = [msg for msg in messages if msg["method"] == "hold"]
            assert notification["params"]["requestId"] == request["id"]
            assert not conn._pending
        finally:
            if holding is not None:
                if not holding.done():
                    holding.cancel()
                await asyncio.gather(holding, return_exceptions=True)
            await conn.close()

    asyncio.run(scenario())


def windows_kernel():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel.WaitForSingleObject.restype = ctypes.c_uint32
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    return kernel


@pytest.mark.skipif(os.name != "nt", reason="验证原生 Windows 本地 MCP 关闭时的后代回收")
@pytest.mark.parametrize("cancelled", [False, True], ids=["forced-close", "cancel-close"])
def test_real_stdio_close_reaps_parent_child_and_local_resources(tmp_path, cancelled):
    async def scenario():
        script, marker, events = server_script(tmp_path, stubborn=True)
        conn = mcp.StdioConnection(mcp.ServerConfig("fixture", "stdio", command=sys.executable,
                                   args=["-I", "-B", str(script)], cwd=tmp_path), tmp_path / "stderr.log")
        handles = []
        pids = []
        kernel = windows_kernel()
        closing = None
        await conn.start()
        process, reader, log = conn._process, conn._reader, conn._stderr_file
        try:
            await conn.request("initialize", {}, 5)
            pids = json.loads(marker.read_text())
            assert len(pids) == 2
            for pid in pids:
                handle = kernel.OpenProcess(0x00100000, False, pid)
                assert handle, ctypes.WinError(ctypes.get_last_error())
                handles.append(handle)
            closing = asyncio.create_task(conn.close())
            await asyncio.sleep(.05)
            if cancelled:
                closing.cancel("first-close-cancel")
                await asyncio.sleep(.05)
                closing.cancel("second-close-cancel")
                with pytest.raises(asyncio.CancelledError, match="first-close-cancel"):
                    await asyncio.wait_for(closing, 15)
            else:
                await asyncio.wait_for(closing, 15)
            # 产品关闭返回／传播取消后、夹具兜底之前核对原始进程句柄。
            assert [kernel.WaitForSingleObject(h, 0) for h in handles] == [0, 0]
            assert process.returncode is not None and reader.done() and log.closed
            assert conn._process is None and conn._reader is None and conn._stderr_file is None
        finally:
            if closing is not None and not closing.done():
                closing.cancel()
                await asyncio.gather(closing, return_exceptions=True)
            for pid, handle in zip(pids, handles):
                if kernel.WaitForSingleObject(handle, 0) == 258:
                    await asyncio.to_thread(subprocess.run,
                        ["taskkill", "/PID", str(pid), "/T", "/F"],
                        capture_output=True, timeout=5, check=False,
                        creationflags=subprocess.CREATE_NO_WINDOW)
            for handle in handles:
                kernel.CloseHandle(handle)
            if process.returncode is None:
                process.kill()
                await asyncio.wait_for(process.wait(), 5)
            if not reader.done():
                reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)
            if not log.closed:
                log.close()

    asyncio.run(scenario())
