"""会话、任务提交及待执行计划的事务存储。

本模块只处理记录与提交事实，不执行模型、工具、审批或状态迁移。
调用方先显式初始化 Database；所有写入通过短事务完成。
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from mo_harness.storage.database import Database
from mo_harness.storage.event_store import append_event
from mo_harness.tasks.models import (
    ContractError,
    JsonObject,
    SessionRecord,
    SessionStatus,
    StepStatus,
    TaskState,
    TaskStatus,
    TaskStep,
)

class TaskStoreError(RuntimeError):
    """记录不存在，或当前记录不允许所请求的存储操作。"""


class RequestConflict(TaskStoreError):
    """同一会话内，请求键已绑定不同的提交内容。"""


class VersionConflict(TaskStoreError):
    """调用方提供的版本已经过期。"""


class TaskQueueFull(TaskStoreError):
    """新任务没有取得队列位置，调用方可等候再提交。"""


MAX_PENDING_TASKS = 128
DELEGATION_RESERVE = 4  # 两个受控 Worker 各可一次委派两个子任务。


def require_queue_slot(connection: sqlite3.Connection, *, delegated: bool = False) -> None:
    # 由新增任务的 BEGIN IMMEDIATE 事务调用。可能恢复到 queued 的已接受工作继续占位。
    limit = MAX_PENDING_TASKS if delegated else MAX_PENDING_TASKS - DELEGATION_RESERVE
    occupied = connection.execute(
        "SELECT count(*) FROM (SELECT 1 FROM tasks t WHERE t.status IN "
        "('queued','running','waiting_approval','waiting_children','recovering') OR "
        "(t.status='paused' AND (SELECT e.event_type FROM task_events e WHERE e.task_id=t.task_id "
        "AND e.event_type IN ('background_paused_before_claim','background_paused_at_boundary',"
        "'background_turn_finished') ORDER BY e.seq DESC LIMIT 1) IN "
        "('background_paused_before_claim','background_paused_at_boundary')) LIMIT ?)", (limit,),
    ).fetchone()[0]
    if occupied >= limit:
        raise TaskQueueFull("任务队列已满，请在已有任务完成或取消后重试")


@dataclass(frozen=True, slots=True)
class TaskSubmission:
    # created=False 表示复用了原请求对应的任务，不是新建任务。
    task: TaskState
    created: bool


_TERMINAL_TASK_STATUSES = frozenset({
    TaskStatus.SUCCEEDED,
    TaskStatus.FAILED,
    TaskStatus.CANCELLED,
})


def _text(name: str, value: str) -> None:
    # 只检查字段形状，不将目标、路径或请求正文写入错误信息。
    if not isinstance(value, str) or not value.strip():
        raise ContractError(f"{name} 必须是非空字符串")


def _plan_inputs(plan: str, budget: JsonObject) -> None:
    if not isinstance(plan, str):
        raise ContractError("plan 必须是字符串")
    if not isinstance(budget, JsonObject):
        raise ContractError("budget 必须是 JsonObject")


def _stamp(value: datetime) -> str:
    # 契约对象已经要求 UTC；统一持久化精度，读取时还原 datetime。
    return value.isoformat(timespec="microseconds")


def _session_from_row(row: sqlite3.Row) -> SessionRecord:
    # 读取仍经过契约构造，不能绕过枚举、版本和 UTC 时间检查。
    return SessionRecord(
        session_id=row["session_id"],
        requested_cwd=row["requested_cwd"],
        cwd=row["cwd"],
        transcript_path=row["transcript_path"],
        config_version=row["config_version"],
        created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
        message_seq=row["message_seq"],
        parent_session_id=row["parent_session_id"],
        source_message_seq=row["source_message_seq"],
        status=SessionStatus(row["status"]),
        schema_version=row["schema_version"],
    )


def _task_from_row(row: sqlite3.Row) -> TaskState:
    return TaskState(
        task_id=row["task_id"],
        session_id=row["session_id"],
        root_task_id=row["root_task_id"],
        parent_task_id=row["parent_task_id"],
        goal=row["goal"],
        status=TaskStatus(row["status"]),
        version=row["version"],
        plan=row["plan"],
        budget=JsonObject(row["budget_json"]),
        created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
        schema_version=row["schema_version"],
    )

def _load_task(
    connection: sqlite3.Connection,
    task_id: str,
) -> TaskState | None:
    row = connection.execute(
        "SELECT * FROM tasks WHERE task_id = ?",
        (task_id,),
    ).fetchone()
    return None if row is None else _task_from_row(row)

def _load_steps(
    connection: sqlite3.Connection,
    task_id: str,
) -> tuple[TaskStep, ...]:
    rows = connection.execute(
        "SELECT * FROM task_steps WHERE task_id = ? ORDER BY step_id",
        (task_id,),
    ).fetchall()

    # step_id 排序只保证读取稳定，不代表执行顺序。
    # 实际依赖顺序由 depends_on 决定。
    return tuple(
        TaskStep(
            step_id=row["step_id"],
            task_id=row["task_id"],
            description=row["description"],
            depends_on=tuple(json.loads(row["depends_on_json"])),
            evidence_refs=tuple(json.loads(row["evidence_refs_json"])),
            status=StepStatus(row["status"]),
            version=row["version"],
            schema_version=row["schema_version"],
        )
        for row in rows
    )


def _submission_hash(
    goal: str,
    plan: str,
    budget: JsonObject,
    parent_task_id: str | None,
    json_artifact_path: str | None = None,
    review_sources: tuple[str, ...] = (),
    acceptance_spec: JsonObject | None = None,
) -> str:
    # 签名覆盖提交意图，不包含本次生成的任务 ID 和时间。
    # 作用域由 tasks 表的 (session_id, client_request_key) 确定。
    payload = {
        "submission_schema_version": 1,
        "goal": goal,
        "plan": plan,
        "budget": budget.as_dict(),
        "parent_task_id": parent_task_id,
    }
    # 仅显式声明时纳入签名，兼容已有任务和原请求键重试。
    if json_artifact_path is not None:
        payload["json_artifact_path"] = json_artifact_path
    # 空范围沿用旧请求签名；改变共享范围属于新的提交意图。
    if review_sources:
        payload["review_sources"] = list(review_sources)
    if acceptance_spec is not None:
        payload["acceptance_spec"] = acceptance_spec.as_dict()
    snapshot = JsonObject(json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
    ))
    return snapshot.sha256

def _validate_steps(
    task_id: str,
    steps: tuple[TaskStep, ...],
) -> None:
    """检查完整的待执行步骤快照，不查询或修改数据库。"""
    if not isinstance(steps, tuple):
        raise ContractError("steps 必须是 TaskStep 元组")

    by_id: dict[str, TaskStep] = {}
    for step in steps:
        if not isinstance(step, TaskStep):
            raise ContractError("steps 中的元素必须是 TaskStep")
        if step.task_id != task_id:
            raise ContractError("步骤必须属于当前任务")
        if step.status != StepStatus.PENDING or step.evidence_refs:
            raise TaskStoreError("计划保存只接受没有执行证据的 pending 步骤")
        if step.step_id in by_id:
            raise ContractError("步骤 ID 不能重复")
        by_id[step.step_id] = step

    # 所有依赖必须在本次完整快照中，不能引用其他任务或已移除步骤。
    dependents: dict[str, list[str]] = {
        step_id: [] for step_id in by_id
    }
    remaining: dict[str, int] = {}

    for step in steps:
        remaining[step.step_id] = len(step.depends_on)
        for dependency in step.depends_on:
            if dependency not in by_id:
                raise ContractError("步骤依赖必须存在于当前计划")
            dependents[dependency].append(step.step_id)

    # 使用迭代拓扑检查，避免深依赖链触发 Python 递归深度限制。
    ready = [
        step_id
        for step_id, count in remaining.items()
        if count == 0
    ]
    visited = 0

    while ready:
        step_id = ready.pop()
        visited += 1
        for dependent in dependents[step_id]:
            remaining[dependent] -= 1
            if remaining[dependent] == 0:
                ready.append(dependent)

    if visited != len(by_id):
        raise ContractError("步骤依赖不能形成环")


def _record_task_event(
    connection: sqlite3.Connection,
    task: TaskState,
    event_type: str,
    *,
    steps: tuple[TaskStep, ...] | None = None,
    json_artifact_path: str | None = None,
    review_sources: tuple[str, ...] = (),
    acceptance_spec: JsonObject | None = None,
) -> None:
    # 事件保存本次已经写入的快照，不从模型总结重建任务事实。
    payload: dict[str, object] = {
        "payload_schema_version": 1,
        "task_version": task.version,
        "status": task.status.value,
        "root_task_id": task.root_task_id,
        "goal": task.goal,
        "plan": task.plan,
        "budget": task.budget.as_dict(),
    }
    # Worker 从原提交事件读取要求，提交事件与任务行共用事务。
    if json_artifact_path is not None:
        payload["json_artifact_path"] = json_artifact_path
    if review_sources:
        payload["review_sources"] = list(review_sources)
    if acceptance_spec is not None:
        payload["acceptance_spec"] = acceptance_spec.as_dict()
    if steps is not None:
        payload["steps"] = [
            {
                "step_id": step.step_id,
                "description": step.description,
                "depends_on": step.depends_on,
                "evidence_refs": step.evidence_refs,
                "status": step.status.value,
                "version": step.version,
                "schema_version": step.schema_version,
            }
            for step in steps
        ]

    # 当前两个写入口每次任务版本变更产生一条事件。
    # 身份由任务及版本稳定确定，事件顺序仍由独立的 seq 表示。
    append_event(
        connection,
        event_id=f"task:{task.task_id}:version:{task.version}",
        task_id=task.task_id,
        occurred_at=task.updated_at,
        event_type=event_type,
        payload=JsonObject(json.dumps(
            payload,
            ensure_ascii=False,
            allow_nan=False,
        )),
    )


class TaskStore:
    def __init__(self, database: Database) -> None:
        self.database = database

    def create_session(
        self,
        record: SessionRecord,
        *,
        background_profile: JsonObject | None = None,
    ) -> SessionRecord:
        """登记会话；后台配置身份与会话共用同一事务。"""
        if not isinstance(record, SessionRecord):
            raise ContractError("record 必须是 SessionRecord")
        # 普通登记保持原行为；显式后台配置身份必须与记录摘要相符。
        if background_profile is not None:
            if not isinstance(background_profile, JsonObject):
                raise ContractError("background_profile 必须是 JsonObject")
            if record.config_version != background_profile.sha256:
                raise ContractError("会话配置版本与后台配置身份不一致")
        if record.status != SessionStatus.ACTIVE or record.message_seq != 0:
            raise TaskStoreError("新会话必须为 active，且 message_seq 为 0")
        if record.updated_at < record.created_at:
            raise ContractError("会话更新时间不能早于创建时间")

        with self.database.transaction() as connection:
            existing = connection.execute(
                "SELECT * FROM sessions WHERE session_id = ?",
                (record.session_id,),
            ).fetchone()

            if existing is not None:
                stored = _session_from_row(existing)
                if stored != record:
                    raise TaskStoreError("会话 ID 已绑定其他记录")
                if background_profile is not None:
                    # 重复登记只能核对原绑定，不能给旧会话补绑或更换配置。
                    binding = connection.execute(
                        "SELECT runtime_json FROM background_sessions WHERE session_id = ?",
                        (record.session_id,),
                    ).fetchone()
                    if (
                        binding is None
                        or JsonObject(binding["runtime_json"]) != background_profile
                    ):
                        raise TaskStoreError("后台会话已绑定不同配置，或缺少原绑定")
                return stored

            if record.parent_session_id is not None:
                parent = connection.execute(
                    "SELECT message_seq FROM sessions WHERE session_id = ?",
                    (record.parent_session_id,),
                ).fetchone()
                if parent is None:
                    raise TaskStoreError("父会话不存在")

                if (
                    record.source_message_seq is not None
                    and record.source_message_seq > parent["message_seq"]
                ):
                    raise TaskStoreError("来源消息位置超过父会话已保存位置")

            connection.execute(
                """
                INSERT INTO sessions (
                    session_id, requested_cwd, cwd, transcript_path,
                    config_version, created_at, updated_at, message_seq,
                    parent_session_id, source_message_seq, status,
                    schema_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.session_id,
                    record.requested_cwd,
                    record.cwd,
                    record.transcript_path,
                    record.config_version,
                    _stamp(record.created_at),
                    _stamp(record.updated_at),
                    record.message_seq,
                    record.parent_session_id,
                    record.source_message_seq,
                    record.status.value,
                    record.schema_version,
                ),
            )
            if background_profile is not None:
                # 任一写入失败，外层事务会同时回滚会话与后台配置身份。
                connection.execute(
                    "INSERT INTO background_sessions (session_id, runtime_json) VALUES (?, ?)",
                    (record.session_id, background_profile.text),
                )

        return record

    @contextmanager
    def session_view(self, session_id: str):
        """先检查输入，再在同一读视图内交付会话及其关联记录。"""
        _text("session_id", session_id)
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT * FROM sessions WHERE session_id = ?", (session_id,),
            ).fetchone()
            yield connection, None if row is None else _session_from_row(row)

    def get_session(self, session_id: str) -> SessionRecord | None:
        with self.session_view(session_id) as (_, session):
            return session

    def submit_task(
        self,
        session_id: str,
        goal: str,
        *,
        request_key: str | None = None,
        plan: str = "",
        budget: JsonObject | None = None,
        parent_task_id: str | None = None,
        json_artifact_path: str | None = None,
        review_sources: tuple[str, ...] = (),
        acceptance_spec: JsonObject | None = None,
    ) -> TaskSubmission:
        """提交 queued 任务；请求键只在当前会话内去重。"""
        _text("session_id", session_id)
        _text("goal", goal)
        # 只由提交方指定原文共享范围。排序去重后，等价授权可幂等重试。
        if not isinstance(review_sources, tuple) or any(
            not isinstance(source, str)
            or not (source == "dialogue" or (source.startswith("Read:") and source[5:].strip()))
            for source in review_sources
        ):
            raise ContractError("review_sources 只接受 dialogue 或 Read:文件路径")
        review_sources = tuple(sorted(set(review_sources)))

        if request_key is not None:
            _text("request_key", request_key)
        if parent_task_id is not None:
            _text("parent_task_id", parent_task_id)

        actual_budget = JsonObject() if budget is None else budget
        _plan_inputs(plan, actual_budget)
        signature = _submission_hash(
            goal,
            plan,
            actual_budget,
            parent_task_id,
            json_artifact_path,
            review_sources,
            acceptance_spec,
        )

        with self.database.transaction() as connection:
            session = connection.execute(
                "SELECT status FROM sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            if session is None:
                raise TaskStoreError("会话不存在")

            # 先检查已经提交的请求，再检查是否允许创建新任务。
            # 即使会话后来关闭，原请求仍可以查询并复用原提交事实。
            if request_key is not None:
                existing = connection.execute(
                    """
                    SELECT * FROM tasks
                    WHERE session_id = ? AND client_request_key = ?
                    """,
                    (session_id, request_key),
                ).fetchone()

                if existing is not None:
                    if existing["request_hash"] != signature:
                        raise RequestConflict("请求键已绑定不同的提交内容")
                    return TaskSubmission(
                        task=_task_from_row(existing),
                        created=False,
                    )

            if SessionStatus(session["status"]) != SessionStatus.ACTIVE:
                raise TaskStoreError("关闭的会话不能创建新任务")

            task_id = uuid.uuid4().hex
            root_task_id = task_id

            if parent_task_id is not None:
                parent = _load_task(connection, parent_task_id)
                if parent is None:
                    raise TaskStoreError("父任务不存在")
                if parent.session_id != session_id:
                    raise TaskStoreError("父子任务必须属于同一会话")
                if parent.status in _TERMINAL_TASK_STATUSES:
                    raise TaskStoreError("终态任务不能新增子任务")

                root = _load_task(connection, parent.root_task_id)
                if (
                    root is None
                    or root.session_id != session_id
                    or root.parent_task_id is not None
                    or root.root_task_id != root.task_id
                ):
                    raise TaskStoreError("父任务的根关联无效")

                root_task_id = root.task_id

            require_queue_slot(connection)
            now = datetime.now(UTC)
            task = TaskState(
                task_id=task_id,
                session_id=session_id,
                root_task_id=root_task_id,
                parent_task_id=parent_task_id,
                goal=goal,
                created_at=now,
                updated_at=now,
                plan=plan,
                budget=actual_budget,
            )

            # BEGIN IMMEDIATE 串行化本次“查重后插入”。
            # SQL UNIQUE 仍是持久约束，不依赖 Python 内存锁。
            connection.execute(
                """
                INSERT INTO tasks (
                    task_id, session_id, root_task_id, parent_task_id,
                    goal, status, version, plan, budget_json,
                    created_at, updated_at, schema_version,
                    client_request_key, request_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task.task_id,
                    task.session_id,
                    task.root_task_id,
                    task.parent_task_id,
                    task.goal,
                    task.status.value,
                    task.version,
                    task.plan,
                    task.budget.text,
                    _stamp(task.created_at),
                    _stamp(task.updated_at),
                    task.schema_version,
                    request_key,
                    signature if request_key is not None else None,
                ),
            )

            _record_task_event(
                connection,
                task,
                "task_submitted",
                json_artifact_path=json_artifact_path,
                review_sources=review_sources,
                acceptance_spec=acceptance_spec,
            )

        return TaskSubmission(task=task, created=True)

    def get_task(
        self, task_id: str, *, connection: sqlite3.Connection | None = None,
    ) -> TaskState | None:
        _text("task_id", task_id)
        if connection is not None:
            return _load_task(connection, task_id)
        with self.database.read() as connection:
            return _load_task(connection, task_id)

    def list_steps(self, task_id: str) -> tuple[TaskStep, ...]:
        _text("task_id", task_id)

        with self.database.read() as connection:
            if _load_task(connection, task_id) is None:
                raise TaskStoreError("任务不存在")
            return _load_steps(connection, task_id)

    def save_plan(
        self,
        task_id: str,
        *,
        expected_version: int,
        plan: str,
        budget: JsonObject,
        steps: tuple[TaskStep, ...],
    ) -> TaskState:
        """按版本保存 queued 任务的完整计划、预算及待执行步骤快照。"""
        _text("task_id", task_id)
        if type(expected_version) is not int or expected_version < 1:
            raise ContractError("expected_version 必须是大于等于 1 的整数")

        _plan_inputs(plan, budget)
        _validate_steps(task_id, steps)

        with self.database.transaction() as connection:
            current = _load_task(connection, task_id)
            if current is None:
                raise TaskStoreError("任务不存在")
            if current.version != expected_version:
                raise VersionConflict("任务版本已经变化")
            if current.status != TaskStatus.QUEUED:
                raise TaskStoreError("当前入口只允许保存 queued 任务的计划")

            old_steps = {
                step.step_id: step for step in _load_steps(connection, task_id)
            }
            if any(
                step.status != StepStatus.PENDING or step.evidence_refs
                for step in old_steps.values()
            ):
                raise TaskStoreError("不能通过计划替换覆盖已经执行的步骤")

            saved_steps: list[TaskStep] = []
            for step in steps:
                old = old_steps.get(step.step_id)

                if old is None:
                    if step.version != 1:
                        raise ContractError("新增步骤的 version 必须为 1")
                    saved_steps.append(step)
                else:
                    if step.version != old.version:
                        raise VersionConflict("步骤版本已经变化")
                    # 保留步骤身份时递增版本，不将旧版本重置为 1。
                    saved_steps.append(
                        replace(
                            step,
                            version=old.version + 1,
                        )
                    )

            updated = replace(
                current,
                plan=plan,
                budget=budget,
                version=current.version + 1,
                updated_at=max(datetime.now(UTC), current.updated_at),
            )

            # SQL 再次携带版本和状态条件，旧快照不能覆盖新记录。
            cursor = connection.execute(
                """
                UPDATE tasks
                SET plan = ?, budget_json = ?, version = ?, updated_at = ?
                WHERE task_id = ? AND version = ? AND status = ?
                """,
                (
                    updated.plan,
                    updated.budget.text,
                    updated.version,
                    _stamp(updated.updated_at),
                    task_id,
                    expected_version,
                    TaskStatus.QUEUED.value,
                ),
            )
            if cursor.rowcount != 1:
                raise VersionConflict("任务条件更新未命中当前版本")

            # steps 表示完整快照：未包含的旧 pending 步骤将被移除。
            # 删除、重建和上面的任务更新共用同一事务，任一步失败均回滚。
            connection.execute(
                "DELETE FROM task_steps WHERE task_id = ?",
                (task_id,),
            )
            connection.executemany(
                """
                INSERT INTO task_steps (
                    step_id, task_id, description, depends_on_json,
                    evidence_refs_json, status, version, schema_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    (
                        step.step_id,
                        step.task_id,
                        step.description,
                        json.dumps(
                            step.depends_on,
                            ensure_ascii=False,
                            separators=(",", ":"),
                        ),
                        json.dumps(
                            step.evidence_refs,
                            ensure_ascii=False,
                            separators=(",", ":"),
                        ),
                        step.status.value,
                        step.version,
                        step.schema_version,
                    )
                    for step in saved_steps
                ),
            )

            _record_task_event(
                connection,
                updated,
                "task_plan_saved",
                steps=tuple(saved_steps),
            )

        return updated
