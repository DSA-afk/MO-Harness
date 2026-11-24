"""V2-02 文件投递风险：仅本次临时库、日志和受控子进程。"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

import pytest

from mo_harness.core.messages import Message
from mo_harness.security.hooks import HookEngine, HookRegistration
from mo_harness.storage.database import Database
from mo_harness.storage import event_projection as projection_module
from mo_harness.storage import jsonl_io
from mo_harness.storage.event_projection import EventProjection, ProjectionError
from mo_harness.storage.event_store import EventStore
from mo_harness.storage.jsonl_io import JsonlConflict, JsonlWriteError, append_jsonl
from mo_harness.storage.task_store import TaskStore
from mo_harness.storage.transcript import Transcript, load_messages
from mo_harness.tasks.models import JsonObject, SessionRecord


@pytest.fixture
def fixture(tmp_path):
    path = tmp_path / "session.jsonl"
    database = Database(tmp_path / "projection.sqlite3")
    database.initialize()
    stamp = datetime(2026, 11, 5, tzinfo=UTC)
    tasks = TaskStore(database)
    tasks.create_session(SessionRecord(
        session_id="session", requested_cwd=str(tmp_path), cwd=str(tmp_path),
        transcript_path=str(path), config_version="fixture", created_at=stamp, updated_at=stamp,
    ))
    task = tasks.submit_task("session", "验证文件投递", request_key="request").task
    return database, tasks, task, path


def records(path):
    # JSONL 的每个非空行都必须是可解析对象；不借宽松读取掩盖坏行。
    values = [json.loads(raw) for raw in path.read_text(encoding="utf-8").splitlines() if raw.strip()]
    assert all(isinstance(item, dict) for item in values)
    return values


def child_env():
    return dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[2] / "src"),
                PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")


def spawn(code, *args, stdin=None):
    return subprocess.Popen(
        [sys.executable, "-B", "-c", code, *map(str, args)], env=child_env(),
        stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )


def test_flush_watermark_keeps_message_shape_chain_and_replay(fixture, monkeypatch):
    database, tasks, task, path = fixture
    transcript = Transcript(path, "session", path.parent)
    first = transcript.append(Message("user", "保留用户消息"))
    tasks.save_plan(task.task_id, expected_version=1, plan="计划", budget=JsonObject(), steps=())
    tasks.save_plan(task.task_id, expected_version=2, plan="调整后计划", budget=JsonObject(), steps=())
    projection = EventProjection(database)
    assert projection.flush_task(task.task_id, through_seq=1) == 1
    assert [item["task_event"]["seq"] for item in records(path) if "task_event" in item] == [1]
    seen_prefix, syncs = [], []
    loads, fsync = json.loads, os.fsync
    def counted_loads(data, *args, **kwargs):
        if isinstance(data, str) and "保留用户消息" in data:
            seen_prefix.append(data)
        return loads(data, *args, **kwargs)
    def counted_sync(fd):
        syncs.append(fd)
        return fsync(fd)
    with monkeypatch.context() as counted:
        counted.setattr(jsonl_io.json, "loads", counted_loads)
        counted.setattr(jsonl_io.os, "fsync", counted_sync)
        assert projection.flush_task(task.task_id, through_seq=3) == 2
    assert len(seen_prefix) == len(syncs) == 1
    assert [item["task_event"]["seq"] for item in records(path) if "task_event" in item] == [1, 2, 3]
    before_replay = path.read_bytes()
    assert projection.flush_task(task.task_id, through_seq=3) == 0
    assert path.read_bytes() == before_replay
    second = transcript.append(Message("assistant", [{"type": "text", "text": "保留助手消息"}]))
    messages = [item for item in records(path) if item["type"] in {"user", "assistant"}]
    assert messages[0]["uuid"] == first and messages[0]["parentUuid"] is None
    assert messages[1]["uuid"] == second and messages[1]["parentUuid"] == first
    assert messages[1]["message"]["content"] == [{"type": "text", "text": "保留助手消息"}]
    assert [(item.role, item.text()) for item in load_messages(path)] == [
        ("user", "保留用户消息"), ("assistant", "保留助手消息"),
    ]
    assert EventStore(database).list_pending() == ()


def test_write_failure_keeps_committed_task_pending_and_retryable(fixture, monkeypatch):
    database, tasks, task, path = fixture
    projection = EventProjection(database)
    real_append = projection_module.append_jsonl_batch

    def fail_write(*args, **kwargs):
        raise OSError("fixture write failure")

    monkeypatch.setattr(projection_module, "append_jsonl_batch", fail_write)
    with pytest.raises(ProjectionError):
        projection.flush_task(task.task_id, through_seq=1)
    assert tasks.get_task(task.task_id) == task and not path.exists()
    pending = EventStore(database).list_pending()[0]
    assert pending.attempts == 1 and pending.last_error_code == "projection_failed"
    monkeypatch.setattr(projection_module, "append_jsonl_batch", real_append)
    assert projection.flush_task(task.task_id, through_seq=1) == 1
    assert len(records(path)) == 1 and EventStore(database).list_pending() == ()


def test_same_identity_different_log_content_stops_confirmation(fixture):
    database, tasks, task, path = fixture
    tasks.save_plan(task.task_id, expected_version=1, plan="计划", budget=JsonObject(), steps=())
    first, event = EventStore(database).read_events(task.task_id)
    append_jsonl(path, {"event_id": event.event_id, "type": "system", "content": "冲突内容"})
    original = path.read_bytes()
    with pytest.raises(ProjectionError) as caught:
        EventProjection(database).flush_task(task.task_id, through_seq=2)
    assert isinstance(caught.value.__cause__, JsonlConflict)
    assert path.read_bytes() == original
    assert EventStore(database).list_pending()[0].event.event_id == first.event_id


def test_process_exit_after_file_sync_before_database_ack_does_not_duplicate(fixture):
    database, tasks, task, path = fixture
    task = tasks.save_plan(task.task_id, expected_version=1, plan="计划", budget=JsonObject(), steps=())
    code = """
