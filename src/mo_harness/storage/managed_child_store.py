"""后台复核子任务与父调用的事务记录。"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import UTC, datetime
from pathlib import Path

from mo_harness.storage.database import Database
from mo_harness.storage.event_store import append_event
from mo_harness.storage.task_store import TaskStoreError, require_queue_slot
from mo_harness.tasks.models import JsonObject, SessionRecord, TaskStatus, ToolInvocation
from mo_harness.tasks.state_machine import validate_task_transition
from mo_harness.tools.base import ToolResult


MAX_REVIEW_DEPTH = 2


def writer_workspace(project: Path, child_session_id: str) -> Path:
    # 目录名只来自程序分配的会话 UUID；拒绝数据库中不符的标识和跳转路径。
    if str(uuid.UUID(child_session_id)) != child_session_id:
        raise TaskStoreError("writer 的会话身份无效")
    path = project / ".mo-harness-children" / child_session_id
    if path.resolve() != path or path.parent.is_symlink() or path.is_symlink():
        raise TaskStoreError("writer 工作区不能经过目录链接")
    return path


def delegation_scope(connection, task_id):
    # 深度和额度来自已登记的祖先，不接受模型自报。当前只开放根、协调者、叶子三层。
    row = connection.execute(
        "SELECT t.parent_task_id, p.parent_task_id AS grandparent, root.budget_json, "
        "json_extract(e.payload_json, '$.subagent_type') AS agent FROM tasks t "
        "JOIN tasks root ON root.task_id = t.root_task_id AND root.parent_task_id IS NULL "
        "LEFT JOIN tasks p ON p.task_id = t.parent_task_id "
        "LEFT JOIN task_events e ON e.task_id = t.task_id AND e.seq = 1 "
        "AND e.event_type = 'managed_child_queued' WHERE t.task_id = ?", (task_id,),
    ).fetchone()
    if row is None:
        raise TaskStoreError("找不到委派所属的根任务")
    depth = int(row["parent_task_id"] is not None) + int(row["grandparent"] is not None)
    limit = json.loads(row["budget_json"]).get("max_depth", MAX_REVIEW_DEPTH)
    if type(limit) is not int or not 0 <= limit <= MAX_REVIEW_DEPTH:
        raise TaskStoreError("根任务的委派深度额度无效")
    return depth, limit, row["agent"]


def _event(connection, task_id, attempt_id, kind, payload, at):
    append_event(
        connection,
        event_id=uuid.uuid4().hex,
        task_id=task_id,
        attempt_id=attempt_id,
        occurred_at=at,
        event_type=kind,
        payload=JsonObject(json.dumps(payload, ensure_ascii=False)),
    )


def queue_review_child(
    database: Database,
    running: ToolInvocation,
    parent: SessionRecord,
    child_session_id: str,
    transcript_ref: Path,
    model_id: str,
    *,
    fork: JsonObject | None = None,
) -> None:
    # 一次已授权的 Task 调用对应一个子任务。ID 由程序分配，和模型调用 ID 无关。
    child_id = f"review-{running.invocation_id}"
    at = datetime.now(UTC)
    stamp = at.isoformat()
    with database.transaction() as connection:
        source = connection.execute(
            "SELECT i.*, t.session_id, t.root_task_id FROM tool_invocations i "
            "JOIN tasks t USING(task_id) WHERE i.invocation_id = ? "
            "AND t.status = 'running'",
            (running.invocation_id,),
        ).fetchone()
        if (
            source is None
            or source["task_id"] != running.task_id
            or source["attempt_id"] != running.attempt_id
            or source["session_id"] != parent.session_id
            or source["tool_name"] != "Task"
            or source["status"] != "running"
            or source["version"] != running.version
            or running.final_input is None
            or source["input_hash"] != running.final_input.sha256
        ):
            raise TaskStoreError("子任务缺少匹配的父任务、尝试或工具授权")

        # 在创建子会话和子任务的同一事务再次检查深度及直接父角色。
        depth, limit, parent_agent = delegation_scope(connection, running.task_id)
        agent = running.final_input.as_dict()["subagent_type"]
        if depth >= limit or agent not in {"review", "coordinator", "writer"} or (
            depth and (parent_agent != "coordinator" or agent != "review")
        ):
            raise TaskStoreError("子任务超出根任务深度或委派角色范围")

        requested_cwd, cwd = parent.requested_cwd, parent.cwd
        if agent == "writer":
            # 即使绕过前端提示或旧进程设置，入队事务也须复核根提交的明确授权。
            budget = connection.execute("SELECT budget_json FROM tasks WHERE task_id = ?",
                                        (source["root_task_id"],)).fetchone()[0]
            if json.loads(budget).get("allow_child_artifacts") is not True or fork is not None:
                raise TaskStoreError("根任务没有授权此独立工作区")
            cwd = requested_cwd = str(writer_workspace(Path(parent.cwd), child_session_id))

        # 子会话独立登记；子 Worker 通过根会话复核后台配置，不另签独立配置。
        require_queue_slot(connection, delegated=True)
        transcript_path = Path(parent.transcript_path).parent / transcript_ref
        connection.execute(
            "INSERT INTO sessions (session_id, requested_cwd, cwd, transcript_path, "
            "config_version, created_at, updated_at, parent_session_id, status, schema_version) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', 1)",
            (child_session_id, requested_cwd, cwd, str(transcript_path),
             parent.config_version, stamp, stamp, parent.session_id),
        )
        # 登记委派时只入队，子执行尝试由领取事务创建。
        connection.execute(
            "INSERT INTO tasks (task_id, session_id, root_task_id, parent_task_id, goal, "
            "status, version, plan, budget_json, created_at, updated_at, schema_version) "
            "VALUES (?, ?, ?, ?, ?, 'queued', 1, '', '{}', ?, ?, 1)",
            (
                child_id,
                child_session_id,
                source["root_task_id"],
                running.task_id,
                running.final_input.as_dict()["prompt"].strip(),
                stamp,
                stamp,
            ),
        )
        identity = {
            "invocation_id": running.invocation_id,
            "parent_session_id": parent.session_id,
            "running_version": running.version,
            "input_hash": running.input_hash,
            "child_task_id": child_id,
            "child_session_id": child_session_id,
            "transcript_ref": transcript_ref.as_posix(),
            "subagent_type": agent,
            "model_id": model_id,
            "mode": running.final_input.as_dict().get("mode", "isolated"),
        }
        # 正文仅保存在子转录，入队事务记录上界、最后已完成消息及独立核对用的摘要。
        if identity["mode"] not in ("isolated", "fork") or (identity["mode"] == "fork") != (fork is not None):
            raise TaskStoreError("后台复核模式与 Fork 快照不匹配")
        if fork is not None:
            data = fork.as_dict()
            if (data["source_session_id"] != parent.session_id
                    or data["parent_task_id"] != running.task_id
                    or data["invocation_id"] != running.invocation_id):
                raise TaskStoreError("Fork 快照不属于本次委派")
            identity.update(source_message_ref=data["source_message_ref"],
                            before_assistant_uuid=data["before_assistant_uuid"], fork_sha256=fork.sha256)
        _event(connection, child_id, None, "managed_child_queued", identity, at)

def begin_queued_review(database: Database, running: ToolInvocation) -> None:
    # 调用方传入当前 Worker 的 OwnedDatabase，读写都受同一固定执行权约束。
    with database.transaction() as connection:
        child = connection.execute(
            "SELECT c.task_id, c.version, e.payload_json FROM tasks c "
            "JOIN tool_invocations i ON c.task_id = ('review-' || i.invocation_id) "
            "AND c.parent_task_id = i.task_id "
            "JOIN task_events e ON e.task_id = c.task_id AND e.seq = 1 "
            "AND e.event_type = 'managed_child_queued' "
            "WHERE i.invocation_id = ? AND i.task_id = ? AND i.attempt_id = ? "
            "AND i.tool_name = 'Task' AND i.status = 'running' AND i.version = ? "
            "AND i.input_hash = ? AND c.status = 'queued'",
            (running.invocation_id, running.task_id, running.attempt_id,
             running.version, running.input_hash),
        ).fetchone()
        if child is None:
            raise TaskStoreError("找不到与本次父调用匹配的排队子任务")

        # 子尝试只在真正领取时生成。任何写入失败都会撤销整个领取。
        at = datetime.now(UTC)
        attempt = uuid.uuid4().hex
        connection.execute(
            "INSERT INTO run_attempts (attempt_id, task_id, created_at) VALUES (?, ?, ?)",
            (attempt, child["task_id"], at.isoformat()),
        )
        identity = JsonObject(child["payload_json"]).as_dict()
        identity["child_attempt_id"] = attempt
        _move(connection, {**dict(child), "attempt_id": attempt},
              "queued", "running", "managed_child_started", identity, at)
        _event(connection, running.task_id, running.attempt_id,
               "managed_agent_started", identity, at)


def _move(connection, child, expected, target, kind, payload, at):
    # 状态和事件共用调用方事务。版本不匹配就整体回滚。
    validate_task_transition(TaskStatus(expected), TaskStatus(target))
    updated = connection.execute(
        "UPDATE tasks SET status = ?, version = version + 1, updated_at = ? "
        "WHERE task_id = ? AND version = ? AND status = ?",
        (target, at.isoformat(), child["task_id"], child["version"], expected),
    )
    if updated.rowcount != 1:
        raise TaskStoreError("子任务状态已变化")
    _event(connection, child["task_id"], child["attempt_id"], kind, payload, at)


def save_review_child_result(connection: sqlite3.Connection, call: ToolInvocation, result: ToolResult):
    # 普通 Task 以及既有数据库中的早期同名调用可能没有持久子任务。
    children = connection.execute(
        "SELECT t.*, a.attempt_id FROM tasks t JOIN run_attempts a USING(task_id) "
        "WHERE t.task_id = ? AND t.parent_task_id = ? ORDER BY a.rowid DESC LIMIT 1",
        (f"review-{call.invocation_id}", call.task_id),
    ).fetchall()
    if not children:
        return
    child, = children
    data = JsonObject(result.content).as_dict()
    target = "failed" if result.is_error else "succeeded"
    if data.get("child_session_id") != child["session_id"] or data.get("status") != target:
        raise TaskStoreError("子结果身份或状态与事务中的调用不一致")
    _move(
        connection, child, "running", target, "managed_child_result_saved",
        {"invocation_id": call.invocation_id, "result_ref": call.result_ref, "status": target},
        datetime.now(UTC),
    )


def mark_review_children_unknown(
    connection: sqlite3.Connection, parent_task_id: str, attempt_id: str,
):
    # 按本次父尝试收尾。排队与已领取分别处理，保留已经提交的结果。
    children = connection.execute(
        "SELECT t.*, a.attempt_id, i.invocation_id FROM tool_invocations i "
        "JOIN tasks t ON t.task_id = ('review-' || i.invocation_id) "
        "AND t.parent_task_id = i.task_id "
        "LEFT JOIN run_attempts a ON a.task_id = t.task_id "
        "WHERE i.task_id = ? AND i.attempt_id = ? AND i.tool_name = 'Task' "
        "AND t.status IN ('queued', 'running')",
        (parent_task_id, attempt_id),
    ).fetchall()
    at = datetime.now(UTC)
    for child in children:
        payload = {
            "invocation_id": child["invocation_id"],
            "parent_attempt_id": attempt_id,
        }
        if child["status"] == "queued":
            # 尚未领取，父执行中断后暂停，防止后来误发请求。
            _move(connection, child, "queued", "paused",
                  "managed_child_not_started", payload, at)
            continue

        _move(connection, child, "running", "recovering",
              "managed_child_recovery_required", payload, at)
        _move(
            connection, {**dict(child), "version": child["version"] + 1},
            "recovering", "needs_review", "managed_child_needs_review", payload, at,
        )
