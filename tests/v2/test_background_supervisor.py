"""Windows 独立 Supervisor／Worker：观察退出、竞争执行及异常退出。"""

import ctypes
import hashlib
from ctypes import wintypes
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from mo_harness.storage.database import Database
from mo_harness.storage.jsonl_io import _locked
from mo_harness.storage.task_store import TaskStore
from mo_harness.storage.transcript import is_projected_event
from mo_harness.tasks.service import TaskService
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
            value = connection.execute("SELECT * FROM background_runs ORDER BY token DESC LIMIT 1").fetchone()
            return dict(value) if value else None

    def capture(pid):
        handle = ProcessHandle(pid)
        handles.append(handle)
        return handle

    def prepare(gate_at=1, *, permission_mode="acceptEdits", tree_hook=False, count_review_hooks=False):
        state.gate_at = gate_at
        if count_review_hooks:
            command_line = subprocess.list2cmdline([sys.executable, "-B", "-c", "import sys; sys.stdin.read()"])
            hooks.write_text(json.dumps({"hooks": {
                event: [{"hooks": [{"type": "command", "command": command_line}]}]
                for event in ("UserPromptSubmit", "PostToolUse")
            }}), encoding="utf-8")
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


def test_start_command_exits_while_detached_worker_finishes(prepared, tmp_path):
    # 在登记配置前固定真实 SessionStart Hook，记录首次执行交给它的来源。
    hook_command = subprocess.list2cmdline([
        sys.executable, "-B", "-c", "import json, sys; from pathlib import Path; "
        "Path('start-source.txt').write_text(json.load(sys.stdin)['source'], encoding='ascii')",
    ])
    (tmp_path / "config" / "hooks.json").write_text(json.dumps({"hooks": {
        "SessionStart": [{"hooks": [{"type": "command", "command": hook_command}]}],
    }}), encoding="utf-8")
    f = prepared()
    cli = "mo_harness.interfaces.tasks"
    transcript = Path(TaskStore(f.database).get_session(f.session_id).transcript_path)
    # 有效的其他会话也不能给这个任务补投。第一次成功补投只写提交事件。
    other = f.invoke(cli, "new-session", "--cwd", tmp_path)["session_id"]
    wrong = f.invoke(cli, "sync-log", f.task_id, "--session", other, check=False)
    assert wrong.returncode == 1 and not transcript.exists()
    sync_args = ("sync-log", f.task_id, "--session", f.session_id)
    assert f.invoke(cli, *sync_args)["confirmed"] == 1
    assert json.loads(transcript.read_text(encoding="utf-8"))["subtype"] == "task_event"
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
    assert (f.root / "start-source.txt").read_text(encoding="ascii") == "startup"
    assert f.row()["requests_used"] == 2 and f.row()["tokens_charged"] == 50
    assert f.row()["finished_at"] is not None
    # 自动收尾已投递到最后一条事件，事件数量、顺序及身份与 SQLite 一一对应。
    projected_log = transcript.read_bytes()
    entries = [json.loads(line) for line in projected_log.splitlines()]
    assert [entry["event_id"] for entry in entries if entry.get("subtype") == "task_event"] == [
        event["event_id"] for event in events
    ]
    assert f.invoke(cli, *sync_args)["confirmed"] == 0
    assert transcript.read_bytes() == projected_log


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
    f = prepared(gate_at=2 if interrupted else 0, count_review_hooks=True)
    delegation = "核对编译输出是否支持测试通过的结论"
    review = {
        "summary": "仅有编译输出",
        "findings": ["没有测试执行结果"],
        "unresolved": ["核对测试日志"],
    }
    tool_use_id = "process-review"
    saved_before_parent = []
    observations = []

    def observe_phase():
        # 在对应 HTTP 请求仍活跃时，从独立 SQLite 连接读取执行归属。
        with f.database.read() as connection:
            root = connection.execute("SELECT status FROM tasks WHERE task_id = ?", (f.task_id,)).fetchone()
            slots = connection.execute("SELECT task_id, worker_id, finished_at FROM background_runs ORDER BY token").fetchall()
        observations.append((root["status"], [dict(slot) for slot in slots]))


    def response_chunks(number):
        observe_phase()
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
        observe_phase()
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
    assert started["attempt_id"] == identity["parent_attempt_id"]
    parent_state, slots = observations[1]
    assert parent_state == "waiting_children" and len(slots) == 2
    assert slots[0]["task_id"] == f.task_id and slots[0]["finished_at"]
    assert slots[1]["task_id"] == identity["child_task_id"] and slots[1]["finished_at"] is None
    assert slots[0]["worker_id"] != slots[1]["worker_id"]
    assert sum(e["event_type"] == "background_hook_returned" and
               e["payload"]["event"] == "UserPromptSubmit" for e in events) == 1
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
    # 已确认投递的审计行不构成模型回复，其他异常记录仍会使消息断言失败。
    records = [entry for entry in records if not is_projected_event(entry, child.session_id)
               and not (entry.get("type") == "system" and entry.get("subtype") == "model_request")]
    assert records[0]["message"]["content"] == delegation

    if interrupted:
        assert child.status.value == run["task_status"] == "needs_review"
        assert run["worker_returncode"] != 0 and row["finished_at"] is None
        if outcome == "cancelled":
            assert run["worker_returncode"] == 1 and row["cancel_observed_at"] is not None
        else:
            assert row["cancel_observed_at"] is None
        assert events[-1]["event_type"] == "background_child_needs_review"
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
    parent_state, slots = observations[2]
    assert parent_state == "running" and [s["task_id"] for s in slots] == [f.task_id, child.task_id, f.task_id]
    assert [s["finished_at"] is None for s in slots] == [False, False, True]
    assert len({s["worker_id"] for s in slots}) == 3
    assert sum(e["event_type"] == "background_hook_returned" and
               e["payload"]["event"] == "PostToolUse" for e in events) == 1
    # 程序事实可与相邻用户消息在协议层合并。原目标仍恰好发送一次。
    assert sum((m.get("content") or "").count("保存独立后台结果") for m in f.state.calls[2]["messages"]
               if m["role"] == "user") == 1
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


