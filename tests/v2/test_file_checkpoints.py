"""实际受管理 send 的文件写入、回退冲突及未确认回退恢复。"""

import asyncio
from copy import deepcopy
from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path

import pytest

from mo_harness.config import ModelSpec, Settings
from mo_harness.runtime import file_checkpoints as checkpoints
from mo_harness.runtime import loop
from mo_harness.runtime.recovery import RecoveryRequired
from mo_harness.storage import transcript as transcript_module
from mo_harness.storage.database import Database
from mo_harness.storage.event_store import EventStore
from mo_harness.storage.execution_store import ExecutionStore
from mo_harness.storage.task_store import TaskStore
from mo_harness.tasks.models import InvocationStatus, SessionRecord
from mo_harness.tools.files import Edit, Read, Write


class FileProvider:
    def __init__(self, calls):
        self.calls = calls
        self.requests = []

    async def stream(self, spec, system, messages, tools):
        # 仅替换网络模型；真实流组装、Session、工具及持久化保持。
        self.requests.append(deepcopy(messages))
        if len(self.requests) == 1:
            delta = {"tool_calls": [
                {"index": index, "id": f"file-{index}", "function": {
                    "name": name, "arguments": json.dumps(values, ensure_ascii=False),
                }} for index, (name, values) in enumerate(self.calls)
            ]}
        else:
            delta = {"content": "文件轮次完成"}
        yield {"choices": [{"delta": delta}],
               "usage": {"prompt_tokens": 20, "completion_tokens": 5}}


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "config_dir", lambda: tmp_path / "config")
    monkeypatch.setattr(loop, "workspace_root", lambda: tmp_path)
    monkeypatch.setattr(transcript_module, "project_slug", lambda _: "file-fixture")

    def make_session(provider, **resume):
        return loop.Session(
            cwd=tmp_path,
            model=ModelSpec("fixture", "https://invalid.local", "MO_FIXTURE_KEY"),
            provider=provider,
            settings=Settings(sandbox="off", permission_mode="acceptEdits"),
            tools={"Read": Read(), "Write": Write(), "Edit": Edit()},
            skills={}, commands={}, agents={}, hook_settings=[],
            sessions_dir=tmp_path / "transcripts", system_prompt="真实文件工具联调",
            **resume,
        )

    def run(calls):
        provider = FileProvider(calls)
        session = make_session(provider)
        database = Database(tmp_path / "managed.sqlite3")
        database.initialize()
        tasks = TaskStore(database)
        now = datetime.now(UTC)
        tasks.create_session(SessionRecord(
            session_id=session.transcript.session_id,
            requested_cwd=str(session.requested_cwd), cwd=str(session.cwd),
            transcript_path=str(session.transcript.path), config_version="fixture",
            created_at=now, updated_at=now,
        ))
        task = tasks.submit_task(session.transcript.session_id, "核对受控文件闭环").task
        execution = ExecutionStore(database)
        execution.register_attempt(task.task_id, attempt_id="file-attempt")

        async def scenario():
            await session.start()
            try:
                return await session.send(
                    "执行文件操作", execution=execution,
                    task_id=task.task_id, attempt_id="file-attempt",
                )
            finally:
                await session.close()

        ended = asyncio.run(scenario())
        assert ended.reason == "done" and ended.text == "文件轮次完成"
        assert len(provider.requests) == 2
        paired = provider.requests[1][-1].blocks()
        assert [block["tool_use_id"] for block in paired] == [
            f"file-{index}" for index in range(len(calls))
        ]
        assert not any(block.get("is_error", False) for block in paired)
        entries = [json.loads(line) for line in
                   session.transcript.path.read_text(encoding="utf-8").splitlines()]
        assistant = next(item for item in entries if item.get("type") == "assistant"
                         and any(block.get("type") == "tool_use"
                                 for block in item["message"]["content"]))
        records = [execution.get_message_invocation(
            session.transcript.session_id, assistant["uuid"], f"file-{index}",
        ) for index in range(len(calls))]
        assert all(record.status == InvocationStatus.SUCCEEDED for record in records)
        assert session.tool_ctx.file_writer is None
        return session, execution, task, records

    return tmp_path, run, make_session