import os, sys
from mo_harness.storage.database import Database
from mo_harness.storage.event_projection import EventProjection
from mo_harness.storage.event_store import EventStore
def stop_before_ack(self, event_ids):
    os._exit(73)
EventStore.mark_delivered_batch = stop_before_ack
EventProjection(Database(sys.argv[1])).flush_task(sys.argv[2], through_seq=2)
"""
    with spawn(code, database.path, task.task_id) as child:
        stdout, stderr = child.communicate(timeout=10)
        assert child.returncode == 73, (stdout, stderr)
    original = path.read_bytes()
    assert [entry["task_event"]["seq"] for entry in records(path)] == [1, 2]
    assert len(EventStore(database).pending_for_task(task.task_id, through_seq=2)) == 2
    assert EventProjection(Database(database.path)).flush_task(task.task_id, through_seq=2) == 2
    assert path.read_bytes() == original
    assert EventStore(database).list_pending() == ()
    assert tasks.get_task(task.task_id) == task


def test_killed_partial_writer_releases_lock_and_recovery_restores_valid_jsonl(fixture):
    database, _, task, path = fixture
    transcript = Transcript(path, "session", path.parent)
    transcript.append(Message("user", "中断前的消息"))
    original = path.read_bytes()
    fragment = b'{"type":"system","event_id":'
    code = """
import os, sys
from pathlib import Path
from mo_harness.storage.jsonl_io import _locked
path = Path(sys.argv[1])
with _locked(path, 2.0):
    with path.open('ab') as handle:
        handle.write(b'{"type":"system","event_id":')
        handle.flush()
        os.fsync(handle.fileno())
        print('ready', flush=True)
        sys.stdin.buffer.read(1)
