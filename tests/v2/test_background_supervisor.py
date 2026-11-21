"""Windows 独立 Supervisor／Worker：观察退出、竞争执行及异常退出。"""

import ctypes
from ctypes import wintypes
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from mo_harness.storage.database import Database
from mo_harness.storage.task_store import TaskStore
from mo_harness.config import CONTEXT_WINDOW


pytestmark = pytest.mark.skipif(os.name != "nt", reason="本批仅补 Windows 真实进程证据")


class ProcessHandle:
    """在受控响应阻塞期间打开进程句柄，后续等待／终止不重新使用裸 PID。"""

    def __init__(self, pid):
        self.api = ctypes.WinDLL("kernel32", use_last_error=True)
        self.api.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self.api.OpenProcess.restype = wintypes.HANDLE
        self.api.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        self.api.WaitForSingleObject.restype = wintypes.DWORD
        self.api.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        self.api.TerminateProcess.restype = wintypes.BOOL
        self.api.CloseHandle.argtypes = [wintypes.HANDLE]
        self.api.CloseHandle.restype = wintypes.BOOL
        self.handle = self.api.OpenProcess(0x00100001, False, pid)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())

    def wait(self, seconds):
        result = self.api.WaitForSingleObject(self.handle, int(seconds * 1000))
        if result == 0xFFFFFFFF:
            raise ctypes.WinError(ctypes.get_last_error())
        return result == 0

    def terminate(self):
        if not self.wait(0) and not self.api.TerminateProcess(self.handle, 91):
            raise ctypes.WinError(ctypes.get_last_error())

    def close(self):
        self.api.CloseHandle(self.handle)


