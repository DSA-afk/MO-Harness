"""V2-04 Worker 接线：真实受管理轮次、失效提交和待审批取消。"""

import argparse
import asyncio
import json

import pytest

from mo_harness.runtime import loop
from mo_harness.config import CONTEXT_WINDOW
from mo_harness.runtime import file_checkpoints as checkpoints
from mo_harness.runtime.background_config import capture_runtime
from mo_harness.storage.database import Database
from mo_harness.storage.worker_store import (
    ExecutionLost, OwnedDatabase, WorkerOwner, request_cancel,
)
from mo_harness.tasks import worker
from mo_harness.tasks.service import TaskService
from tests.v2.test_file_checkpoints import FileProvider


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    # 使用测试目录配置及假密钥，禁止触及用户配置或真实 Provider／MCP。
    config = tmp_path / "config"
    config.mkdir()
    hooks = config / "hooks.json"
    hooks.write_text("{}", encoding="utf-8")
    (config / "models.toml").write_text(
        '[models.worker-fixture]\nbase_url = "https://invalid.local"\n'
        'key_env = "MO_WORKER_FIXTURE_KEY"\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AGENTFORGE_HARNESS_CONFIG", str(config))
    monkeypatch.setenv("AGENTFORGE_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("AGENTFORGE_SESSIONS_DIR", str(tmp_path / "sessions"))
    monkeypatch.setenv("MO_WORKER_FIXTURE_KEY", "fixture-only")
    # 仅屏蔽无关的 Skill／命令发现；保留真实 Session、工具与 Worker 装配。
    def make_session(**kwargs):
        for key, default in (("skills", {}), ("commands", {}), ("system_prompt", "受控后台验证")):
            if kwargs.get(key) is None:
                kwargs[key] = default
        return loop.Session(**kwargs)

    monkeypatch.setattr(worker, "Session", make_session)
    def prepare(permission_mode="acceptEdits"):
        (config / "settings.toml").write_text(
            'default_model = "worker-fixture"\n'
            f'permission_mode = "{permission_mode}"\n'
            'sandbox = "off"\nmcp_enabled = false\n'
            f"hook_settings = [{json.dumps(str(hooks))}]\n",
            encoding="utf-8",
        )
        database = Database(tmp_path / "tasks.sqlite3")
        database.initialize()
        service = TaskService(database)
        registered = service.create_session(capture_runtime(tmp_path))
        task = service.submit(registered.session_id, "写入后台测试结果", request_key="submit").task
        args = argparse.Namespace(
            session=registered.session_id, task_id=task.task_id,
            max_requests=3, token_limit=3 * CONTEXT_WINDOW, timeout=30,
        )
        return database, service, registered, task, args

    return prepare


class WriteThenAnswer:
    def __init__(self):
        self.requests = 0

    async def stream(self, spec, system, messages, tools):
        self.requests += 1
        names = {tool["name"] for tool in tools}
        assert "Task" in names
        assert not names.intersection({"Bash", "Judge"})
        if self.requests == 1:
            delta = {"tool_calls": [{"index": 0, "id": "write-result", "function": {
                "name": "Write", "arguments": json.dumps({
                    "file_path": "result.txt", "content": "已确认后台结果\n",
                }, ensure_ascii=False),
            }}]}
        else:
            paired = messages[-1].blocks()
            assert paired[0]["tool_use_id"] == "write-result"
            assert not paired[0].get("is_error", False)
            delta = {"content": "普通轮次结束"}
        yield {"choices": [{"delta": delta}],
               "usage": {"prompt_tokens": 20, "completion_tokens": 5}}


def test_worker_runs_real_session_and_persists_paused_turn(prepared, monkeypatch, tmp_path):
    database, service, registered, task, args = prepared()
    provider = WriteThenAnswer()
    monkeypatch.setattr(worker, "OpenAICompatProvider", lambda secrets: provider)
    output = asyncio.run(worker.run_one(database, args))
    assert output == {"task_id": task.task_id, "task_status": "paused",
                      "reason": "done", "text": "普通轮次结束"}
    assert (tmp_path / "result.txt").read_text(encoding="utf-8") == "已确认后台结果\n"
    # 重开数据库证明领取、额度、结果、文件事实及事件均已提交。
    reopened = Database(database.path)
    with reopened.read() as connection:
        run = connection.execute("SELECT * FROM background_runs").fetchone()
        call = connection.execute("SELECT * FROM tool_invocations").fetchone()
        checkpoint = connection.execute("SELECT state FROM file_checkpoints").fetchone()
        post = connection.execute("SELECT completed_at FROM posttool_runs").fetchone()
    assert run["requests_used"] == provider.requests == 2
    assert run["tokens_charged"] == 50 and run["finished_at"] is not None
    assert run["pending_hooks"] == run["uncertain"] == 0
    assert call["status"] == "succeeded" and checkpoint["state"] == "written"
    assert post["completed_at"] is not None
    events = service.read_events(registered.session_id, task.task_id)
    assert events[-1].event_type == "background_turn_finished"
    assert service.get_task(registered.session_id, task.task_id).status.value == "paused"


def test_size_refusals_finish_managed_calls_and_release_slot(prepared, monkeypatch, tmp_path):
    database, service, _, task, args = prepared()
    full = b"x" * (checkpoints.MAX_FILE_BYTES - 1) + b"!"
    over = full + b"!"
    (tmp_path / "over.txt").write_bytes(over)
    (tmp_path / "full.txt").write_bytes(full)
    # 第一笔覆盖的原文件已超限；第二笔 Edit 只增加一个字节就会超过上限。
    provider = FileProvider([
        ("Read", {"file_path": "over.txt"}),
        ("Write", {"file_path": "over.txt", "content": "short"}),
        ("Read", {"file_path": "full.txt"}),
        ("Edit", {"file_path": "full.txt", "old_string": "!", "new_string": "!!"}),
    ])
    monkeypatch.setattr(worker, "OpenAICompatProvider", lambda _: provider)
    result = asyncio.run(worker.run_one(database, args))
    assert result["task_status"] == "paused" and result["reason"] == "done"
    assert (tmp_path / "over.txt").read_bytes() == over
    assert (tmp_path / "full.txt").read_bytes() == full
    errors = [block for block in provider.requests[1][-1].blocks() if block.get("is_error")]
    assert [block["tool_use_id"] for block in errors] == ["file-1", "file-3"]
    assert all("8 MiB" in block["content"] for block in errors)
    with database.read() as connection:
        calls = connection.execute(
            "SELECT i.tool_name, i.status, r.is_error FROM tool_invocations i "
            "JOIN tool_results r USING(invocation_id) "
            "WHERE i.task_id = ? AND i.tool_name IN ('Edit', 'Write') ORDER BY i.tool_name",
            (task.task_id,),
        ).fetchall()
        assert [tuple(row) for row in calls] == [("Edit", "failed", 1), ("Write", "failed", 1)]
        assert connection.execute("SELECT count(*) FROM file_checkpoints").fetchone()[0] == 0
    # 通过实际领取确认同一个库的下一任务能继续。
    other = service.submit(args.session, "后续任务", request_key="next").task
    owner = WorkerOwner.claim(database, args.session, other.task_id, 3, 3 * CONTEXT_WINDOW, 30)
    assert owner.task_id == other.task_id


def test_size_change_after_prepared_keeps_review_slot(prepared, monkeypatch, tmp_path):
    database, _, _, _, args = prepared()
    provider = FileProvider([("Write", {"file_path": "result.txt", "content": "short"})])
    monkeypatch.setattr(worker, "OpenAICompatProvider", lambda _: provider)
    replace = checkpoints._replace

    def grow_then_replace(path, expected, data, permissions):
        # 快照事务已经提交；模拟另一写入方在替换前创建超限文件。
        with path.open("xb") as handle:
            handle.truncate(checkpoints.MAX_FILE_BYTES + 1)
        return replace(path, expected, data, permissions)

    monkeypatch.setattr(checkpoints, "_replace", grow_then_replace)
    assert asyncio.run(worker.run_one(database, args))["task_status"] == "needs_review"
    with database.read() as connection:
        assert connection.execute("SELECT state FROM file_checkpoints").fetchone()[0] == "prepared"
        assert connection.execute("SELECT status FROM tool_invocations").fetchone()[0] == "running"
        assert connection.execute("SELECT finished_at FROM background_runs").fetchone()[0] is None
    assert (tmp_path / "result.txt").stat().st_size == checkpoints.MAX_FILE_BYTES + 1


def test_lost_owner_rolls_back_transaction_and_refuses_transcript(prepared, tmp_path):
    database, service, registered, task, args = prepared()
    owner = WorkerOwner.claim(database, args.session, args.task_id, 3, 12288, 30)
    owned = OwnedDatabase(owner)
    # 在事务开始与提交之间模拟执行身份变化，必须撤销整个事务。
    with pytest.raises(ExecutionLost):
        with owned.transaction() as connection:
            connection.execute("UPDATE background_runs SET worker_id = 'invalid'")
    with database.read() as connection:
        assert connection.execute("SELECT worker_id FROM background_runs").fetchone()[0] == owner.worker_id
    session = loop.Session(
        cwd=tmp_path, model=worker.load_models()["worker-fixture"], provider=object(),
        tools={}, skills={}, commands={}, agents={}, hook_settings=[],
        registered_session=registered, execution_guard=owner.require,
    )
    with database.transaction() as connection:
        connection.execute("UPDATE background_runs SET lease_until = 0")
    from mo_harness.core.messages import Message
    with pytest.raises(ExecutionLost):
        session.transcript.append(Message("user", "失效执行者不能追加"))
    assert not session.transcript.path.exists()
    with pytest.raises(ExecutionLost):
        owner.finish({"reason": "done", "text": "迟到结果"}, True)
    # 失效执行没有释放槽位，不能仅因过期就领取下一任务。
    other = service.submit(args.session, "后续任务", request_key="other").task
    with pytest.raises(RuntimeError, match="旧实例"):
        WorkerOwner.claim(database, args.session, other.task_id, 3, 12288, 30)


def test_cancel_waiting_approval_keeps_unanswered_fact_and_review_slot(prepared, monkeypatch, tmp_path):
    from mo_harness.storage.work_state import read_work_state
    database, service, registered, task, args = prepared("default")
    monkeypatch.setattr(worker, "OpenAICompatProvider", lambda secrets: WriteThenAnswer())

    async def scenario():
        operation = asyncio.create_task(worker.run_one(database, args))
        try:
            for _ in range(200):
                with database.read() as connection:
                    waiting = connection.execute(
                        "SELECT approval_id FROM approval_requests "
                        "WHERE stage = 'human_approval' AND completed_at IS NULL",
                    ).fetchone()
                    if waiting:
                        assert waiting["approval_id"] in read_work_state(connection, args.task_id)["pending_approvals"]
                if waiting:
                    request_cancel(database, args.session, args.task_id, "cancel")
                    # 取消已提交时，迟到的明确回答也不能解除等待中的工具调用。
                    with pytest.raises(RuntimeError, match="不能回答"):
                        worker.answer_human_approval(
                            database, args.session, args.task_id, waiting["approval_id"], True,
                        )
                    break
                if operation.done():
                    pytest.fail(f"未等待审批便结束：{operation.result()}")
                await asyncio.sleep(0.02)
            else:
                pytest.fail("未看到持久人工审批请求")
            return await asyncio.wait_for(operation, timeout=8)
        finally:
            if not operation.done():
                operation.cancel()
            await asyncio.gather(operation, return_exceptions=True)

    output = asyncio.run(scenario())
    assert output["task_status"] == "needs_review"
    assert not (tmp_path / "result.txt").exists()
    with database.read() as connection:
        approval = connection.execute(
            "SELECT * FROM approval_requests WHERE stage = 'human_approval'",
        ).fetchone()
        run = connection.execute("SELECT * FROM background_runs").fetchone()
        call = connection.execute("SELECT status FROM tool_invocations").fetchone()
        assert read_work_state(connection, args.task_id)["pending_approvals"] == []
    assert approval["completed_at"] is None
    audit = service.read_audit(args.session, args.task_id)["events"]
    invalid, = [event for event in audit if event["event_type"] == "tool_approval_invalidated"]
    assert invalid["approval_id"] == approval["approval_id"] and invalid["disposition"] == "cancelled"
    assert worker.list_human_approvals(database, args.session, args.task_id) == []
    assert run["finished_at"] is None and run["uncertain"] == 1
    assert run["cancel_observed_at"] is not None and call["status"] == "proposed"