def checkpoint_row(execution, invocation_id):
    with execution.database.read() as connection:
        return connection.execute(
            "SELECT * FROM file_checkpoints WHERE invocation_id = ?", (invocation_id,),
        ).fetchone()


def access(session, task):
    return {"session_id": session.transcript.session_id,
            "task_id": task.task_id, "permissions": session.permissions}


def test_edit_keeps_external_change_after_counting_matches(prepared, monkeypatch):
    root, run, _ = prepared
    target = root / "changing.txt"
    target.write_text("alpha", encoding="utf-8")
    read_text = Path.read_text

    def change_after_read(path, *args, **kwargs):
        text = read_text(path, *args, **kwargs)
        # Read 使用 errors="replace"；在 Edit 首次读到唯一匹配后模拟外部编辑。
        if path == target and "errors" not in kwargs and text == "alpha":
            target.write_text("alpha alpha", encoding="utf-8")
        return text

    monkeypatch.setattr(Path, "read_text", change_after_read)
    with pytest.raises(checkpoints.FileCheckpointError, match="Edit 源文本在读取后已变化"):
        run([
            ("Read", {"file_path": target.name}),
            ("Edit", {"file_path": target.name, "old_string": "alpha", "new_string": "beta"}),
        ])
    assert target.read_bytes() == b"alpha alpha"


def test_send_tracks_real_edit_write_and_rewinds_bytes_in_reverse_order(prepared):
    root, run, _ = prepared
    original = b"\xef\xbb\xbfalpha\r\nnext\r\n"
    target = root / "tracked.txt"
    target.write_bytes(original)
    session, execution, task, records = run([
        ("Read", {"file_path": "tracked.txt"}),
        ("Edit", {"file_path": "tracked.txt", "old_string": "alpha", "new_string": "beta"}),
        ("Write", {"file_path": "tracked.txt", "content": "final\n"}),
        ("Write", {"file_path": "new/empty.txt", "content": ""}),
    ])
    # 重开事实存储后检查，避免只验证内存对象。
    execution = ExecutionStore(Database(execution.database.path))
    options = access(session, task)
    read, edit, write, created = records
    assert checkpoint_row(execution, read.invocation_id) is None
    edit_row = checkpoint_row(execution, edit.invocation_id)
    write_row = checkpoint_row(execution, write.invocation_id)
    new_row = checkpoint_row(execution, created.invocation_id)
    assert edit_row["before_bytes"] == original
    assert new_row["before_bytes"] is None and (root / "new/empty.txt").read_bytes() == b""
    assert all(row["state"] == "written" for row in (edit_row, write_row, new_row))
    raw_result = execution.get_tool_result(write.invocation_id)
    preview = checkpoints.preview_file_checkpoint(execution, write.invocation_id, **options)
    assert preview["can_restore"] and preview["matches_current"]
    assert preview["sha256"] == hashlib.sha256(target.read_bytes()).hexdigest()
    assert preview["size_bytes"] == len(target.read_bytes())
    assert preview["relative_path"] == "tracked.txt" and preview["generated_at"]
    assert preview["artifact_ref"] == f"file:{write.invocation_id}"
    assert preview["result_ref"] == write.result_ref
    assert "before_bytes" not in preview
    # 内容哈希之外，持久顺序也必须阻止越过后来的同文件操作。
    older = checkpoints.preview_file_checkpoint(execution, edit.invocation_id, **options)
    assert not older["can_restore"] and older["blocked_by"] == write.invocation_id
    with pytest.raises(checkpoints.FileCheckpointError):
        checkpoints.rewind_file_checkpoint(execution, edit.invocation_id, **options)
    checkpoints.rewind_file_checkpoint(execution, write.invocation_id, **options)
    assert target.read_bytes() == write_row["before_bytes"]
    checkpoints.rewind_file_checkpoint(execution, edit.invocation_id, **options)
    assert target.read_bytes() == original
    checkpoints.rewind_file_checkpoint(execution, created.invocation_id, **options)
    assert not (root / "new/empty.txt").exists()
    assert execution.get_tool_result(write.invocation_id) == raw_result
    events = EventStore(execution.database).read_events(task.task_id)
    assert len([event for event in events if event.event_type == "file_restore_completed"]) == 3
    assert all("before_bytes" not in event.payload.as_dict() for event in events)