@pytest.fixture
def prepared(tmp_path):
    handles, children = [], []
    environment = os.environ.copy()
    environment.update({
        "AGENTFORGE_HARNESS_CONFIG": str(tmp_path / "config"),
        "AGENTFORGE_WORKSPACE": str(tmp_path),
        "AGENTFORGE_SESSIONS_DIR": str(tmp_path / "sessions"),
        "MO_PROCESS_FIXTURE_KEY": "fixture-only",
        "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1",
        "NO_PROXY": "127.0.0.1,localhost",
    })
    state = SimpleNamespace(calls=[], gate_at=1, entered=threading.Event(),
                            release=threading.Event(), lock=threading.Lock())
    state.write_path = "result.txt"
    state.write_content = "独立进程已保存的正文\n"
    state.response_chunks = None

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            with state.lock:
                state.calls.append(request)
                number = len(state.calls)
            if number == state.gate_at:
                state.entered.set()
                if not state.release.wait(20):
                    self.send_error(504)
                    return
            if state.response_chunks is not None:
                chunks = state.response_chunks(number)
            else:
                if number == 1:
                    delta = {"tool_calls": [{"index": 0, "id": "process-write", "function": {
                        "name": "Write", "arguments": json.dumps({
                            "file_path": state.write_path, "content": state.write_content,
                        }, ensure_ascii=False),
                    }}]}
                else:
                    delta = {"content": "独立后台轮次结束"}
                chunks = [{"choices": [{"delta": delta}],
                           "usage": {"prompt_tokens": 20, "completion_tokens": 5}}]
            body = (
                "".join(f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n" for chunk in chunks)
                + "data: [DONE]\n\n"
            ).encode("utf-8")
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                # 异常退出用例会主动终止仍在等待响应的 Worker。
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    serving = threading.Thread(target=server.serve_forever, daemon=True)
    serving.start()
    config = tmp_path / "config"
    config.mkdir()
    hooks = config / "hooks.json"
    hooks.write_text("{}", encoding="utf-8")
    (config / "models.toml").write_text(
        '[models.process-fixture]\n'
        f'base_url = "http://127.0.0.1:{server.server_port}"\n'
        'key_env = "MO_PROCESS_FIXTURE_KEY"\n',
        encoding="utf-8",
    )
    database = Database(tmp_path / "tasks.sqlite3")
    fixture = SimpleNamespace(database=database, state=state, root=tmp_path)

    def command(module, *args):
        return [sys.executable, "-B", "-m", module,
                "--db", str(database.path), *map(str, args)]

    def invoke(module, *args, check=True):
        completed = subprocess.run(
            command(module, *args), cwd=tmp_path, env=environment,
            stdin=subprocess.DEVNULL, capture_output=True,
            encoding="utf-8", timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if check:
            assert completed.returncode == 0, completed.stderr
            return json.loads(completed.stdout)
        return completed

    def run_args(task_id=None):
        return [task_id or fixture.task_id, "--session", fixture.session_id,
                "--max-requests", "3", "--token-limit", str(3 * CONTEXT_WINDOW), "--timeout", "30"]

    def launch(*, record_identity=False):
        arguments = command("mo_harness.tasks.supervisor", "run", *run_args())
        if record_identity:
            # 仅记录实际解释器身份，随后运行同一个 CLI 模块；不替换业务实现。
            bootstrap = (
                "import os, runpy; from pathlib import Path; "
                "Path('supervisor.pid').write_text(str(os.getpid()), encoding='ascii'); "
                "runpy.run_module('mo_harness.tasks.supervisor', run_name='__main__')"
            )
            arguments = [sys.executable, "-B", "-c", bootstrap, *arguments[4:]]
        child = subprocess.Popen(
            arguments,
            cwd=tmp_path, env=environment, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8",
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        children.append(child)
        return child

    def row():
        with database.read() as connection:
            value = connection.execute("SELECT * FROM background_runs").fetchone()
            return dict(value) if value else None

    def capture(pid):
        handle = ProcessHandle(pid)
        handles.append(handle)
        return handle

    def prepare(gate_at=1, *, permission_mode="acceptEdits", tree_hook=False):
        state.gate_at = gate_at
        if tree_hook:
            # 测试专用 Hook／后代脚本只写入本次 tmp_path，均不会触及业务文件。
            descendant = tmp_path / "descendant.py"
            descendant.write_text(
                "import os, time\nfrom pathlib import Path\n"
                "Path('descendant.pid').write_text(str(os.getpid()), encoding='ascii')\n"
                "time.sleep(90)\n",
                encoding="utf-8",
            )
            hook = tmp_path / "tree_hook.py"
            hook.write_text(
                "import os, subprocess, sys, time\nfrom pathlib import Path\n"
                "sys.stdin.read()\n"
                f"subprocess.Popen([sys.executable, '-B', {str(descendant)!r}], "
                "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, "
                "stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)\n"
                "Path('hook.pid').write_text(str(os.getpid()), encoding='ascii')\n"
                "time.sleep(90)\n",
                encoding="utf-8",
            )
            hooks.write_text(json.dumps({"hooks": {"PreToolUse": [{
                "matcher": "Write", "hooks": [{
                    "type": "command",
                    "command": subprocess.list2cmdline([sys.executable, "-B", str(hook)]),
                    "timeout": 90,
                }],
            }]}}), encoding="utf-8")
        (config / "settings.toml").write_text(
            'default_model = "process-fixture"\n'
            f'permission_mode = "{permission_mode}"\n'
            'sandbox = "off"\nmcp_enabled = false\n'
            f"hook_settings = [{json.dumps(str(hooks))}]\n",
            encoding="utf-8",
        )
        invoke("mo_harness.interfaces.tasks", "init")
        fixture.session_id = invoke(
            "mo_harness.interfaces.tasks", "new-session", "--cwd", tmp_path,
        )["session_id"]
        fixture.task_id = invoke(
            "mo_harness.interfaces.tasks", "submit", "--session", fixture.session_id,
            "--request-key", "submit", "-p", "保存独立后台结果",
        )["task"]["task_id"]
        return fixture

    fixture.invoke, fixture.run_args, fixture.launch = invoke, run_args, launch
    fixture.row, fixture.capture = row, capture
    try:
        yield prepare
    finally:
        # 仅启用本测试自己生成的 Hook，禁用真实外部扩展；先取消再收回持有句柄。
        if hasattr(fixture, "task_id"):
            invoke("mo_harness.tasks.worker", "cancel", fixture.task_id,
                   "--session", fixture.session_id, "--request-key", "fixture-cleanup",
                   check=False)
        state.release.set()
        for handle in handles:
            try:
                if not handle.wait(8):
                    handle.terminate()
                    assert handle.wait(5)
            finally:
                handle.close()
        for child in children:
            if child.poll() is None:
                child.terminate()
            child.communicate(timeout=8)
        server.shutdown()
        server.server_close()
        serving.join(timeout=3)


def test_start_command_exits_while_detached_worker_finishes(prepared):
    f = prepared()
    launched = f.invoke("mo_harness.tasks.supervisor", "start", *f.run_args())
    assert launched["launch_requested"] is True
    assert f.state.entered.wait(15)
    supervisor = f.capture(launched["supervisor_pid"])
    worker = f.capture(f.row()["pid"])
    # start 进程已经退出；HTTP 响应仍被阻塞，独立执行者必须继续存活。
    assert not supervisor.wait(0) and not worker.wait(0)
    f.state.release.set()
    assert worker.wait(10) and supervisor.wait(10)
    status = f.invoke("mo_harness.interfaces.tasks", "status", f.task_id,
                      "--session", f.session_id)
    events = f.invoke("mo_harness.interfaces.tasks", "events", f.task_id,
                      "--session", f.session_id)["events"]
    assert status["status"] == "paused"
    assert events[-1]["event_type"] == "background_turn_finished"
    assert events[-1]["payload"]["text"] == "独立后台轮次结束"
    assert (f.root / "result.txt").read_text(encoding="utf-8") == "独立进程已保存的正文\n"
    assert f.row()["requests_used"] == 2 and f.row()["tokens_charged"] == 50
    assert f.row()["finished_at"] is not None


def test_competing_supervisor_and_direct_worker_cannot_execute_twice(prepared):
    f = prepared()
    first = f.launch()
    assert f.state.entered.wait(15)
    f.capture(f.row()["pid"])
    second = f.invoke("mo_harness.tasks.supervisor", "run", *f.run_args(), check=False)
    direct = f.invoke("mo_harness.tasks.worker", "run", *f.run_args(), check=False)
    assert second.returncode == direct.returncode == 1
    assert "锁" in second.stderr and "锁" in direct.stderr
    with f.database.read() as connection:
        assert connection.execute("SELECT count(*) FROM run_attempts").fetchone()[0] == 1
    assert len(f.state.calls) == f.row()["requests_used"] == 1
    f.state.release.set()
    stdout, stderr = first.communicate(timeout=10)
    assert first.returncode == 0, stderr
    assert json.loads(stdout)["task_status"] == "paused"


def test_worker_exit_preserves_confirmed_write_and_blocks_replay(prepared):
    f = prepared(gate_at=2)
    supervisor = f.launch()
    assert f.state.entered.wait(15)
    # Write 及其结果已经落盘，第二次模型请求尚未返回；只终止该真实 Worker。
    worker = f.capture(f.row()["pid"])
    assert (f.root / "result.txt").read_text(encoding="utf-8") == "独立进程已保存的正文\n"
    worker.terminate()
    assert worker.wait(5)
    stdout, stderr = supervisor.communicate(timeout=10)
    assert supervisor.returncode == 1, stderr
    assert stdout, stderr
    assert json.loads(stdout)["task_status"] == "needs_review"
    saved = f.row()
    assert saved["finished_at"] is None and saved["uncertain"] == 1
    assert saved["requests_used"] == 2 and saved["tokens_charged"] == CONTEXT_WINDOW + 25
    with f.database.read() as connection:
        assert connection.execute("SELECT status FROM tool_invocations").fetchone()[0] == "succeeded"
        assert connection.execute("SELECT state FROM file_checkpoints").fetchone()[0] == "written"
        assert connection.execute("SELECT count(*) FROM tool_results").fetchone()[0] == 1
    next_task = f.invoke(
        "mo_harness.interfaces.tasks", "submit", "--session", f.session_id,
        "--request-key", "after-crash", "-p", "不得越过旧执行槽",
    )["task"]["task_id"]
    denied = f.invoke("mo_harness.tasks.supervisor", "run", *f.run_args(next_task), check=False)
    assert denied.returncode == 1 and "旧执行" in denied.stderr
    with f.database.read() as connection:
        assert connection.execute("SELECT count(*) FROM run_attempts").fetchone()[0] == 1
    assert len(f.state.calls) == 2


@pytest.mark.parametrize("allowed", [True, False], ids=["allow", "deny"])
def test_cli_answer_is_consumed_once_by_independent_worker(prepared, allowed):
    f = prepared(permission_mode="default")
    child = f.launch()
    assert f.state.entered.wait(15)
    f.capture(f.row()["pid"])
    f.state.release.set()
    # 从真实观察命令读取登记快照；此时工具尚未获准，也没有文件副作用。
    deadline = time.monotonic() + 10
    pending = []
    while time.monotonic() < deadline:
        pending = f.invoke("mo_harness.tasks.worker", "approvals", f.task_id,
                           "--session", f.session_id)
        if pending:
            break
        assert child.poll() is None, "Worker 未等待审批便结束"
        time.sleep(0.05)
    assert len(pending) == 1
    question = pending[0]
    assert question["tool_name"] == "Write"
    assert question["tool_input"]["file_path"] == "result.txt"
    assert not (f.root / "result.txt").exists()
    with f.database.read() as connection:
        assert connection.execute("SELECT status FROM tool_invocations").fetchone()[0] == "proposed"
    answer_args = ("answer", f.task_id, question["approval_id"],
                   "--session", f.session_id, "--allow" if allowed else "--deny")
    first = f.invoke("mo_harness.tasks.worker", *answer_args)
    repeated = f.invoke("mo_harness.tasks.worker", *answer_args)
    assert first["created"] is True and repeated["created"] is False
    assert first["allowed"] is repeated["allowed"] is allowed
    assert first["completed_at"] == repeated["completed_at"]
    opposite = f.invoke("mo_harness.tasks.worker", *answer_args[:-1],
                        "--deny" if allowed else "--allow", check=False)
    assert opposite.returncode == 1 and "不同回答" in opposite.stderr
    stdout, stderr = child.communicate(timeout=10)
    assert child.returncode == 0, stderr
    assert json.loads(stdout)["task_status"] == "paused"
    if allowed:
        assert (f.root / "result.txt").read_text(encoding="utf-8") == "独立进程已保存的正文\n"
    else:
        assert not (f.root / "result.txt").exists()
    with f.database.read() as connection:
        approval = connection.execute(
            "SELECT * FROM approval_requests WHERE approval_id = ?",
            (question["approval_id"],),
        ).fetchone()
        assert json.loads(approval["result_json"]) == {"allowed": allowed}
        assert approval["completed_at"] == first["completed_at"]
        assert connection.execute("SELECT status FROM tool_invocations").fetchone()[0] == (
            "succeeded" if allowed else "denied"
        )
    events = f.invoke("mo_harness.interfaces.tasks", "events", f.task_id,
                      "--session", f.session_id)["events"]
    # CLI 保存和执行器补存共用同一完成事实，不生成第二份完成事件。
    completed = [event for event in events
                 if event["event_type"] == "tool_approval_completed"
                 and event["payload"]["approval_id"] == question["approval_id"]]
    assert len(completed) == 1
    authorized = [event for event in events if event["event_type"] == "tool_authorized"]
    assert bool(authorized) is allowed
    if allowed:
        assert question["approval_id"] in authorized[0]["payload"]["approval_ids"]
    assert len(f.state.calls) == f.row()["requests_used"] == 2
    assert f.row()["finished_at"] is not None and f.row()["uncertain"] == 0


@pytest.mark.parametrize("victim", ["worker", "supervisor"])
def test_forced_exit_converges_owned_hook_tree_and_preserves_review(prepared, victim):
    f = prepared(tree_hook=True)
    child = f.launch(record_identity=True)
    assert f.state.entered.wait(15)
    worker_handle = f.capture(f.row()["pid"])
    supervisor_handle = f.capture(int((f.root / "supervisor.pid").read_text(encoding="ascii")))
    f.state.release.set()
    deadline = time.monotonic() + 10
    markers = [f.root / "hook.pid", f.root / "descendant.pid"]
    while not all(path.exists() for path in markers):
        assert child.poll() is None, "监督进程在受控 Hook 建立前退出"
        assert time.monotonic() < deadline, "未看到真实 Hook 及后代进程身份"
        time.sleep(0.02)
    hook_handle, descendant_handle = [
        f.capture(int(path.read_text(encoding="ascii"))) for path in markers
    ]
    for handle in (worker_handle, supervisor_handle, hook_handle, descendant_handle):
        assert not handle.wait(0), "强杀前受控进程必须仍在运行"
    before = f.row()
    assert before["pending_hooks"] == 1
    (worker_handle if victim == "worker" else supervisor_handle).terminate()
    # 不调用测试清理器来制造通过；断言发生在夹具收尾之前。
    assert worker_handle.wait(8)
    assert hook_handle.wait(5)
    assert descendant_handle.wait(5)
    assert supervisor_handle.wait(8)
    stdout, stderr = child.communicate(timeout=10)
    assert child.returncode != 0, stderr
    if victim == "worker":
        assert json.loads(stdout)["task_status"] == "needs_review"
    # Supervisor 自身被强杀时尚无状态收尾；下一启动先核对旧槽，不能重跑。
    next_task = f.invoke(
        "mo_harness.interfaces.tasks", "submit", "--session", f.session_id,
        "--request-key", "after-tree-exit", "-p", "不得越过未确认的 Hook",
    )["task"]["task_id"]
    denied = f.invoke("mo_harness.tasks.supervisor", "run", *f.run_args(next_task), check=False)
    assert denied.returncode == 1 and "旧执行" in denied.stderr
    saved = f.row()
    assert saved["worker_id"] == before["worker_id"]
    assert saved["finished_at"] is None and saved["uncertain"] == 1
    assert saved["pending_hooks"] == before["pending_hooks"] == 1
    assert saved["requests_used"] == before["requests_used"] == 1
    assert saved["tokens_charged"] == before["tokens_charged"]
    with f.database.read() as connection:
        assert connection.execute("SELECT count(*) FROM run_attempts").fetchone()[0] == 1
        assert connection.execute("SELECT status FROM tool_invocations").fetchone()[0] == "proposed"
        assert connection.execute("SELECT count(*) FROM tool_results").fetchone()[0] == 0
    status = f.invoke("mo_harness.interfaces.tasks", "status", f.task_id,
                      "--session", f.session_id)
    assert status["status"] == "needs_review"
    assert not (f.root / "result.txt").exists()
    assert len(f.state.calls) == 1


def test_cli_cancel_is_observed_and_finished_by_independent_worker(prepared):
    f = prepared()
    child = f.launch()
    assert f.state.entered.wait(15)
    worker_handle = f.capture(f.row()["pid"])
    # 第一份模型响应仍被测试服务阻塞，此处没有工具或 Hook 副作用。
    requested = f.invoke(
        "mo_harness.tasks.worker", "cancel", f.task_id,
        "--session", f.session_id, "--request-key", "explicit-cancel",
    )
    assert requested["request_key"] == "explicit-cancel"
    assert worker_handle.wait(8)
    stdout, stderr = child.communicate(timeout=10)
    assert child.returncode == 0, stderr
    assert json.loads(stdout)["task_status"] == "cancelled"
    saved = f.row()
    assert saved["cancel_observed_at"] is not None and saved["finished_at"] is not None
    assert saved["uncertain"] == saved["pending_hooks"] == 0
    # 请求已发出但没有完整用量响应，保守预留不能因取消退回。
    assert saved["requests_used"] == len(f.state.calls) == 1
    assert saved["tokens_charged"] == CONTEXT_WINDOW
    with f.database.read() as connection:
        assert connection.execute("SELECT count(*) FROM run_attempts").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM tool_invocations").fetchone()[0] == 0
    events = f.invoke("mo_harness.interfaces.tasks", "events", f.task_id,
                      "--session", f.session_id)["events"]
    names = [event["event_type"] for event in events]
    assert names.count("background_cancel_requested") == 1
    assert names.count("background_cancel_observed") == 1
    assert names[-1] == "background_execution_stopped"
    assert events[-1]["payload"]["reason"] == "cancelled"
    assert not (f.root / "result.txt").exists()


@pytest.mark.parametrize("outcome", ["delivered", "cancelled", "worker_exit"])
def test_managed_review_task_in_independent_worker(prepared, outcome):
    interrupted = outcome != "delivered"
    f = prepared(gate_at=2 if interrupted else 0)
    delegation = "核对编译输出是否支持测试通过的结论"
    review = {
        "summary": "仅有编译输出",
        "findings": ["没有测试执行结果"],
        "unresolved": ["核对测试日志"],
    }
    tool_use_id = "process-review"
    saved_before_parent = []

    def response_chunks(number):
        if number == 1:
            delta = {"tool_calls": [{"index": 0, "id": tool_use_id, "function": {
                "name": "Task", "arguments": json.dumps({
                    "subagent_type": "review", "prompt": delegation,
                }, ensure_ascii=False),
            }}]}
            finish_reason = "tool_calls"
        elif number == 2:
            delta = {"content": json.dumps(review, ensure_ascii=False)}
            finish_reason = "stop"
        else:
            # 第三次 HTTP 请求抵达时由另一连接读取，确认结果已提交给父轮。
            with f.database.read() as connection:
                saved_before_parent.extend(connection.execute(
                    "SELECT i.invocation_id, i.result_ref, r.content, r.is_error, "
                    "c.status AS child_status, e.payload_json AS child_result "
                    "FROM tool_invocations i JOIN tool_results r USING (invocation_id) "
                    "JOIN tasks c ON c.parent_task_id = i.task_id "
                    "JOIN task_events e ON e.task_id = c.task_id "
                    "AND e.event_type = 'managed_child_result_saved' "
                    "WHERE i.task_id = ? AND i.tool_name = 'Task'", (f.task_id,),
                ).fetchall())
            delta = {"content": "父轮已汇总复核结果"}
            finish_reason = "stop"
        return [{
            "choices": [{"delta": delta, "finish_reason": finish_reason}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 5},
        }]

    f.state.response_chunks = response_chunks
    if interrupted:
        process = f.launch()
        assert f.state.entered.wait(15)
        worker = f.capture(f.row()["pid"])
        if outcome == "cancelled":
            f.invoke("mo_harness.tasks.worker", "cancel", f.task_id,
                     "--session", f.session_id, "--request-key", "cancel-review")
        else:
            # 子模型响应还未返回，只有 Supervisor 能给这次执行收尾。
            worker.terminate()
        assert worker.wait(8)
        stdout, stderr = process.communicate(timeout=10)
        assert process.returncode == 1, stderr
        run = json.loads(stdout)
    else:
        run = f.invoke("mo_harness.tasks.supervisor", "run", *f.run_args())

    row = f.row()
    events = f.invoke("mo_harness.interfaces.tasks", "events", f.task_id,
                      "--session", f.session_id)["events"]
    started, = [event for event in events if event["event_type"] == "managed_agent_started"]
    identity = started["payload"]
    assert started["attempt_id"] == row["attempt_id"]
    assert identity["parent_session_id"] == f.session_id
    assert identity["mode"] == "isolated"
    parent_request, child_request = f.state.calls[:2]
    assert "Task" in {tool["function"]["name"] for tool in parent_request["tools"]}
    assert "tools" not in child_request
    assert [message["role"] for message in child_request["messages"]] == ["system", "user"]
    assert child_request["messages"][-1]["content"] == delegation
    store = TaskStore(f.database)
    parent = store.get_session(f.session_id)
    child = store.get_task(identity["child_task_id"])
    assert child.parent_task_id == f.task_id and child.session_id == identity["child_session_id"]
    assert store.get_session(child.session_id).parent_session_id == parent.session_id
    transcript = Path(parent.transcript_path).parent / identity["transcript_ref"]
    records = [json.loads(line) for line in transcript.read_text(encoding="utf-8").splitlines()]
    assert {entry["sessionId"] for entry in records} == {identity["child_session_id"]}
    assert records[0]["message"]["content"] == delegation

    if interrupted:
        assert child.status.value == run["task_status"] == "needs_review"
        assert run["worker_returncode"] != 0 and row["finished_at"] is None
        if outcome == "cancelled":
            assert run["worker_returncode"] == 1 and row["cancel_observed_at"] is not None
            assert events[-1]["event_type"] == "background_needs_review"
        else:
            assert row["cancel_observed_at"] is None
            assert events[-1]["event_type"] == "background_supervisor_needs_review"
        assert row["uncertain"] == 1 and row["requests_used"] == len(f.state.calls) == 2
        assert row["tokens_charged"] == CONTEXT_WINDOW + 25
        with f.database.read() as connection:
            invocation = connection.execute(
                "SELECT status, result_ref FROM tool_invocations WHERE invocation_id = ?",
                (identity["invocation_id"],),
            ).fetchone()
        assert tuple(invocation) == ("running", None)
        assert len(records) == 1
        assert not any(event["event_type"] == "tool_result_saved" for event in events)
        return

    assert run["task_status"] == "paused" and run["worker_returncode"] == 0
    assert json.loads(row["result_json"])["text"] == "父轮已汇总复核结果"
    assert row["requests_used"] == len(f.state.calls) == 3 and row["tokens_charged"] == 75
    saved, = saved_before_parent
    assert saved["child_status"] == "succeeded"
    assert json.loads(saved["child_result"])["result_ref"] == saved["result_ref"]
    delivered, = [event for event in events if event["event_type"] == "tool_result_saved"]
    assert delivered["attempt_id"] == started["attempt_id"]
    assert delivered["payload"]["invocation_id"] == identity["invocation_id"] == saved["invocation_id"]
    assert delivered["payload"]["result_ref"] == saved["result_ref"]
    tool_message, = [message for message in f.state.calls[2]["messages"] if message["role"] == "tool"]
    assert tool_message["tool_call_id"] == tool_use_id and tool_message["content"] == saved["content"]
    assert saved["is_error"] == 0 and json.loads(saved["content"]) == {
        **review, "status": "succeeded", "artifact_refs": [],
        "child_session_id": identity["child_session_id"],
        "usage": {"requests": 1, "tokens": {"prompt_tokens": 20, "completion_tokens": 5}},
    }
    assert json.loads(records[1]["message"]["content"]) == review
