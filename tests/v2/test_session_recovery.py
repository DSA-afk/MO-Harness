"""真实 Session 恢复入口：跨进程确认结果复用及未知副作用停止。"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import threading

import pytest

from mo_harness.config import ModelSpec, Settings
from mo_harness.runtime import loop
from mo_harness.runtime.recovery import RecoveryRequired, recover_history
from mo_harness.security.hooks import HookRegistration
from mo_harness.storage.database import Database
from mo_harness.storage.event_store import EventStore
from mo_harness.storage import jsonl_io
from mo_harness.storage.execution_store import ExecutionStore, ExecutionStoreError
from mo_harness.storage.task_store import TaskStore
from mo_harness.tasks.models import InvocationStatus, SessionRecord
from mo_harness.tools.base import Tool, ToolResult


class FixtureRead(Tool):
    name = "Read"
    description = "记录测试执行标记，并返回受控正文"
    read_only = True
    input_schema = {
        "type": "object", "required": ["file_path"],
        "properties": {"file_path": {"type": "string"}},
    }

    def __init__(self, root, mode):
        self.root, self.mode = root, mode

    async def run(self, values, context):
        if self.mode == "recovered":
            raise AssertionError("恢复不得重新执行工具")
        target = values["file_path"]
        # 此标记代表已经发生的外部副作用；只写本次临时目录。
        with (self.root / "effects.txt").open("a", encoding="utf-8") as handle:
            handle.write(target + "\n")
        if self.mode == "running" and target == "uncertain.txt":
            # running 已提交且副作用已经发生，尚未返回或提交 ToolResult。
            os._exit(73)
        return ToolResult(f"已确认正文:{target}")


class FixtureProvider:
    def __init__(self, mode):
        self.mode, self.requests = mode, []

    async def stream(self, spec, system, messages, tools):
        self.requests.append(deepcopy(messages))
        if self.mode == "recovered":
            delta = {"content": "恢复后继续完成"}
        else:
            paths = (
                ["first.txt", ".ssh/fixture-key", ".ssh/second-key", "last.txt"]
                if self.mode == "completed"
                else ["first.txt", "uncertain.txt", "remaining.txt"]
            )
            delta = {"tool_calls": [
                {"index": index, "id": f"call-{index}", "function": {
                    "name": "Read", "arguments": json.dumps({"file_path": path}),
                }} for index, path in enumerate(paths)
            ]}
        yield {"choices": [{"delta": delta}],
               "usage": {"prompt_tokens": 20, "completion_tokens": 5}}


def make_session(root, provider, mode, **resume):
    # 避免读取用户配置；会话、权限、流组装、数据库及转录仍使用真实实现。
    loop.config_dir = lambda: root / "config"
    loop.workspace_root = lambda: root
    return loop.Session(
        cwd=root, model=ModelSpec("fixture", "https://invalid.local", "MO_FIXTURE_KEY"),
        provider=provider, settings=Settings(sandbox="off"),
        tools={"Read": FixtureRead(root, mode)}, skills={}, commands={}, agents={},
        hook_settings=[], sessions_dir=root / "transcripts", system_prompt="恢复联调",
        **resume,
    )


async def crash_worker(root, mode):
    session = make_session(root, FixtureProvider(mode), mode)
    database = Database(root / "managed.sqlite3")
    database.initialize()
    tasks = TaskStore(database)
    now = datetime.now(UTC)
    tasks.create_session(SessionRecord(
        session_id=session.transcript.session_id,
        requested_cwd=str(session.requested_cwd), cwd=str(session.cwd),
        transcript_path=str(session.transcript.path), config_version="fixture",
        created_at=now, updated_at=now,
    ))
    task = tasks.submit_task(session.transcript.session_id, "核对跨进程恢复").task
    execution = ExecutionStore(database)
    execution.register_attempt(task.task_id, attempt_id="attempt")
    identity = {
        "session_id": session.transcript.session_id, "task_id": task.task_id,
        "transcript_path": str(session.transcript.path),
    }
    (root / "identity.json").write_text(json.dumps(identity), encoding="utf-8")
    session.hooks.registrations = [
        HookRegistration("PostToolUse", "Read", "fixture", 1.0, False, "fixture"),
    ]

    async def hook_process(registration, payload):
        return registration, 0, json.dumps({"hookSpecificOutput": {
            "additionalContext": "已保存的后置反馈",
        }}, ensure_ascii=False), ""

    session.hooks._run_one = hook_process
    original_append = session.transcript.append

    def append_until_results(message, **fields):
        if mode == "completed" and any(
            block.get("type") == "tool_result" for block in message.blocks()
        ):
            # 真实结果与后置返回均已提交，结果消息尚未写回，直接终止进程。
            os._exit(73)
        return original_append(message, **fields)

    session.transcript.append = append_until_results
    await session.start()
    await session.send(
        "执行跨进程场景", execution=execution,
        task_id=task.task_id, attempt_id="attempt",
    )
    raise AssertionError("没有到达约定的进程中断窗口")


def interrupted_session(tmp_path, mode):
    project = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [sys.executable, "-B", str(Path(__file__).resolve()), "--crash-worker",
         str(tmp_path), mode],
        cwd=project, capture_output=True, timeout=20,
        env={**os.environ, "PYTHONPATH": str(project / "src"),
             "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert result.returncode == 73, (result.returncode, result.stdout, result.stderr)
    identity = json.loads((tmp_path / "identity.json").read_text(encoding="utf-8"))
    execution = ExecutionStore(Database(tmp_path / "managed.sqlite3"))
    path = Path(identity["transcript_path"])
    entries = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    entry = next(item for item in entries if item["type"] == "assistant")
    assert entries[-1]["uuid"] == entry["uuid"]
    return identity, execution, path, entry


def test_resume_reuses_committed_batch_and_returns_paired_history_to_model(tmp_path, monkeypatch):
    with monkeypatch.context() as context:
        context.setattr(loop, "config_dir", lambda: tmp_path / "config")
        context.setattr(loop, "workspace_root", lambda: tmp_path)
        identity, execution, path, entry = interrupted_session(tmp_path, "completed")
        effects_before = (tmp_path / "effects.txt").read_bytes()
        events_before = EventStore(execution.database).read_events(identity["task_id"])
        task_before = TaskStore(execution.database).get_task(identity["task_id"])
        original_bytes = path.read_bytes()
        provider = FixtureProvider("recovered")
        reads, statements = [], []
        read = execution.database.read

        @contextmanager
        def trace_read():
            with read() as connection:
                reads.append(connection)
                connection.set_trace_callback(statements.append)
                yield connection

        with monkeypatch.context() as traced:
            traced.setattr(execution.database, "read", trace_read)
            session = make_session(
                tmp_path, provider, "recovered", resume_from=path,
                resume_execution=execution, resume_session_id=identity["session_id"],
            )
        # 会话定位单独核验；文件读取完成后，两个成功和两个拒绝共用一个事实视图。
        assert len(reads) == 2
        assert sum("event_type = 'tool_rejected'" in sql for sql in statements) == 1
        assert session.transcript.session_id == identity["session_id"]
        assert session.transcript.path == path
        paired = session.messages[-1].blocks()
        assert [block["tool_use_id"] for block in paired] == ["call-0", "call-1", "call-2", "call-3"]
        assert [block.get("is_error", False) for block in paired] == [False, True, True, False]
        assert "已确认正文:first.txt" in paired[0]["content"]
        assert "已保存的后置反馈" in paired[0]["content"]
        assert "已确认正文:last.txt" in paired[3]["content"]
        appended = path.read_bytes()[len(original_bytes):].decode("utf-8").splitlines()
        result_entry = json.loads(appended[0])
        assert result_entry["parentUuid"] == entry["uuid"]
        assert result_entry["message"]["content"] == paired

        async def scenario():
            await session.start()
            try:
                return await session.send(
                    "从确认结果继续", execution=execution,
                    task_id=identity["task_id"], attempt_id="attempt",
                )
            finally:
                await session.close()

        ended = asyncio.run(scenario())
        assert ended.reason == "done" and len(provider.requests) == 1
        restored = provider.requests[0]
        assistant_position = next(index for index, message in enumerate(restored) if message.tool_uses())
        assert restored[assistant_position + 1].blocks() == paired
        assert (tmp_path / "effects.txt").read_bytes() == effects_before
        assert effects_before.decode("utf-8").splitlines() == ["first.txt", "last.txt"]
        assert EventStore(execution.database).read_events(identity["task_id"]) == events_before
        assert TaskStore(execution.database).get_task(identity["task_id"]) == task_before


@pytest.mark.parametrize("duplicate", [False, True], ids=["missing", "duplicate"])
def test_resume_rejects_missing_or_duplicate_denial_facts(tmp_path, monkeypatch, duplicate):
    monkeypatch.setattr(loop, "config_dir", lambda: tmp_path / "config")
    monkeypatch.setattr(loop, "workspace_root", lambda: tmp_path)
    identity, execution, path, _ = interrupted_session(tmp_path, "completed")
    with execution.database.transaction() as connection:
        rows = connection.execute(
            "SELECT event_id, payload_json FROM task_events WHERE task_id = ? "
            "AND event_type = 'tool_rejected' ORDER BY seq", (identity["task_id"],),
        ).fetchall()
        assert len(rows) == 2
        if duplicate:
            connection.execute("UPDATE task_events SET payload_json = ? WHERE event_id = ?",
                               (rows[0]["payload_json"], rows[1]["event_id"]))
        else:
            connection.execute("UPDATE task_events SET event_type = 'other' WHERE event_id = ?",
                               (rows[0]["event_id"],))
    original = path.read_bytes()
    provider = FixtureProvider("recovered")
    with pytest.raises(ExecutionStoreError, match="拒绝调用缺少匹配的拒绝原因事实"):
        make_session(tmp_path, provider, "recovered", resume_from=path,
                     resume_execution=execution, resume_session_id=identity["session_id"])
    assert path.read_bytes() == original and provider.requests == []


def test_recovery_waits_for_projection_to_finish_append(tmp_path, monkeypatch):
    identity, execution, path, _ = interrupted_session(tmp_path, "completed")
    contended = threading.Event()
    lock = jsonl_io._set_lock

    def trace_lock(handle, *, acquire):
        try:
            return lock(handle, acquire=acquire)
        except OSError:
            contended.set()
            raise

    monkeypatch.setattr(jsonl_io, "_set_lock", trace_lock)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with jsonl_io._locked(path, 5.0), path.open("ab") as log:
            # 投递器仍持锁时只写一半，等到恢复方实际争用锁才补齐该行。
            log.write(b'{"type":"system"')
            log.flush()
            recovering = pool.submit(
                recover_history, path, execution=execution, session_id=identity["session_id"],
                requested_cwd=tmp_path, cwd=tmp_path.resolve(),
            )
            assert contended.wait(3)
            log.write(b',"subtype":"task_event"}\n')
        messages, _, paired = recovering.result(timeout=5)
    assert paired is messages[-1] and len(paired.blocks()) == 4


def test_resume_stops_after_process_dies_with_unconfirmed_side_effect(tmp_path, monkeypatch):
    with monkeypatch.context() as context:
        context.setattr(loop, "config_dir", lambda: tmp_path / "config")
        context.setattr(loop, "workspace_root", lambda: tmp_path)
        identity, execution, path, entry = interrupted_session(tmp_path, "running")
        effects_before = (tmp_path / "effects.txt").read_bytes()
        transcript_before = path.read_bytes()
        events_before = EventStore(execution.database).read_events(identity["task_id"])
        unknown = execution.get_message_invocation(identity["session_id"], entry["uuid"], "call-1")
        assert unknown.status == InvocationStatus.RUNNING
        from mo_harness.storage.work_state import read_work_state
        with execution.database.read() as db:
            work = read_work_state(db, identity["task_id"])
        assert [(i["invocation_id"], i["status"]) for i in work["unresolved_invocations"]] == [
            (unknown.invocation_id, "running")]
        # 同名 Read 自报只读，实际实现已写入副作用；该调用仍须人工核对。
        assert work["unresolved_invocations"][0]["recovery_capability"] == "manual_review"
        assert work["unresolved_invocations"][0]["logical_operation_id"] == unknown.logical_operation_id
        assert execution.get_tool_result(unknown.invocation_id) is None
        assert effects_before.decode("utf-8").splitlines() == ["first.txt", "uncertain.txt"]
        provider = FixtureProvider("recovered")
        with pytest.raises(RecoveryRequired) as caught:
            make_session(
                tmp_path, provider, "recovered", resume_from=path,
                resume_execution=execution, resume_session_id=identity["session_id"],
            )
        recovered = caught.value.messages[-1].blocks()
        assert "已确认正文:first.txt" in recovered[0]["content"]
        assert "已保存的后置反馈" in recovered[0]["content"]
        assert not recovered[0].get("is_error", False)
        assert recovered[1]["is_error"] is True
        assert any(unknown.invocation_id in issue and "running" in issue and "人工确认原操作" in issue
                   for issue in caught.value.issues)
        assert execution.get_invocation(unknown.invocation_id) == unknown
        assert execution.get_message_invocation(identity["session_id"], entry["uuid"], "call-2") is None
        assert provider.requests == []
        assert path.read_bytes() == transcript_before
        assert (tmp_path / "effects.txt").read_bytes() == effects_before
        assert EventStore(execution.database).read_events(identity["task_id"]) == events_before


if __name__ == "__main__":
    assert sys.argv[1] == "--crash-worker"
    asyncio.run(crash_worker(Path(sys.argv[2]), sys.argv[3]))