"""
    with spawn(code, path, stdin=subprocess.PIPE) as child:
        try:
            pool = ThreadPoolExecutor(max_workers=1)
            ready = pool.submit(child.stdout.readline)
            try:
                assert ready.result(timeout=10).strip() == b"ready"
            finally:
                if not ready.done() and child.poll() is None:
                    child.kill()
                    child.wait(timeout=5)
                pool.shutdown(wait=True)
            # 子进程持有真实系统锁，父进程不能越过锁修改文件。
            with pytest.raises(JsonlWriteError, match="写锁超时"):
                append_jsonl(path, {"type": "system"}, timeout=0.05)
            assert path.read_bytes() == original + fragment
        finally:
            if child.poll() is None:
                child.kill()
            child.communicate(timeout=5)

    # 强制结束后应释放系统锁；补投成功还必须恢复合法 JSONL，不能只补换行。
    assert EventProjection(database).flush_task(task.task_id, through_seq=1) == 1
    saved = records(path)
    assert path.read_bytes().startswith(original)
    assert [item["event_id"] for item in saved if "event_id" in item] == [
        EventStore(database).read_events(task.task_id)[0].event_id,
    ]
    assert [(item.role, item.text()) for item in load_messages(path)] == [("user", "中断前的消息")]
    # 修复还必须保留原始残片，不能仅靠删除坏行使格式断言通过。
    archived = list(path.parent.glob(path.name + ".interrupted-*.bin"))
    assert len(archived) == 1 and archived[0].read_bytes() == fragment


@pytest.mark.parametrize("stage", ["sync", "publish"])
def test_archive_failure_preserves_log_and_pending_until_retry(fixture, monkeypatch, stage):
    database, _, task, path = fixture
    transcript = Transcript(path, "session", path.parent)
    transcript.append(Message("user", "完整前缀必须保留"))
    prefix = path.read_bytes()
    # 跨越尾部扫描块边界，同时核验前缀定位与残片逐字保留。
    fragment = b'{"content":"' + b"x" * 9000
    path.write_bytes(prefix + fragment)
    real_rename = Path.rename

    def fail_sync(fd):
        raise OSError("fixture archive sync failure")

    def fail_publish(source, target):
        if source.name.startswith(path.name + ".interrupted-"):
            raise OSError("fixture archive publish failure")
        return real_rename(source, target)

    with monkeypatch.context() as fault:
        if stage == "sync":
            fault.setattr(jsonl_io.os, "fsync", fail_sync)
        else:
            fault.setattr(Path, "rename", fail_publish)
        with pytest.raises(ProjectionError):
            EventProjection(database).flush_task(task.task_id, through_seq=1)

    assert path.read_bytes() == prefix + fragment
    pending = EventStore(database).list_pending()
    assert len(pending) == 1 and pending[0].attempts == 1
    assert not list(path.parent.glob(path.name + ".interrupted-*.bin"))
    assert EventProjection(database).flush_task(task.task_id, through_seq=1) == 1
    assert path.read_bytes().startswith(prefix)
    assert len(records(path)) == 2
    archived = list(path.parent.glob(path.name + ".interrupted-*.bin"))
    assert len(archived) == 1 and archived[0].read_bytes() == fragment
    assert EventStore(database).list_pending() == ()


def test_complete_record_without_newline_is_reused_without_archiving(fixture):
    database, tasks, task, path = fixture
    tasks.save_plan(task.task_id, expected_version=1, plan="计划", budget=JsonObject(), steps=())
    projection = EventProjection(database)
    page = EventStore(database).pending_for_task(task.task_id, through_seq=2)
    entries = [projection._entry(item) for item in page]
    encoded = json.dumps(entries[0], ensure_ascii=False).encode("utf-8")
    path.write_bytes(encoded)
    # 第一行已经完整、尚未确认，批次只需修好换行并追加第二行。
    assert projection.flush_task(task.task_id, through_seq=2) == 2
    assert path.read_bytes().startswith(encoded + b"\n")
    assert records(path) == entries
    assert not list(path.parent.glob(path.name + ".interrupted-*"))


def test_invalid_middle_line_blocks_ack_without_rewriting_log(fixture):
    database, _, task, path = fixture
    original = b'{"type":"system"}\n{broken\n{"type":"system"}\n'
    path.write_bytes(original)
    with pytest.raises(ProjectionError) as caught:
        EventProjection(database).flush_task(task.task_id, through_seq=1)
    assert isinstance(caught.value.__cause__, JsonlWriteError)
    assert path.read_bytes() == original
    assert len(EventStore(database).list_pending()) == 1


def test_real_message_hook_reads_transcript_before_and_after_task_projection(fixture):
    database, _, task, path = fixture
    transcript = Transcript(path, "session", path.parent)
    transcript.append(Message("user", [{"type": "text", "text": "验收输入"}]))
    transcript.append(Message("assistant", [{"type": "text", "text": "验收回复"}]))

    # 使用真实 Hook 引擎和独立进程，严格解析每行，再按既有消息类型消费正文。
    # 夹具只报告实际看到的内容，不模拟用户的外部策略或任务执行结果。
    script = path.parent / "transcript consumer.py"
    script.write_text(
        "import json, sys\n"
        "from pathlib import Path\n"
        "sys.stdout.reconfigure(encoding='utf-8')\n"
        "payload = json.load(sys.stdin)\n"
        "with Path(payload['transcript_path']).open(encoding='utf-8') as source:\n"
        "    rows = [json.loads(line) for line in source if line.strip()]\n"
        "seen = {\n"
        "    'session_id': payload['session_id'],\n"
        "    'event': payload['hook_event_name'],\n"
        "    'stop_hook_active': payload['stop_hook_active'],\n"
        "    'types': [row['type'] for row in rows],\n"
        "    'messages': [row['message'] for row in rows\n"
        "                 if row['type'] in ('user', 'assistant')],\n"
        "}\n"
        "json.dump({'systemMessage': json.dumps(seen, ensure_ascii=False)},\n"
        "          sys.stdout, ensure_ascii=False)\n",
        encoding="utf-8",
    )
    argv = [sys.executable, "-I", "-B", str(script)]
    command = subprocess.list2cmdline(argv) if os.name == "nt" else shlex.join(argv)
    registration = HookRegistration(
        event="Stop", matcher="", command=command, timeout=5.0,
        run_async=False, source="fixture",
    )

    async def consume_both():
        runner = HookEngine([registration], "session", path, path.parent)
        try:
            # 仅消费消息的 Hook 不等待无关任务事件；此时 outbox 仍未投递。
            assert len(EventStore(database).list_pending()) == 1
            before = await runner.run("Stop", stop_hook_active=False)
            assert len(EventStore(database).list_pending()) == 1
            # 明确补投后读取混合日志，消息消费结果必须保持一致。
            assert EventProjection(database).flush_task(task.task_id, through_seq=1) == 1
            after = await runner.run("Stop", stop_hook_active=False)
            return before, after
        finally:
            # 无论断言、执行还是解析失败，都完成引擎持有的进程清理。
            await runner.close()

    outcomes = asyncio.run(consume_both())
    for index, outcome in enumerate(outcomes):
        assert not outcome.blocked and len(outcome.notices) == 1
        seen = json.loads(outcome.notices[0])
        assert seen == {
            "session_id": "session", "event": "Stop", "stop_hook_active": False,
            "types": ["user", "assistant"] + (["system"] if index else []),
            "messages": [
                {"role": "user", "content": [{"type": "text", "text": "验收输入"}]},
                {"role": "assistant", "content": [{"type": "text", "text": "验收回复"}]},
            ],
        }