@pytest.mark.parametrize("cancel", [False, True], ids=["resume-artifact", "cancel-before-claim"])
def test_restart_from_released_review_slot(prepared, cancel):
    f = prepared(gate_at=0)
    # 让父任务在委派前写产物。交接暂停点显式可控，无需用 sleep 争抢进程时序。
    f.task_id = TaskService(f.database).submit(
        f.session_id, "写出并复核 JSON", request_key="review-artifact", json_artifact_path="proof.json",
    ).task.task_id


    def chunks(number):
        if number in (1, 2):
            name, args = (("Write", {"file_path": "proof.json", "content": "{}"})
                          if number == 1 else ("Task", {"subagent_type": "review", "prompt": "复核写入"}))
            delta = {"tool_calls": [{"index": 0, "id": f"op-{number}", "function": {
                "name": name, "arguments": json.dumps(args),
            }}]}
            reason = "tool_calls"
        else:
            message = {"summary": "已复核", "findings": [], "unresolved": []}
            delta = {"content": json.dumps(message) if number == 3 else "已完成"}
            reason = "stop"
        return [{"choices": [{"delta": delta, "finish_reason": reason}],
                 "usage": {"prompt_tokens": 20, "completion_tokens": 5}}]

    f.state.response_chunks = chunks
    limits = f.run_args()
    limits[limits.index("--max-requests") + 1] = "4"
    yielded = f.invoke("mo_harness.tasks.worker", "run", *limits, "--dispatch-reviews")
    assert yielded["task_status"] == "waiting_children" and f.row()["finished_at"]
    with f.database.read() as connection:
        child = connection.execute("SELECT * FROM tasks WHERE parent_task_id = ?", (f.task_id,)).fetchone()
        assert child["status"] == "queued"
        assert not connection.execute("SELECT 1 FROM run_attempts WHERE task_id = ?", (child["task_id"],)).fetchone()
    if cancel:
        # 根日志损坏时即时取消仍应把子取消事件写入独立日志。
        root_log = Path(TaskStore(f.database).get_session(f.session_id).transcript_path)
        clean_log = root_log.read_bytes()
        with root_log.open("ab") as log:
            log.write(b"invalid-json\n")
        f.invoke("mo_harness.tasks.worker", "cancel", f.task_id,
                 "--session", f.session_id, "--request-key", "at-handoff")
        assert f.invoke("mo_harness.tasks.supervisor", "run", *limits, check=False).returncode != 0
        with f.database.read() as connection:
            assert not connection.execute("SELECT 1 FROM background_runs WHERE finished_at IS NULL").fetchone()
            assert tuple(connection.execute(
                "SELECT status, result_ref FROM tool_invocations WHERE task_id = ? AND tool_name = 'Task'",
                (f.task_id,),
            ).fetchone()) == ("cancelled", None)
            assert connection.execute("SELECT status FROM tasks WHERE task_id = ?", (child["task_id"],)).fetchone()[0] == "cancelled"
            pending = connection.execute(
                "SELECT DISTINCT e.task_id FROM outbox o JOIN task_events e USING(event_id) "
                "WHERE o.delivered_at IS NULL AND e.task_id IN (?, ?)",
                (f.task_id, child["task_id"]),
            ).fetchall()
            assert [row[0] for row in pending] == [f.task_id]
        root_log.write_bytes(clean_log)
        synced = f.invoke("mo_harness.interfaces.tasks", "sync-log", f.task_id, "--session", f.session_id)
        assert synced["confirmed"] > 0
        assert len(f.state.calls) == 2
    else:
        # 新 Supervisor 只读取 SQLite。恢复父 attempt 仍能验收首次父 attempt 写出的 JSON。
        final = f.invoke("mo_harness.tasks.supervisor", "run", *limits)
        assert final["task_status"] == "succeeded"
        assert f.row()["requests_used"] == len(f.state.calls) == 4


