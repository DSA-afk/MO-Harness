"""执行尝试归属与工具调用意图的事务存储。

本批只登记事实，不授权、不执行工具，也不修改任务状态。
调用方先初始化 Database；写入失败由外层短事务整体回滚。
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import UTC, datetime
from dataclasses import replace

from mo_harness.storage.task_store import VersionConflict
from mo_harness.security.permissions import MODES, Decision
from mo_harness.storage.database import Database
from mo_harness.storage.event_store import append_event
from mo_harness.tasks.models import (
    ContractError,
    InvocationStatus,
    JsonObject,
    TaskStatus,
    ToolInvocation,
)


class ExecutionStoreError(RuntimeError):
    """任务或尝试不存在，或者当前状态不允许登记新记录。"""


class ExecutionConflict(ExecutionStoreError):
    """稳定身份已经绑定其他任务、工具或原始参数。"""


def _text(name: str, value: str) -> None:
    # 这里只校验身份文本，不读取模型输出作为授权或执行证明。
    if not isinstance(value, str) or not value.strip():
        raise ContractError(f"{name} 必须是非空字符串")


def _require_task_for_intent(
    connection: sqlite3.Connection,
    task_id: str,
) -> None:
    # 新登记只接受尚待执行或正在执行的任务。
    # queued 允许保存意图，但不表示已经获得运行授权。
    task = connection.execute(
        "SELECT status FROM tasks WHERE task_id = ?",
        (task_id,),
    ).fetchone()
    if task is None:
        raise ExecutionStoreError("任务不存在")
    if task["status"] not in (
        TaskStatus.QUEUED.value,
        TaskStatus.RUNNING.value,
    ):
        raise ExecutionStoreError("当前任务状态不允许登记新的执行记录")


def _invocation_from_row(row: sqlite3.Row) -> ToolInvocation:
    # 读取时重新经过现有契约校验；损坏的数据不能伪装成有效调用。
    final_input = (
        None
        if row["final_input_json"] is None
        else JsonObject(row["final_input_json"])
    )
    return ToolInvocation(
        invocation_id=row["invocation_id"],
        logical_operation_id=row["logical_operation_id"],
        task_id=row["task_id"],
        attempt_id=row["attempt_id"],
        tool_name=row["tool_name"],
        status=InvocationStatus(row["status"]),
        final_input=final_input,
        input_hash=row["input_hash"],
        result_ref=row["result_ref"],
        version=row["version"],
        schema_version=row["schema_version"],
    )


class ExecutionStore:
    def __init__(self, database: Database) -> None:
        self.database = database

    def register_attempt(self, task_id: str, *, attempt_id: str) -> None:
        """登记尝试归属；相同身份重放不重复生成事件。"""
        _text("task_id", task_id)
        _text("attempt_id", attempt_id)

        with self.database.transaction() as connection:
            existing = connection.execute(
                "SELECT task_id FROM run_attempts WHERE attempt_id = ?",
                (attempt_id,),
            ).fetchone()

            # 已有登记可以重读，不能借重放改变尝试归属。
            # 此分支放在任务状态检查之前，允许读取终态任务的既有事实。
            if existing is not None:
                if existing["task_id"] != task_id:
                    raise ExecutionConflict("尝试 ID 已绑定其他任务")
                return

            _require_task_for_intent(connection, task_id)
            now = datetime.now(UTC)

            connection.execute(
                """
                INSERT INTO run_attempts (
                    attempt_id, task_id, created_at
                ) VALUES (?, ?, ?)
                """,
                (
                    attempt_id,
                    task_id,
                    now.isoformat(timespec="microseconds"),
                ),
            )

            # 事件和 outbox 与尝试登记共用事务。
            # append_event 能核验本事务刚插入的任务归属。
            # JsonObject 接收 JSON 文本，先序列化字典再校验对象契约。
            append_event(
                connection,
                event_id=str(uuid.uuid4()),
                task_id=task_id,
                attempt_id=attempt_id,
                occurred_at=now,
                event_type="attempt_registered",
                payload=JsonObject(json.dumps(
                    {"attempt_id": attempt_id},
                    ensure_ascii=False,
                )),
            )

    def record_intent(
        self,
        invocation: ToolInvocation,
        *,
        proposed_input: JsonObject,
    ) -> ToolInvocation:
        """保存首次调用意图，或者返回同身份对应的现存记录。"""
        if not isinstance(invocation, ToolInvocation):
            raise ContractError("invocation 必须是 ToolInvocation")
        if not isinstance(proposed_input, JsonObject):
            raise ContractError("proposed_input 必须是 JsonObject")

        # 本入口不能写入授权、运行或完成状态。
        # 最终参数尚未形成，不能把原始参数提前当成已授权参数。
        if (
            invocation.status != InvocationStatus.PROPOSED
            or invocation.version != 1
            or invocation.final_input is not None
            or invocation.input_hash is not None
            or invocation.result_ref is not None
        ):
            raise ContractError("意图登记只接受尚无最终输入和结果的初始 proposed 记录")

        with self.database.transaction() as connection:
            existing = connection.execute(
                "SELECT * FROM tool_invocations WHERE invocation_id = ?",
                (invocation.invocation_id,),
            ).fetchone()

            if existing is not None:
                saved = _invocation_from_row(existing)

                # 重放只核对不可变身份和原始参数。
                # 后续状态、最终输入及结果属于现存事实，不能重置为 proposed。
                if (
                    saved.task_id != invocation.task_id
                    or saved.attempt_id != invocation.attempt_id
                    or saved.logical_operation_id != invocation.logical_operation_id
                    or saved.tool_name != invocation.tool_name
                    or JsonObject(existing["proposed_input_json"]) != proposed_input
                ):
                    raise ExecutionConflict("调用 ID 已绑定不同的身份或原始参数")
                return saved

            # 重放检查之后再校验状态：终态任务的既有记录仍可读取，
            # 但不允许在终态任务上登记新的意图。
            _require_task_for_intent(connection, invocation.task_id)

            # 先给出明确的归属错误，数据库复合外键继续提供持久约束。
            attempt = connection.execute(
                "SELECT task_id FROM run_attempts WHERE attempt_id = ?",
                (invocation.attempt_id,),
            ).fetchone()
            if attempt is None or attempt["task_id"] != invocation.task_id:
                raise ExecutionStoreError("调用的执行尝试不属于当前任务")

            now = datetime.now(UTC)
            connection.execute(
                """
                INSERT INTO tool_invocations (
                    invocation_id, logical_operation_id,
                    task_id, attempt_id, tool_name, proposed_input_json,
                    status, version, schema_version, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'proposed', 1, ?, ?)
                """,
                (
                    invocation.invocation_id,
                    invocation.logical_operation_id,
                    invocation.task_id,
                    invocation.attempt_id,
                    invocation.tool_name,
                    proposed_input.text,
                    invocation.schema_version,
                    now.isoformat(timespec="microseconds"),
                ),
            )

            # 事件只携带调用引用，原始参数保留在调用表。
            # 序列化或事件写入失败继续离开事务，意图和 outbox 一起回滚。
            append_event(
                connection,
                event_id=str(uuid.uuid4()),
                task_id=invocation.task_id,
                attempt_id=invocation.attempt_id,
                occurred_at=now,
                event_type="tool_proposed",
                payload=JsonObject(
                    json.dumps(
                        {
                            "invocation_id": invocation.invocation_id,
                            "logical_operation_id": invocation.logical_operation_id,
                            "tool_name": invocation.tool_name,
                        },
                        ensure_ascii=False,
                    )
                ),
            )

        # 离开事务上下文后才返回，表示意图及关联事件已经提交。

        return invocation

    def save_final_input(
        self,
        invocation_id: str,
        *,
        expected_version: int,
        final_input: JsonObject,
    ) -> ToolInvocation:
        """按版本保存最终输入，仍保持 proposed，不授予执行权限。"""
        _text("invocation_id", invocation_id)
        if type(expected_version) is not int or expected_version < 1:
            raise ContractError("expected_version 必须是大于等于 1 的整数")
        if not isinstance(final_input, JsonObject):
            raise ContractError("final_input 必须是 JsonObject")

        with self.database.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM tool_invocations WHERE invocation_id = ?",
                (invocation_id,),
            ).fetchone()
            if row is None:
                raise ExecutionStoreError("调用不存在")
            current = _invocation_from_row(row)

            # 先检查版本，不能以参数相同为由接受旧调用方的写入。
            if current.version != expected_version:
                raise VersionConflict("调用版本已经变化")
            # 授权及执行开始后，不能通过这个入口重写最终参数。
            if current.status != InvocationStatus.PROPOSED:
                raise ExecutionStoreError("只允许为 proposed 调用保存最终输入")
            if current.final_input == final_input:
                # 当前版本及参数均相同，返回事实，不重复生成事件。
                return current

            _require_task_for_intent(connection, current.task_id)
            updated = replace(
                current,
                final_input=final_input,
                input_hash=final_input.sha256,
                version=current.version + 1,
            )
            cursor = connection.execute(
                """
                UPDATE tool_invocations
                SET final_input_json = ?, input_hash = ?, version = ?
                WHERE invocation_id = ? AND version = ? AND status = ?
                """,
                (
                    final_input.text,
                    updated.input_hash,
                    updated.version,
                    invocation_id,
                    expected_version,
                    InvocationStatus.PROPOSED.value,
                ),
            )
            if cursor.rowcount != 1:
                raise VersionConflict("调用条件更新未命中当前版本")

            # 输入和版本更新与事件／outbox 共用事务；日志不复制参数正文。
            append_event(
                connection,
                event_id=str(uuid.uuid4()),
                task_id=updated.task_id,
                attempt_id=updated.attempt_id,
                occurred_at=datetime.now(UTC),
                event_type="tool_input_saved",
                payload=JsonObject(
                    json.dumps(
                        {
                            "invocation_id": invocation_id,
                            "invocation_version": updated.version,
                            "input_hash": updated.input_hash,
                        },
                        ensure_ascii=False,
                    )
                ),
            )

        # 事务提交后才返回；任一步失败由 Database 整体回滚。
        return updated

    def record_policy_check(
        self,
        invocation_id: str,
        *,
        expected_version: int,
        expected_input_hash: str,
        permission_mode: str,
        decision: Decision,
    ) -> None:
        """保存原始策略观察；不改变调用状态，不将观察视为授权。"""
        _text("invocation_id", invocation_id)
        _text("expected_input_hash", expected_input_hash)
        if type(expected_version) is not int or expected_version < 1:
            raise ContractError("expected_version 必须是大于等于 1 的整数")
        if permission_mode not in MODES:
            raise ContractError("权限模式不受支持")
        if (
            not isinstance(decision, Decision)
            or decision.verdict not in ("allow", "ask", "deny")
            or not isinstance(decision.reason, str)
        ):
            raise ContractError("策略观察必须是有效的 Decision")

        # 先将观察值冻结为 JSON 文本；它只是审计数据，不是执行许可。
        payload = JsonObject(
            json.dumps(
                {
                    "invocation_id": invocation_id,
                    "invocation_version": expected_version,
                    "input_hash": expected_input_hash,
                    "permission_mode": permission_mode,
                    "verdict": decision.verdict,
                    "reason": decision.reason,
                },
                ensure_ascii=False,
            )
        )

        with self.database.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM tool_invocations WHERE invocation_id = ?",
                (invocation_id,),
            ).fetchone()
            if row is None:
                raise ExecutionStoreError("调用不存在")
            current = _invocation_from_row(row)
            # 策略判定在事务外完成；提交前必须拒绝已变化的输入快照。
            if (
                current.version != expected_version
                or current.input_hash != expected_input_hash
            ):
                raise VersionConflict("策略观察对应的调用版本或输入已经变化")
            if (
                current.status != InvocationStatus.PROPOSED
                or current.final_input is None
            ):
                raise ExecutionStoreError("只允许记录具有最终输入的 proposed 调用")
            _require_task_for_intent(connection, current.task_id)

            # 每次实际重查产生一条新观察，不能复用过去的 allow 作为授权。
            # 事件和 outbox 共用事务；失败不向运行时返回可用判定。
            append_event(
                connection,
                event_id=str(uuid.uuid4()),
                task_id=current.task_id,
                attempt_id=current.attempt_id,
                occurred_at=datetime.now(UTC),
                event_type="tool_policy_checked",
                payload=payload,
            )

    def begin_approval_request(
        self,
        invocation_id: str,
        *,
        expected_version: int,
        expected_input_hash: str,
        permission_mode: str,
        stage: str,
    ) -> str:
        """在调用 Hook 或审批器前登记请求；提交后返回审批 ID。"""
        _text("invocation_id", invocation_id)
        _text("expected_input_hash", expected_input_hash)
        if type(expected_version) is not int or expected_version < 1:
            raise ContractError("expected_version 必须是大于等于 1 的整数")
        if permission_mode not in MODES:
            raise ContractError("权限模式不受支持")
        if stage not in ("permission_request", "human_approval"):
            raise ContractError("审批步骤不受支持")

        with self.database.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM tool_invocations WHERE invocation_id = ?",
                (invocation_id,),
            ).fetchone()
            if row is None:
                raise ExecutionStoreError("调用不存在")
            current = _invocation_from_row(row)
            if (
                current.version != expected_version
                or current.input_hash != expected_input_hash
            ):
                raise VersionConflict("审批请求对应的调用版本或输入已经变化")
            if (
                current.status != InvocationStatus.PROPOSED
                or current.final_input is None
            ):
                raise ExecutionStoreError("只允许为具有最终输入的 proposed 调用登记审批")
            _require_task_for_intent(connection, current.task_id)

            # 同一调用、输入版本、步骤只登记一次；换一个随机 ID 也不能绕过。
            # 不区分已完成还是结果不明，都先交上层核对，不能自动重跑 Hook。
            existing = connection.execute(
                "SELECT approval_id FROM approval_requests "
                "WHERE invocation_id = ? AND invocation_version = ? AND stage = ?",
                (invocation_id, expected_version, stage),
            ).fetchone()
            if existing is not None:
                raise ExecutionConflict(
                    f"审批步骤已登记：{existing['approval_id']}；须核对记录，不能自动重复调用"
                )

            approval_id = str(uuid.uuid4())
            now = datetime.now(UTC)
            connection.execute(
                """
                INSERT INTO approval_requests (
                    approval_id, invocation_id, invocation_version,
                    input_hash, final_input_json, permission_mode, stage, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    approval_id, invocation_id, current.version,
                    current.input_hash, current.final_input.text,
                    permission_mode, stage, now.isoformat(timespec="microseconds"),
                ),
            )
            # 快照正文留在审批表，兼容日志只投影请求引用及输入身份。
            append_event(
                connection,
                event_id=str(uuid.uuid4()),
                task_id=current.task_id,
                attempt_id=current.attempt_id,
                occurred_at=now,
                event_type="tool_approval_requested",
                payload=JsonObject(json.dumps(
                    {
                        "approval_id": approval_id,
                        "invocation_id": invocation_id,
                        "invocation_version": current.version,
                        "input_hash": current.input_hash,
                        "stage": stage,
                    },
                    ensure_ascii=False,
                )),
            )

        # 只有请求、事件和 outbox 都提交成功后，调用方才能开始外部等待。
        return approval_id
    def complete_approval_request(
        self,
        approval_id: str,
        *,
        result: JsonObject,
    ) -> None:
        """保存本请求实际得到的回答；相同结果重试不生成新事件。"""
        _text("approval_id", approval_id)
        if not isinstance(result, JsonObject):
            raise ContractError("result 必须是 JsonObject")

        with self.database.transaction() as connection:
            row = connection.execute(
                "SELECT a.*, i.task_id, i.attempt_id "
                "FROM approval_requests AS a "
                "JOIN tool_invocations AS i ON i.invocation_id = a.invocation_id "
                "WHERE a.approval_id = ?",
                (approval_id,),
            ).fetchone()
            if row is None:
                raise ExecutionStoreError("审批请求不存在")
            if row["result_json"] is not None:
                if JsonObject(row["result_json"]) != result:
                    raise ExecutionConflict("审批请求已有不同的完成结果")
                return

            # 回答属于登记时的快照，即使当前调用已经改版，也保留旧请求的事实。
            # 本方法不改变调用状态；运行时恢复执行前仍须重验当前版本和权限。
            now = datetime.now(UTC)
            cursor = connection.execute(
                "UPDATE approval_requests SET result_json = ?, completed_at = ? "
                "WHERE approval_id = ? AND result_json IS NULL",
                (result.text, now.isoformat(timespec="microseconds"), approval_id),
            )
            if cursor.rowcount != 1:
                raise ExecutionConflict("审批结果已由其他写入确认")
            append_event(
                connection,
                event_id=str(uuid.uuid4()),
                task_id=row["task_id"],
                attempt_id=row["attempt_id"],
                occurred_at=now,
                event_type="tool_approval_completed",
                payload=JsonObject(json.dumps(
                    {
                        "approval_id": approval_id,
                        "invocation_id": row["invocation_id"],
                        "invocation_version": row["invocation_version"],
                        "input_hash": row["input_hash"],
                        "stage": row["stage"],
                    },
                    ensure_ascii=False,
                )),
            )
        # 写入失败时只核对或补存本次回答，不回到发起步骤重跑外部调用。
    def get_approval_request(self, approval_id: str) -> JsonObject | None:
        """读取登记快照与回答；没有回答和明确拒绝是不同事实。"""
        _text("approval_id", approval_id)
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT * FROM approval_requests WHERE approval_id = ?",
                (approval_id,),
            ).fetchone()
            if row is None:
                return None
            final_input = JsonObject(row["final_input_json"])
            if final_input.sha256 != row["input_hash"]:
                raise ExecutionStoreError("审批输入快照与哈希不一致")
            answer = (
                None
                if row["result_json"] is None
                else JsonObject(row["result_json"]).as_dict()
            )
            return JsonObject(json.dumps(
                {
                    "approval_id": row["approval_id"],
                    "invocation_id": row["invocation_id"],
                    "invocation_version": row["invocation_version"],
                    "input_hash": row["input_hash"],
                    "final_input": final_input.as_dict(),
                    "permission_mode": row["permission_mode"],
                    "stage": row["stage"],
                    "created_at": row["created_at"],
                    "completed_at": row["completed_at"],
                    "result": answer,
                },
                ensure_ascii=False,
            ))

    def get_invocation(self, invocation_id: str) -> ToolInvocation | None:
        """读取已保存调用；不存在时返回 None，不补造执行状态。"""
        _text("invocation_id", invocation_id)

        with self.database.read() as connection:
            row = connection.execute(
                "SELECT * FROM tool_invocations WHERE invocation_id = ?",
                (invocation_id,),
            ).fetchone()
            return None if row is None else _invocation_from_row(row)

    def get_proposed_input(self, invocation_id: str) -> JsonObject | None:
        """读取原始参数，供后续审计及恢复核对使用。"""
        _text("invocation_id", invocation_id)

        with self.database.read() as connection:
            row = connection.execute(
                "SELECT proposed_input_json FROM tool_invocations "
                "WHERE invocation_id = ?",
                (invocation_id,),
            ).fetchone()
            return None if row is None else JsonObject(row["proposed_input_json"])