def test_rewind_rejects_later_external_content_and_keeps_snapshot(prepared):
    root, run, _ = prepared
    session, execution, task, records = run([
        ("Write", {"file_path": "generated.txt", "content": "known\n"}),
    ])
    invocation = records[0]
    target = root / "generated.txt"
    later = b"user-edit\r\n\x00"
    target.write_bytes(later)
    options = access(session, task)
    preview = checkpoints.preview_file_checkpoint(execution, invocation.invocation_id, **options)
    assert not preview["can_restore"] and not preview["matches_current"]
    with pytest.raises(checkpoints.FileCheckpointError, match="后来已被修改"):
        checkpoints.rewind_file_checkpoint(execution, invocation.invocation_id, **options)
    assert target.read_bytes() == later
    row = checkpoint_row(execution, invocation.invocation_id)
    assert row["state"] == "written" and row["before_bytes"] is None
    assert execution.get_invocation(invocation.invocation_id) == invocation
    assert not execution.get_tool_result(invocation.invocation_id).is_error
    assert EventStore(execution.database).read_events(task.task_id)[-1].event_type == "file_restore_failed"


def test_resume_stops_when_rewind_changed_file_but_completion_commit_failed(prepared, monkeypatch):
    root, run, make_session = prepared
    original = b"original\r\n"
    target = root / "tracked.txt"
    target.write_bytes(original)
    session, execution, task, records = run([
        ("Read", {"file_path": "tracked.txt"}),
        ("Write", {"file_path": "tracked.txt", "content": "changed\n"}),
    ])
    invocation = records[1]
    raw_result = execution.get_tool_result(invocation.invocation_id)
    original_append = checkpoints.append_event

    def fail_completion(connection, **values):
        if values["event_type"] == "file_restore_completed":
            raise RuntimeError("模拟回退完成事务提交失败")
        return original_append(connection, **values)

    # 文件替换已经真实发生；完成事件失败让整个完成事务回滚。
    with monkeypatch.context() as context:
        context.setattr(checkpoints, "append_event", fail_completion)
        with pytest.raises(checkpoints.FileCheckpointError, match="模拟回退完成"):
            checkpoints.rewind_file_checkpoint(
                execution, invocation.invocation_id, **access(session, task),
            )
    assert target.read_bytes() == original
    execution = ExecutionStore(Database(execution.database.path))
    row = checkpoint_row(execution, invocation.invocation_id)
    assert row["state"] == "restoring" and row["before_bytes"] == original
    assert execution.get_tool_result(invocation.invocation_id) == raw_result
    transcript_before = session.transcript.path.read_bytes()
    events_before = EventStore(execution.database).read_events(task.task_id)
    provider = FileProvider([])
    with pytest.raises(RecoveryRequired) as caught:
        make_session(
            provider, resume_from=session.transcript.path,
            resume_execution=execution, resume_session_id=session.transcript.session_id,
        )
    assert any(invocation.invocation_id in issue and "restoring" in issue
               for issue in caught.value.issues)
    paired = [block for message in caught.value.messages for block in message.blocks()
              if block.get("type") == "tool_result" and block.get("tool_use_id") == "file-1"]
    assert paired and paired[0]["content"] == raw_result.content
    assert not paired[0].get("is_error", False)
    assert provider.requests == []
    assert target.read_bytes() == original
    assert session.transcript.path.read_bytes() == transcript_before
    assert EventStore(execution.database).read_events(task.task_id) == events_before