@pytest.mark.parametrize("corrupt", [False, True], ids=["delivered", "changed-snapshot"])
def test_review_fork_uses_completed_parent_read(prepared, corrupt):
    f = prepared(gate_at=0)
    evidence = "批次凭单 R-7316"
    pending = "尚未结束的委派消息正文"
    private = "仅供父模型查看的备忘"
    (f.root / "receipt.txt").write_text(evidence, encoding="utf-8")
    (f.root / "memo.txt").write_text(private, encoding="utf-8")
    submitted = f.invoke(
        "mo_harness.interfaces.tasks", "submit", "--session", f.session_id,
        "--request-key", "fork-read", "-p", "读取凭单，再委派复核",
        "--review-source", "Read:receipt.txt",
    )
    f.task_id = submitted["task"]["task_id"]

    def chunks(number):
        if number in (1, 2):
            name, args = (
                ("Read", {"file_path": "receipt.txt"}) if number == 1
                else ("Task", {"subagent_type": "review", "mode": "fork", "prompt": "核对批次"})
            )
            delta = {"tool_calls": [{"index": 0, "id": f"op-{number}", "function": {
                "name": name, "arguments": json.dumps(args, ensure_ascii=False),
            }}]}
            if number == 1:
                # 同一已完成批次也读了未授权共享的文件，子模型只能看到这次调用的引用。
                delta["tool_calls"].append({"index": 1, "id": "private-read", "function": {
                    "name": "Read", "arguments": json.dumps({"file_path": "memo.txt"}),
                }})
            else:
                delta["content"] = pending
            reason = "tool_calls"
        elif number == 3:
            # 受控子模型只有在实际收到凭单正文时才返回该证据。
            wire = json.dumps(f.state.calls[-1]["messages"], ensure_ascii=False)
            summary = evidence if evidence in wire else "缺少凭单"
            delta = {"content": json.dumps({"summary": summary, "findings": [], "unresolved": []})}
            reason = "stop"
        else:
            delta, reason = {"content": "复核已收回"}, "stop"
        return [{"choices": [{"delta": delta, "finish_reason": reason}],
                 "usage": {"prompt_tokens": 20, "completion_tokens": 5}}]

    f.state.response_chunks = chunks
    limits = f.run_args()
    limits[limits.index("--max-requests") + 1] = "4"
    limits[limits.index("--token-limit") + 1] = str(4 * CONTEXT_WINDOW)
    yielded = f.invoke("mo_harness.tasks.worker", "run", *limits, "--dispatch-reviews")
    assert yielded["task_status"] == "waiting_children" and len(f.state.calls) == 2
    with f.database.read() as connection:
        queued = connection.execute(
            "SELECT e.payload_json, s.transcript_path FROM tasks c JOIN sessions s USING(session_id) "
            "JOIN task_events e ON e.task_id = c.task_id AND e.event_type = 'managed_child_queued' "
            "WHERE c.parent_task_id = ?", (f.task_id,),
        ).fetchone()
        read_ref = connection.execute(
            "SELECT i.result_ref FROM tool_invocations i JOIN tool_message_links m USING(invocation_id) "
            "WHERE i.task_id = ? AND m.tool_use_id = 'op-1'",
            (f.task_id,),
        ).fetchone()[0]
    identity = json.loads(queued["payload_json"])
    path = Path(queued["transcript_path"])
    # 投递任务事件后，子转录中仍只有一条消息承载 Fork 快照。
    f.invoke("mo_harness.interfaces.tasks", "sync-log", f.task_id, "--session", f.session_id)
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert any(entry["type"] == "system" and entry["subtype"] == "task_event" for entry in records)
    snapshot, = [entry for entry in records if entry["type"] == "user"]
    packet = json.loads(snapshot["message"]["content"])
    item, withheld = packet["evidence"]
    assert identity["mode"] == "fork" and packet["source_session_id"] == f.session_id
    assert item["result_ref"] == read_ref and item["tool_use_id"] == "op-1"
    assert withheld["tool_use_id"] == "private-read" and "content" not in withheld
    assert item["message_ref"] == identity["source_message_ref"] != identity["before_assistant_uuid"]
    if corrupt:
        # 改动一份仍然合法的 JSON，确保阻止子请求的依据是入队时固定的快照内容。
        item["content"] = "已替换的证据"
        snapshot["message"]["content"] = json.dumps(packet, ensure_ascii=False)
        path.write_text("".join(json.dumps(entry, ensure_ascii=False) + "\n" for entry in records),
                        encoding="utf-8")
        f.invoke("mo_harness.tasks.supervisor", "run", *limits, check=False)
        store = TaskStore(f.database)
        assert store.get_task(f.task_id).status.value == "needs_review"
        assert store.get_task(identity["child_task_id"]).status.value == "needs_review"
        row = f.row()
        assert row["finished_at"] is not None and row["uncertain"] == 0
        assert json.loads(row["result_json"])["reason"] == "fork_snapshot_rejected"
        assert row["requests_used"] == len(f.state.calls) == 2
        # 另一会话的独立任务能在同库领取并结束，原父任务仍然待核对。
        other_session = f.invoke("mo_harness.interfaces.tasks", "new-session", "--cwd", f.root)["session_id"]
        other = f.invoke("mo_harness.interfaces.tasks", "submit", "--session", other_session,
                         "--request-key", "after-rejection", "-p", "继续处理独立任务")["task"]["task_id"]
        final = f.invoke("mo_harness.tasks.supervisor", "run", other, "--session", other_session,
                         "--max-requests", "1", "--token-limit", str(CONTEXT_WINDOW), "--timeout", "30")
        assert final["task_status"] == "paused" and f.row()["task_id"] == other
        assert len(f.state.calls) == 3
        assert store.get_task(f.task_id).status.value == "needs_review"
        return
    # 更改原工作文件；重启的子 Worker 仍应取父 Read 当时已经得到的结果。
    (f.root / "receipt.txt").write_text("后来更改的凭单", encoding="utf-8")
    final = f.invoke("mo_harness.tasks.supervisor", "run", *limits)
    assert final["task_status"] == "paused" and len(f.state.calls) == 4
    child = f.state.calls[2]
    wire = json.dumps(child["messages"], ensure_ascii=False)
    assert "tools" not in child and evidence in wire
    assert pending not in wire and private not in wire and "后来更改的凭单" not in wire
    assert "读取凭单，再委派复核" not in wire
    response, = [m for m in f.state.calls[3]["messages"]
                 if m["role"] == "tool" and m["tool_call_id"] == "op-2"]
    assert json.loads(response["content"])["summary"] == evidence


@pytest.mark.parametrize("scenario", [
    "reverse", "one-window", "cancel", "exit-then-cancel", "denied-first", "reject-unsent", "reject-sent", "queue-full",
])
def test_two_review_workers_share_budget_and_join_once(prepared, scenario, monkeypatch):
    f = prepared(gate_at=0)
    entered = {name: threading.Event() for name in ("A", "B")}
    observations = []
    if scenario == "queue-full":
        from mo_harness.storage import task_store

        # 模拟升级前已接受的积压。独立 Worker 使用实际生产上限，只剩一个子席位。
        with monkeypatch.context() as patch:
            patch.setattr(task_store, "DELEGATION_RESERVE", 0)
            store = task_store.TaskStore(f.database)
            for index in range(task_store.MAX_PENDING_TASKS - 2):
                store.submit_task(f.session_id, f"existing {index}")
    if scenario == "reverse":
        (f.root / "receipt.txt").write_text("凭单 R-7316，数量 48 箱", encoding="utf-8")
        f.task_id = f.invoke(
            "mo_harness.interfaces.tasks", "submit", "--session", f.session_id, "--request-key", "pair",
            "-p", "A 核对凭单，B 核对数量", "--review-source", "Read:receipt.txt",
        )["task"]["task_id"]

    def children():
        with f.database.read() as connection:
            parent = connection.execute("SELECT status FROM tasks WHERE task_id = ?", (f.task_id,)).fetchone()[0]
            rows = connection.execute(
                "SELECT t.goal, t.status, r.worker_id, r.pid, r.slot, r.budget_token, r.finished_at "
                "FROM tasks t LEFT JOIN background_runs r USING(task_id) WHERE t.parent_task_id = ?",
                (f.task_id,),
            ).fetchall()
        return parent, {r["goal"]: dict(r) for r in rows}

    def chunks(number):
        request = f.state.calls[number - 1]
        if scenario == "reverse" and number == 1:
            delta = {"tool_calls": [{"index": 0, "id": "read-receipt", "function": {
                "name": "Read", "arguments": json.dumps({"file_path": "receipt.txt"}),
            }}]}
            reason = "tool_calls"
        elif number == (2 if scenario == "reverse" else 1):
            # 两个不同调用共用一条助手消息；第二条 Fork 也须在正确位置定位排他上界。
            delta = {"tool_calls": [{"index": index, "id": f"call-{name}", "function": {
                "name": "Task", "arguments": json.dumps({
                    "subagent_type": "review", "mode": "fork", "prompt": name,
                }),
            }} for index, name in enumerate(entered)]}
            if scenario == "denied-first":
                # 第一项在原授权链被拒，第二项仍按调用位置 1 交接和配对。
                delta["tool_calls"][0]["function"]["arguments"] = json.dumps(
                    {"subagent_type": "unsupported", "prompt": "A"}
                )
            reason = "tool_calls"
        elif "tools" in request:
            delta, reason = {"content": "复核已汇总"}, "stop"
        else:
            name = request["messages"][-1]["content"].splitlines()[-1]
            other = "B" if name == "A" else "A"
            entered[name].set()
            if scenario in {"cancel", "exit-then-cancel", "reject-sent"}:
                f.state.release.wait(12)
            elif scenario == "reverse" and name == "B":
                entered["A"].wait(8)
                observations.append(children())
            elif scenario in {"reverse", "one-window"}:
                # A 等 B 先提交；在额度场景，唯一取得预算的请求等兄弟留下明确失败结果。
                target = "failed" if scenario == "one-window" else "succeeded"
                until = time.monotonic() + 8
                while time.monotonic() < until:
                    snapshot = children()
                    if snapshot[1][other]["status"] == target:
                        observations.append(snapshot)
                        break
                    time.sleep(.03)
            summary = name
            if scenario == "reverse":
                expected_value = "R-7316" if name == "A" else "48 箱"
                summary = expected_value if expected_value in request["messages"][-1]["content"] else "缺少凭单"
            delta = {"content": json.dumps({"summary": summary, "findings": [], "unresolved": []})}
            reason = "stop"
        return [{"choices": [{"delta": delta, "finish_reason": reason}],
                 "usage": {"prompt_tokens": 20, "completion_tokens": 5}}]

    f.state.response_chunks = chunks
    if scenario in {"reject-unsent", "reject-sent"}:
        # 两个真正的 Worker 各领一槽，用转录锁或本地 HTTP 响应停住 B，固定 A 拒绝时的发送状态。
        worker = "mo_harness.tasks.worker"
        yielded = f.invoke(worker, "run", *f.run_args(), "--dispatch-reviews")
        assert yielded["task_status"] == "waiting_children"
        with f.database.read() as connection:
            rows = connection.execute(
                "SELECT c.goal, s.transcript_path, e.payload_json FROM tasks c JOIN sessions s USING(session_id) "
                "JOIN task_events e ON e.task_id = c.task_id AND e.event_type = 'managed_child_queued' "
                "WHERE c.parent_task_id = ?", (f.task_id,),
            ).fetchall()
        paths = {r["goal"]: Path(r["transcript_path"]) for r in rows}
        calls = {r["goal"]: json.loads(r["payload_json"])["invocation_id"] for r in rows}
        paths["A"].write_text("invalid JSON\n", encoding="utf-8")

        def run_child(name):
            return f.invoke(worker, "run", *f.run_args(), "--worker-id", f"test-{name}",
                            "--review-phase", "child", "--review-invocation", calls[name], check=False)

        unsent = scenario == "reject-unsent"
        with ThreadPoolExecutor(max_workers=1) as executor:
            try:
                with _locked(paths["B"], 5) if unsent else nullcontext():
                    future = executor.submit(run_child, "B")
                    if unsent:
                        until = time.monotonic() + 5
                        while children()[1]["B"]["status"] != "running" and time.monotonic() < until:
                            time.sleep(.02)
                        assert children()[1]["B"]["status"] == "running"
                    else:
                        assert entered["B"].wait(5)
                    rejected = run_child("A")
                    assert json.loads(rejected.stdout)["reason"] == "fork_snapshot_rejected", rejected.stderr
                    assert children()[0] == "needs_review"
            finally:
                f.state.release.set()
            completed = future.result(timeout=10)
        assert json.loads(completed.stdout)["reason"] == "review_delivered", completed.stderr
        parent, final = children()
        assert parent == final["A"]["status"] == "needs_review"
        assert final["B"]["status"] == ("failed" if unsent else "succeeded")
        assert all(r["finished_at"] is not None for r in final.values())
        assert len(f.state.calls) == (1 if unsent else 2)
        return

    if scenario in {"cancel", "exit-then-cancel"}:
        process = f.launch()
        try:
            assert all(event.wait(10) for event in entered.values())
            if scenario == "exit-then-cancel":
                # A 的进程已退出时，仍可取消正在等待响应的 B。
                worker = f.capture(children()[1]["A"]["pid"])
                worker.terminate()
                assert worker.wait(5)
                until = time.monotonic() + 4
                while time.monotonic() < until and children()[0] != "needs_review":
                    time.sleep(.03)
                parent, rows = children()
                assert parent == rows["A"]["status"] == "needs_review" and rows["B"]["status"] == "running"
            f.invoke("mo_harness.tasks.worker", "cancel", f.task_id, "--session",
                     f.session_id, "--request-key", "cancel-both")
            stdout, stderr = process.communicate(timeout=10)
        finally:
            f.state.release.set()
        assert process.returncode == 1, stderr
        assert json.loads(stdout)["task_status"] == "needs_review"
        parent, rows = children()
        assert parent == "needs_review" and len(f.state.calls) == 3
        assert all(r["status"] == "needs_review" and r["finished_at"] is None for r in rows.values())
        return

    limits = f.run_args()
    limits[limits.index("--max-requests") + 1] = "5" if scenario == "reverse" else "4"
    limits[limits.index("--token-limit") + 1] = str(
        CONTEXT_WINDOW + 50 if scenario == "one-window" else 4 * CONTEXT_WINDOW
    )
    final = f.invoke("mo_harness.tasks.supervisor", "run", *limits)
    assert final["task_status"] == "paused"
    replies = [m for m in f.state.calls[-1]["messages"]
               if m["role"] == "tool" and m["tool_call_id"] in {"call-A", "call-B"}]
    assert [m["tool_call_id"] for m in replies] == ["call-A", "call-B"]
    if scenario == "queue-full":
        assert entered["A"].is_set() and not entered["B"].is_set()
        assert json.loads(replies[0]["content"])["summary"] == "A"
        assert "队列已满" in replies[1]["content"] and len(f.state.calls) == 3
        assert set(children()[1]) == {"A"}
        return
    if scenario == "denied-first":
        assert not entered["A"].is_set() and entered["B"].is_set()
        assert "subagent_type=review" in replies[0]["content"]
        assert json.loads(replies[1]["content"])["summary"] == "B"
        assert len(f.state.calls) == 3
        return
    assert observations and all(parent == "waiting_children" for parent, _ in observations)
    results = [json.loads(m["content"]) for m in replies]
    if scenario == "reverse":
        overlap, first_done = [rows for _, rows in observations]
        assert {r["slot"] for r in overlap.values()} == {0, 1}
        assert len({r["worker_id"] for r in overlap.values()}) == 2
        assert all(r["status"] == "running" and r["finished_at"] is None for r in overlap.values())
        assert overlap["A"]["budget_token"] is not None
        assert overlap["A"]["budget_token"] == overlap["B"]["budget_token"]
        assert first_done["A"]["status"] == "running" and first_done["B"]["finished_at"]
        assert [r["summary"] for r in results] == ["R-7316", "48 箱"]
        expected = 5
    else:
        assert sum(event.is_set() for event in entered.values()) == 1
        assert sorted(r["status"] for r in results) == ["failed", "succeeded"]
        expected = 3
    assert len(f.state.calls) == f.row()["requests_used"] == expected
    assert f.row()["tokens_charged"] == expected * 25
    events = f.invoke("mo_harness.interfaces.tasks", "events", f.task_id, "--session", f.session_id)["events"]
    assert sum(e["event_type"] == "background_child_ready" for e in events) == 1
    assert sum(e["event_type"] == "background_review_resumed" for e in events) == 1


@pytest.mark.parametrize("scenario", ["pair", "ungranted", "outside", "changed-after-delivery"])
def test_writer_hands_back_only_verified_private_artifacts(prepared, scenario):
    f = prepared(gate_at=0)
    grant = [] if scenario == "ungranted" else ["--allow-child-artifacts"]
    paired = scenario in {"pair", "changed-after-delivery"}
    if paired:
        spec = f.root / "acceptance.json"
        spec.write_text(json.dumps({"checks": [{"id": goal, "kind": "child", "goal": goal} for goal in ("A", "B")]}),
                        encoding="utf-8")
        grant.extend(["--acceptance", str(spec)])
    f.task_id = f.invoke(
        "mo_harness.interfaces.tasks", "submit", "--session", f.session_id, "--request-key", "writers",
        "-p", "各自生成 JSON，由父任务读取已交付的产物", *grant,
    )["task"]["task_id"]
    names = ["A", "B"] if paired else ["A"]
    replies = []

    def tool_call(index, use_id, name, arguments):
        return {"index": index, "id": use_id, "function": {"name": name, "arguments": json.dumps(arguments)}}

    def chunks(number):
        request = f.state.calls[number - 1]
        last = request["messages"][-1]
        tools = {item["function"]["name"] for item in request.get("tools", [])}
        if number == 1:
            delta = {"tool_calls": [tool_call(i, "writer-" + name, "Task", {"subagent_type": "writer", "prompt": name})
                                    for i, name in enumerate(names)]}
        elif tools == {"Write"} and last["role"] == "user":
            # Provider 可把程序事实和委派正文合并为一条 user 消息；取明确的独立目标行。
            name = next(line for line in last["content"].splitlines() if line in names)
            target = "../../outside.json" if scenario == "outside" else "result.json"
            delta = {"tool_calls": [tool_call(0, "private-write", "Write", {"file_path": target, "content": json.dumps(name)})]}
        elif tools == {"Write"}:
            delta = {"content": json.dumps({"summary": "子任务汇报完成", "findings": [], "unresolved": []})}
        elif last.get("tool_call_id", "").startswith("writer-"):
            replies.extend(msg["content"] for msg in request["messages"] if msg["role"] == "tool")
            if paired and json.loads(replies[0])["artifact_refs"]:
                path = json.loads(replies[0])["artifact_refs"][0]["path"]
                delta = {"tool_calls": [tool_call(0, "read-child", "Read", {"file_path": path})]}
            else:
                delta = {"content": "已收到处理结果"}
        else:
            if scenario == "changed-after-delivery":
                path = json.loads(replies[0])["artifact_refs"][0]["path"]
                (f.root / path).write_text('"later edit"', encoding="utf-8")
            delta = {"content": "父任务已读取已登记的 JSON"}
        return [{"choices": [{"delta": delta, "finish_reason": "tool_calls" if "tool_calls" in delta else "stop"}],
                 "usage": {"prompt_tokens": 20, "completion_tokens": 5}}]

    f.state.response_chunks = chunks
    args = f.run_args()
    args[args.index("--max-requests") + 1] = "7"
    ended = f.invoke("mo_harness.tasks.supervisor", "run", *args)
    assert ended["task_status"] == ("succeeded" if scenario == "pair" else "paused"), ended
    assert not (f.root / "result.json").exists() and not (f.root / "outside.json").exists()
    with f.database.read() as db:
        if scenario == "pair":
            caps = {tuple(row) for row in db.execute(
                "SELECT DISTINCT tool_name, recovery_capability FROM tool_invocations")}
            assert caps == {("Task", "child_result"), ("Read", "reread"), ("Write", "file_checkpoint")}
        rows = db.execute("SELECT t.goal, t.status, s.cwd FROM tasks t JOIN sessions s USING(session_id) "
                          "WHERE t.parent_task_id = ? ORDER BY t.goal", (f.task_id,)).fetchall()
        assert db.execute("SELECT count(*) FROM background_runs WHERE finished_at IS NULL").fetchone()[0] == 0
    if scenario == "ungranted":
        assert not rows and "明确授权" in replies[0] and not (f.root / ".mo-harness-children").exists()
    elif scenario == "outside":
        result = json.loads(replies[0])
        assert rows[0]["status"] == result["status"] == "failed" and not result["artifact_refs"]
        assert not (Path(rows[0]["cwd"]) / "result.json").exists()
    elif scenario == "changed-after-delivery":
        assert [row["status"] for row in rows] == ["succeeded", "succeeded"]
        with f.database.read() as db:
            evidence = json.loads(db.execute(
                "SELECT payload_json FROM task_events WHERE task_id=? AND event_type='background_acceptance_failed'",
                (f.task_id,),
            ).fetchone()[0])
        assert [item["passed"] for item in evidence["checks"]] == [False, True]
    else:
        assert [row["status"] for row in rows] == ["succeeded", "succeeded"] and rows[0]["cwd"] != rows[1]["cwd"]
        for row, reply in zip(rows, replies, strict=True):
            result = json.loads(reply)
            ref, = result["artifact_refs"]
            path = f.root / ref["path"]
            assert path == Path(row["cwd"]) / "result.json" and path.parent.parent.parent == f.root
            assert json.loads(path.read_bytes()) == row["goal"]
            assert ref["ref"].startswith("file:") and ref["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
            assert result["usage"] == {"requests": 2, "total_tokens": 50}
        assert f.state.calls[-1]["messages"][-1]["tool_call_id"] == "read-child"
        assert '"A"' in f.state.calls[-1]["messages"][-1]["content"]


@pytest.mark.parametrize("scenario", ["resume", "depth-one", "leaf-overflow", "cancel-before-claim", "cancel-in-flight", "approval"])
def test_nested_review_yields_and_returns_to_direct_parent(prepared, tmp_path, scenario):
    if scenario == "approval":
        # 仅当协调者申请叶子 review 时由 PreToolUse 收紧权限，两层仍用正常审批入口。
        script = tmp_path / "ask_review.py"
        script.write_text(
            "import json, sys\n"
            "if json.load(sys.stdin)['tool_input']['subagent_type'] == 'review':\n"
            "    print(json.dumps({'hookSpecificOutput': {'permissionDecision': 'ask'}}))\n", encoding="utf-8",
        )
        (tmp_path / "config" / "hooks.json").write_text(json.dumps({"hooks": {"PreToolUse": [{
            "matcher": "Task", "hooks": [{"type": "command", "command":
                subprocess.list2cmdline([sys.executable, "-B", str(script)])}],
        }]}}), encoding="utf-8")
    f = prepared(gate_at=3 if scenario == "cancel-in-flight" else 0)
    cli, worker = "mo_harness.interfaces.tasks", "mo_harness.tasks.worker"
    limit = 1 if scenario == "depth-one" else 2
    root = f.invoke(cli, "submit", "--session", f.session_id, "--request-key", "nested",
                    "-p", "逐级复核", "--max-depth", limit, "--review-source", "dialogue")["task"]["task_id"]
    args = f.run_args(root)
    args[args.index("--max-requests") + 1] = "5"

    def task_call(call_id, agent, prompt, mode="isolated"):
        return {"tool_calls": [{"index": 0, "id": call_id, "function": {"name": "Task", "arguments":
                json.dumps({"subagent_type": agent, "prompt": prompt, "mode": mode}, ensure_ascii=False)}}]}

    def chunks(number):
        req = f.state.calls[number - 1]
        last = req["messages"][-1]
        if number == 1:
            delta = task_call("root-to-mid", "coordinator", "核对 K-19 并汇总；交接签名 D-804")
        elif number == 2:
            delta = task_call("mid-to-leaf", "review", "请核对 K-19", "fork" if scenario == "resume" else "isolated")
        elif "tools" not in req:
            delta = (task_call("too-deep", "review", "再创建一层") if scenario == "leaf-overflow"
                     else {"content": json.dumps({"summary": "凭单 K-19", "findings": [], "unresolved": []})})
        elif last.get("tool_call_id") == "mid-to-leaf":
            text = last["content"]
            summary = ("已核对 K-19" if "凭单 K-19" in text else
                       "已记录深度拒绝" if "最大委派深度" in text else "结果缺失")
            delta = {"content": json.dumps({"summary": summary, "findings": [], "unresolved": []})}
        else:
            delta = {"content": "根任务已接回汇总"}
        return [{"choices": [{"delta": delta, "finish_reason": "tool_calls" if "tool_calls" in delta else "stop"}],
                 "usage": {"prompt_tokens": 20, "completion_tokens": 5}}]

    f.state.response_chunks = chunks
    if scenario == "cancel-in-flight":
        # 只跑到叶子发出请求。通过根 CLI 取消，逐层保留未知事实。
        f.task_id = root
        proc = f.launch()
        try:
            assert f.state.entered.wait(10)
            f.invoke(worker, "cancel", root, "--session", f.session_id, "--request-key", "stop")
            proc.communicate(timeout=10)
        finally:
            f.state.release.set()
        with f.database.read() as db:
            assert {r[0] for r in db.execute("SELECT status FROM tasks WHERE root_task_id=?", (root,))} == {"needs_review"}
            assert db.execute("SELECT count(*) FROM background_runs WHERE finished_at IS NULL AND uncertain=1").fetchone()[0] == 1
        assert len(f.state.calls) == 3
        return

    if scenario in {"resume", "cancel-before-claim"}:
        # 在两个祖先都退出的持久边界检查槽，再由一个全新的 Supervisor 接手。
        assert f.invoke(worker, "run", *args, "--dispatch-reviews")["task_status"] == "waiting_children"
        with f.database.read() as db:
            outer = db.execute("SELECT invocation_id FROM tool_invocations WHERE task_id=?", (root,)).fetchone()[0]
        assert f.invoke(worker, "run", *args, "--dispatch-reviews", "--review-phase", "child",
                        "--review-invocation", outer)["task_status"] == "waiting_children"
        with f.database.read() as db:
            states = db.execute("SELECT status FROM tasks WHERE root_task_id=? ORDER BY rowid", (root,)).fetchall()
            assert [r[0] for r in states] == ["waiting_children", "waiting_children", "queued"]
            assert not db.execute("SELECT 1 FROM background_runs WHERE finished_at IS NULL").fetchone()
        if scenario == "cancel-before-claim":
            f.invoke(worker, "cancel", root, "--session", f.session_id, "--request-key", "stop")
            with f.database.read() as db:
                assert [r[0] for r in db.execute("SELECT status FROM tasks WHERE root_task_id=?", (root,))] == ["cancelled"] * 3
                assert [r[0] for r in db.execute("SELECT status FROM tool_invocations")] == ["cancelled"] * 2
            assert len(f.state.calls) == 2
            return

    supervisor = "mo_harness.tasks.supervisor"
    if scenario == "approval":
        with ThreadPoolExecutor(max_workers=1) as pool:
            running = pool.submit(f.invoke, supervisor, "run", *args)
            until = time.monotonic() + 8
            while time.monotonic() < until:
                pending = f.invoke(worker, "approvals", root, "--session", f.session_id)
                if pending or running.done():
                    break
            assert len(pending) == 1 and len(f.state.calls) == 2
            question = pending[0]["approval_id"]
            wrong_root = f.invoke(worker, "answer", f.task_id, question, "--session", f.session_id, "--allow", check=False)
            assert wrong_root.returncode and "不属于当前任务" in wrong_root.stderr
            assert f.invoke(worker, "answer", root, question, "--session", f.session_id, "--allow")["created"]
            final = running.result(timeout=10)
    else:
        final = f.invoke(supervisor, "run", *args)
    assert final["task_status"] == "paused", final
    requests = f.state.calls
    assert [tool["function"]["name"] for tool in requests[1]["tools"]] == ["Task"]
    expected = 4 if limit == 1 else 5
    assert len(requests) == expected
    if limit == 2:
        assert "tools" not in requests[2]
    inner, outer = (req["messages"][-1] for req in requests[-2:])
    assert (inner["tool_call_id"], outer["tool_call_id"]) == ("mid-to-leaf", "root-to-mid")
    if scenario in {"resume", "approval"}:
        if scenario == "resume":
            assert "D-804" in requests[2]["messages"][-1]["content"]
        assert json.loads(inner["content"])["summary"] == "凭单 K-19"
        assert json.loads(outer["content"])["summary"] == "已核对 K-19"
    else:
        assert f"最大委派深度 {limit}" in inner["content"]
        assert json.loads(outer["content"])["summary"] == "已记录深度拒绝"
    with f.database.read() as db:
        states = [r[0] for r in db.execute("SELECT status FROM tasks WHERE root_task_id=? ORDER BY rowid", (root,))]
        assert states == (["paused", "succeeded"] if limit == 1 else
                          ["paused", "succeeded", "failed" if scenario == "leaf-overflow" else "succeeded"])
        assert not db.execute("SELECT 1 FROM background_runs WHERE finished_at IS NULL").fetchone()
        assert db.execute("SELECT count(DISTINCT deadline) FROM background_runs").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM task_events WHERE event_type='background_review_resumed'").fetchone()[0] == limit
        if limit == 1:
            assert db.execute("SELECT status FROM tool_invocations WHERE task_id<>?", (root,)).fetchone()[0] == "denied"
    assert (f.row()["requests_used"], f.row()["tokens_charged"]) == (expected, expected * 25)
