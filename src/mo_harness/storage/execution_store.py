"""执行尝试、调用输入、审批与授权事实的事务存储。

受信任运行时计算策略；本模块核验持久身份及审批事实后条件写入。
受管理子任务的终态随父工具结果提交，状态、事件和 outbox 共用短事务。
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import UTC, datetime
from dataclasses import replace
import math
from mo_harness.storage.task_store import VersionConflict
from mo_harness.security.permissions import MODES, Decision
from mo_harness.storage.database import Database
from mo_harness.storage.event_store import append_event
from mo_harness.storage.managed_child_store import save_review_child_result
from mo_harness.tasks.models import (
    ContractError,
    InvocationStatus,
    JsonObject,
    RecoveryCapability,
    TaskStatus,
    ToolInvocation,
)
from mo_harness.tools.base import ToolResult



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
        recovery_capability=RecoveryCapability(row["recovery_capability"]),
        status=InvocationStatus(row["status"]),
        final_input=final_input,
        input_hash=row["input_hash"],
        result_ref=row["result_ref"],
        version=row["version"],
        schema_version=row["schema_version"],
    )

def _saved_tool_result(
    connection: sqlite3.Connection,
    invocation: ToolInvocation,
) -> ToolResult:
    """供结果重读与重复提交比对共用；不能把损坏引用当作无结果。"""
    row = connection.execute(
        "SELECT * FROM tool_results WHERE result_ref = ?",
        (invocation.result_ref,),
    ).fetchone()
    return tool_result_from_row(invocation, row)


def tool_result_from_row(invocation: ToolInvocation, row: sqlite3.Row | None) -> ToolResult:
    """恢复批读与单次查询使用相同的结果归属、版本和输入校验。"""
    if (
        invocation.result_ref is None
        or invocation.status not in (InvocationStatus.SUCCEEDED, InvocationStatus.FAILED)
    ):
        raise ExecutionStoreError("调用尚无有效的已确认结果引用")
    if row is None:
        raise ExecutionStoreError("调用引用的工具结果不存在")
    expected_status = (
        InvocationStatus.FAILED if row["is_error"] else InvocationStatus.SUCCEEDED
    )
    # 在调用方的同一事务视图中，核对结果所属调用、运行版本及输入身份。
    if (
        row["invocation_id"] != invocation.invocation_id
        or row["running_version"] + 1 != invocation.version
        or row["input_hash"] != invocation.input_hash
        or invocation.status != expected_status
    ):
        raise ExecutionStoreError("工具结果与调用身份、版本或状态不一致")
    # 每次构造独立 ToolResult，调用方后续修改对象不会改写持久正文。
    return ToolResult(row["content"], bool(row["is_error"]))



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
        message_ref: JsonObject | None = None,
    ) -> ToolInvocation:
        """保存调用意图，可同时绑定运行时提供的助手消息及模型调用位置。"""
        if not isinstance(invocation, ToolInvocation):
            raise ContractError("invocation 必须是 ToolInvocation")
        if not isinstance(proposed_input, JsonObject):
            raise ContractError("proposed_input 必须是 JsonObject")
        # 沿用 JsonObject，不另建消息引用对象；旧调用方不传时保持原行为。
        # 引用来自受信任 Session，不将引用本身当作消息存在或授权的证明。
        message = None
        if message_ref is not None:
            if not isinstance(message_ref, JsonObject):
                raise ContractError("message_ref 必须是 JsonObject")
            message = message_ref.as_dict()
            if set(message) != {"assistant_uuid", "tool_use_id", "call_index"}:
                raise ContractError("消息引用必须包含助手消息 UUID、模型调用 ID 和批次位置")
            _text("assistant_uuid", message["assistant_uuid"])
            _text("tool_use_id", message["tool_use_id"])
            if type(message["call_index"]) is not int or message["call_index"] < 0:
                raise ContractError("call_index 必须是大于等于 0 的整数")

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
                    or saved.recovery_capability != invocation.recovery_capability
                    or JsonObject(existing["proposed_input_json"]) != proposed_input
                ):
                    raise ExecutionConflict("调用 ID 已绑定不同的身份或原始参数")
                if message is not None:
                    link = connection.execute(
                        "SELECT assistant_uuid, tool_use_id, call_index "
                        "FROM tool_message_links WHERE invocation_id = ?",
                        (saved.invocation_id,),
                    ).fetchone()
                    # 重放不能把旧调用重新挂到另一条消息或批次位置。
                    if link is None or dict(link) != message:
                        raise ExecutionConflict("调用 ID 已绑定不同的模型消息引用")
                    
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

            if message is not None:
                # 会话从持久任务归属读取，不接受调用方另传一个 session_id。
                session_id = connection.execute(
                    "SELECT session_id FROM tasks WHERE task_id = ?",
                    (invocation.task_id,),
                ).fetchone()["session_id"]
                occupied = connection.execute(
                    "SELECT invocation_id FROM tool_message_links "
                    "WHERE session_id = ? AND assistant_uuid = ? "
                    "AND (tool_use_id = ? OR call_index = ?)",
                    (
                        session_id,
                        message["assistant_uuid"],
                        message["tool_use_id"],
                        message["call_index"],
                    ),
                ).fetchone()
                if occupied is not None:
                    # 即使换了随机 invocation_id，也必须先核对既有调用。
                    raise ExecutionConflict(
                        "模型消息调用已登记，不能创建另一条执行意图"
                    )
            
            now = datetime.now(UTC)
            connection.execute(
                """
                INSERT INTO tool_invocations (
                    invocation_id, logical_operation_id,
                    task_id, attempt_id, tool_name, proposed_input_json,
                    status, version, schema_version, created_at, recovery_capability
                ) VALUES (?, ?, ?, ?, ?, ?, 'proposed', 1, ?, ?, ?)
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
                    invocation.recovery_capability.value,
                ),
            )

            if message is not None:
                # 消息绑定、意图、事件和 outbox 同事务提交；不能留下半份映射。
                connection.execute(
                    "INSERT INTO tool_message_links "
                    "(invocation_id, session_id, assistant_uuid, tool_use_id, call_index) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        invocation.invocation_id,
                        session_id,
                        message["assistant_uuid"],
                        message["tool_use_id"],
                        message["call_index"],
                    ),
                )

            # 事件只携带调用及可选消息引用，原始参数保留在调用表。
            # 序列化或事件写入失败继续离开事务，意图、绑定和 outbox 一起回滚。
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
                        } | ({} if message is None else {"message_ref": message}),
                        ensure_ascii=False,
                    )
                ),
            )

        # 离开事务上下文后才返回，表示意图及关联事件已经提交。

        return invocation

    def record_tool_rejection(
        self,
        proposed: ToolInvocation,
        *,
        stage: str,
        reason: str,
    ) -> ToolInvocation:
        """记录本次未执行的明确拒绝，不伪造真实工具返回。"""
        if (
            not isinstance(proposed, ToolInvocation)
            or proposed.status != InvocationStatus.PROPOSED
            or proposed.result_ref is not None
        ):
            raise ContractError("拒绝记录只接受尚无真实结果的 proposed 快照")
        _text("stage", stage)
        _text("reason", reason)
        with self.database.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM tool_invocations WHERE invocation_id = ?",
                (proposed.invocation_id,),
            ).fetchone()
            if row is None:
                raise ExecutionStoreError("调用不存在")
            current = _invocation_from_row(row)
            # 完整快照绑定当时的输入和版本，旧拒绝不能覆盖后来变化的调用。
            if current != proposed:
                raise VersionConflict("拒绝对应的调用快照已经变化")
            denied = replace(
                current,
                status=InvocationStatus.DENIED,
                version=current.version + 1,
            )
            cursor = connection.execute(
                "UPDATE tool_invocations SET status = 'denied', version = ? "
                "WHERE invocation_id = ? AND status = 'proposed' AND version = ?",
                (denied.version, current.invocation_id, current.version),
            )
            if cursor.rowcount != 1:
                raise VersionConflict("拒绝提交条件已经变化")
            # 等待后得到的明确拒绝属于事实；任务停止不抹掉它，也不授予执行权。
            # 原参数、最终输入和已有审批保持；不新增 result_ref 或 tool_results。
            append_event(
                connection,
                event_id=str(uuid.uuid4()),
                task_id=current.task_id,
                attempt_id=current.attempt_id,
                occurred_at=datetime.now(UTC),
                event_type="tool_rejected",
                payload=JsonObject(
                    json.dumps(
                        {
                            "invocation_id": current.invocation_id,
                            "proposed_version": current.version,
                            "invocation_version": denied.version,
                            "input_hash": current.input_hash,
                            "stage": stage,
                            "reason": reason,
                        },
                        ensure_ascii=False,
                    )
                ),
            )
        # 状态、版本及原因事件／outbox 一起提交；失败全部回滚并向上传播。
        # 重复旧快照提交会冲突，调用方先读已有事实，不能重复等待或执行。
        return denied
    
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
        source: str = "unspecified",
    ) -> None:
        """保存原始策略观察；不改变调用状态，不将观察视为授权。"""
        _text("invocation_id", invocation_id)
        _text("expected_input_hash", expected_input_hash)
        # 来源只标记这次检查的位置；不是授权证据，也不改变检查次数。
        # 默认值兼容旧调用，新运行时调用点显式传入具体来源。
        _text("source", source)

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
        # 调用 ID 绑定具体工具调用，source 标记这次检查发生的位置。
        payload = JsonObject(
            json.dumps(
                {
                    "invocation_id": invocation_id,
                    "invocation_version": expected_version,
                    "input_hash": expected_input_hash,
                    "permission_mode": permission_mode,
                    "verdict": decision.verdict,
                    "reason": decision.reason,
                    "source": source,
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
                        # 事件只公开实际布尔结论；Hook 的自由文本正文留在绑定的审批表。
                        **{key: value for key, value in result.as_dict().items()
                           if key in {"allowed", "blocked", "request_allowed"} and type(value) is bool},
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

    def commit_authorization(
        self,
        invocation_id: str,
        *,
        expected_version: int,
        expected_input_hash: str,
        permission_mode: str,
        policy: Decision,
        decision: Decision,
        pretool: JsonObject,
        approval_ids: tuple[str, ...],
    ) -> ToolInvocation:
        """供 authorize_tool_call 提交授权事实，不作为客户端审批接口。"""
        _text("invocation_id", invocation_id)
        _text("expected_input_hash", expected_input_hash)
        if type(expected_version) is not int or expected_version < 1:
            raise ContractError("expected_version 必须是大于等于 1 的整数")
        if permission_mode not in MODES or not isinstance(pretool, JsonObject):
            raise ContractError("授权模式或前置判定格式无效")
        for value in (policy, decision):
            if not isinstance(value, Decision) or not isinstance(value.reason, str):
                raise ContractError("授权判定必须是有效的 Decision")
            if value.verdict not in ("allow", "ask"):
                raise ExecutionStoreError("拒绝或无效判定不能提交授权")
        if (
            not isinstance(approval_ids, tuple)
            or len(approval_ids) > 2
            or any(not isinstance(item, str) or not item.strip() for item in approval_ids)
            or len(set(approval_ids)) != len(approval_ids)
        ):
            raise ContractError("审批 ID 必须是最多两个不重复的非空字符串元组")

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
                raise VersionConflict("授权对应的调用版本或输入已经变化")
            if current.status != InvocationStatus.PROPOSED or current.final_input is None:
                raise ExecutionStoreError("只允许为具有最终输入的 proposed 调用提交授权")
            _require_task_for_intent(connection, current.task_id)

            # 读取该输入版本的全部请求，不能靠少传 ID 隐藏拒绝或未知回答。
            requests = connection.execute(
                "SELECT * FROM approval_requests "
                "WHERE invocation_id = ? AND invocation_version = ?",
                (invocation_id, expected_version),
            ).fetchall()
            if {item["approval_id"] for item in requests} != set(approval_ids):
                raise ExecutionStoreError("审批 ID 与当前输入版本的全部请求不一致")
            answers = {}
            for item in requests:
                if (
                    item["input_hash"] != current.input_hash
                    or JsonObject(item["final_input_json"]) != current.final_input
                    or item["permission_mode"] != permission_mode
                    or item["result_json"] is None
                    or item["completed_at"] is None
                ):
                    raise ExecutionStoreError("审批快照不匹配或回答尚未确认")
                answers[item["stage"]] = JsonObject(item["result_json"]).as_dict()

            if requests:
                request = answers.get("permission_request")
                human = answers.get("human_approval")
                if request is None or request.get("blocked") is not False:
                    raise ExecutionStoreError("缺少有效的 PermissionRequest 回答或已被阻断")
                if request.get("request_allowed") is True:
                    # 明确允许应跳过人工步骤；矛盾记录交核对，不选择性忽略。
                    if human is not None:
                        raise ExecutionStoreError("Hook 直接允许与人工审批记录矛盾")
                elif request.get("request_allowed") is False:
                    if human is None or human.get("allowed") is not True:
                        raise ExecutionStoreError("人工审批尚未确认允许或已拒绝")
                else:
                    raise ExecutionStoreError("PermissionRequest 回答格式无效")
            elif decision.verdict == "ask":
                raise ExecutionStoreError("当前判定需要审批，但没有匹配的完成记录")

            # 本次授权只绑定当前输入；版本递增后，旧调用方不能继续写入。
            updated = replace(
                current, status=InvocationStatus.AUTHORIZED, version=current.version + 1,
            )
            cursor = connection.execute(
                "UPDATE tool_invocations SET status = ?, version = ? "
                "WHERE invocation_id = ? AND version = ? AND input_hash = ? AND status = ?",
                (
                    updated.status.value, updated.version, invocation_id,
                    expected_version, expected_input_hash, InvocationStatus.PROPOSED.value,
                ),
            )
            if cursor.rowcount != 1:
                raise VersionConflict("授权条件更新未命中当前调用")
            # 授权依据保存在同事务事件中；不再复制参数正文或审批回答正文。
            append_event(
                connection,
                event_id=str(uuid.uuid4()),
                task_id=current.task_id,
                attempt_id=current.attempt_id,
                occurred_at=datetime.now(UTC),
                event_type="tool_authorized",
                payload=JsonObject(json.dumps(
                    {
                        "source": "runtime.authorize_tool_call",
                        "invocation_id": invocation_id,
                        "source_version": current.version,
                        "invocation_version": updated.version,
                        "input_hash": current.input_hash,
                        "permission_mode": permission_mode,
                        "policy": {"verdict": policy.verdict},
                        # 前置 Hook 的解释可能携带参数正文。持久授权审计只投影参与判定的字段。
                        "pretool": {key: value for key, value in pretool.as_dict().items()
                                    if key in {"blocked", "permission", "hooks_may_approve"}},
                        "decision": {"verdict": decision.verdict},
                        "approval_ids": list(approval_ids),
                    },
                    ensure_ascii=False,
                )),
            )
        # 事件／outbox 失败会连同状态及版本回滚；提交成功才返回 authorized。
        return updated

    def begin_tool_run(self, authorized: ToolInvocation) -> ToolInvocation:
        """仅供 prepare_tool_run 紧接本次授权调用，不作为恢复或客户端入口。"""
        if (
            not isinstance(authorized, ToolInvocation)
            or authorized.status != InvocationStatus.AUTHORIZED
        ):
            raise ContractError("必须传入本次授权返回的 ToolInvocation")

        with self.database.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM tool_invocations WHERE invocation_id = ?",
                (authorized.invocation_id,),
            ).fetchone()
            if row is None:
                raise ExecutionStoreError("调用不存在")
            current = _invocation_from_row(row)
            # 比较完整不可变快照，包含版本、输入、状态和尝试归属。
            # 两次短事务之间任何已提交变化，都不能沿用刚才的授权继续。
            if current != authorized:
                raise VersionConflict("运行登记对应的授权快照已经变化")
            # 复用当前 queued／running 门禁；此处不领取任务或修改任务状态。
            _require_task_for_intent(connection, current.task_id)

            updated = replace(
                current,
                status=InvocationStatus.RUNNING,
                version=current.version + 1,
            )
            cursor = connection.execute(
                "UPDATE tool_invocations SET status = ?, version = ? "
                "WHERE invocation_id = ? AND version = ? AND input_hash = ? "
                "AND status = ? AND attempt_id = ?",
                (
                    updated.status.value,
                    updated.version,
                    current.invocation_id,
                    current.version,
                    current.input_hash,
                    InvocationStatus.AUTHORIZED.value,
                    current.attempt_id,
                ),
            )
            if cursor.rowcount != 1:
                raise VersionConflict("运行条件更新未命中当前授权")

            # running 表示已跨入可能执行的窗口，不表示工具成功或一定已启动。
            # 状态、版本、事件及 outbox 一起提交；任一失败均向上抛出。
            append_event(
                connection,
                event_id=str(uuid.uuid4()),
                task_id=current.task_id,
                attempt_id=current.attempt_id,
                occurred_at=datetime.now(UTC),
                event_type="tool_running",
                payload=JsonObject(
                    json.dumps(
                        {
                            "source": "runtime.prepare_tool_run",
                            "invocation_id": current.invocation_id,
                            "authorization_version": current.version,
                            "invocation_version": updated.version,
                            "input_hash": current.input_hash,
                        },
                        ensure_ascii=False,
                    )
                ),
            )
        # 提交成功才交回运行快照；失败时调用方不得进入 tool.run。
        return updated

    def record_tool_result(
        self,
        running: ToolInvocation,
        *,
        result: ToolResult,
        execution_seconds: float | None = None,
        execution_error_type: str | None = None,
    ) -> ToolInvocation:
        """将实际结果与可用的本进程执行指标放入同一事务。"""
        with self.database.transaction() as connection:
            return self._record_tool_result_in(
                connection,
                running,
                result,
                execution_seconds=execution_seconds,
                execution_error_type=execution_error_type,
            )

    def _record_tool_result_in(
        self, connection, running, result, *,
        execution_seconds=None, execution_error_type=None,
    ):
        # 子执行者在同一事务追加关槽和唤醒；原调用版本与结果校验同源。
        if (
            not isinstance(running, ToolInvocation)
            or running.status != InvocationStatus.RUNNING
            or running.result_ref is not None
        ):
            raise ContractError("必须传入本次运行登记返回的 ToolInvocation")
        if (
            not isinstance(result, ToolResult)
            or not isinstance(result.content, str)
            or type(result.is_error) is not bool
        ):
            raise ContractError("结果必须包含字符串正文和明确的布尔错误标记")

        # 旧调用和跨进程完成允许缺少本进程计时。
        if execution_seconds is not None:
            if (
                type(execution_seconds) not in (int, float)
                or not math.isfinite(execution_seconds)
                or execution_seconds < 0
            ):
                raise ContractError(
                    "execution_seconds 必须是有限非负数"
                )

        if execution_error_type is not None:
            _text("execution_error_type", execution_error_type)
            if not result.is_error:
                raise ContractError(
                    "执行异常类型必须对应错误结果"
                )

        # 固定本次要提交的值；没有真实返回时，调用方不能构造成功结果补位。
        result = ToolResult(result.content, result.is_error)

        row = connection.execute(
            "SELECT * FROM tool_invocations WHERE invocation_id = ?",
            (running.invocation_id,),
        ).fetchone()
        if row is None:
            raise ExecutionStoreError("调用不存在")
        current = _invocation_from_row(row)
        if current != running:
            # 仅接受同一运行快照的相同结果补存，不重复调用工具或生成事件。
            if (
                current.status not in (InvocationStatus.SUCCEEDED, InvocationStatus.FAILED)
                or current.version != running.version + 1
                or replace(
                    current, status=InvocationStatus.RUNNING,
                    version=running.version, result_ref=None,
                ) != running
            ):
                raise VersionConflict("结果对应的运行快照已经变化")
            if _saved_tool_result(connection, current) != result:
                raise ExecutionConflict("同一运行已保存不同结果，不能覆盖")
            return current

        # 这里记录已发生的事实；任务随后停止也不能抹掉实际返回值。
        # 父任务生命周期仍由 Worker 收尾。
        result_ref = str(uuid.uuid4())
        now = datetime.now(UTC)
        updated = replace(
            current,
            status=(InvocationStatus.FAILED if result.is_error else InvocationStatus.SUCCEEDED),
            result_ref=result_ref,
            version=current.version + 1,
        )
        connection.execute(
            "INSERT INTO tool_results (result_ref, invocation_id, running_version, "
            "input_hash, content, is_error, completed_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                result_ref, current.invocation_id, current.version,
                current.input_hash, result.content, int(result.is_error),
                now.isoformat(timespec="microseconds"),
            ),
        )
        cursor = connection.execute(
            "UPDATE tool_invocations SET status = ?, version = ?, result_ref = ? "
            "WHERE invocation_id = ? AND version = ? AND input_hash = ? "
            "AND status = ? AND attempt_id = ?",
            (
                updated.status.value, updated.version, result_ref,
                current.invocation_id, current.version, current.input_hash,
                InvocationStatus.RUNNING.value, current.attempt_id,
            ),
        )
        if cursor.rowcount != 1:
            raise VersionConflict("结果条件更新未命中当前运行")
        # 事件只携带结果引用及输入身份，避免正文再复制进兼容日志。
        # 正文、状态、版本、事件与 outbox 共用事务，任一步失败整体回滚。
        append_event(
            connection,
            event_id=str(uuid.uuid4()),
            task_id=current.task_id,
            attempt_id=current.attempt_id,
            occurred_at=now,
            event_type="tool_result_saved",
            payload=JsonObject(
                json.dumps(
                    {
                        "invocation_id": current.invocation_id,
                        "running_version": current.version,
                        "invocation_version": updated.version,
                        "input_hash": current.input_hash,
                        "status": updated.status.value,
                        "result_ref": result_ref,
                        "execution_seconds": execution_seconds,
                        "execution_error_type": execution_error_type,
                    },
                    ensure_ascii=False,
                )
            ),
        )
        if current.tool_name == "Task":
            # 子任务终态和父工具结果共享本事务，父轮随后才收到结果。
            save_review_child_result(connection, updated, result)
        return updated

    def get_tool_result(self, invocation_id: str) -> ToolResult | None:
        """在同一只读视图核对并返回工具结果；未保存时返回 None。"""
        _text("invocation_id", invocation_id)
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT * FROM tool_invocations WHERE invocation_id = ?",
                (invocation_id,),
            ).fetchone()
            if row is None:
                return None
            invocation = _invocation_from_row(row)
            if invocation.result_ref is None:
                return None
            # 已有引用却缺正文或绑定不符时抛错，不能伪装成可重跑的无结果。
            return _saved_tool_result(connection, invocation)

    def begin_posttool_run(
        self,
        completed: ToolInvocation,
        *,
        permission_mode: str,
    ) -> str:
        """在等待 PostToolUse 前登记；只接受已保存真实结果的调用。"""
        if (
            not isinstance(completed, ToolInvocation)
            or completed.status
            not in (InvocationStatus.SUCCEEDED, InvocationStatus.FAILED)
            or completed.result_ref is None
        ):
            raise ContractError("后置 Hook 必须绑定已有结果的完成调用")
        if permission_mode not in MODES:
            raise ContractError("权限模式不受支持")
        with self.database.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM tool_invocations WHERE invocation_id = ?",
                (completed.invocation_id,),
            ).fetchone()
            if row is None:
                raise ExecutionStoreError("调用不存在")
            current = _invocation_from_row(row)
            if current != completed:
                raise VersionConflict("后置 Hook 对应的完成快照已经变化")
            # 新的外部 Hook 开始前检查任务仍允许推进，并核验实际结果绑定。
            _require_task_for_intent(connection, current.task_id)
            _saved_tool_result(connection, current)
            existing = connection.execute(
                "SELECT posttool_id FROM posttool_runs WHERE invocation_id = ?",
                (current.invocation_id,),
            ).fetchone()
            if existing is not None:
                raise ExecutionConflict(
                    "后置 Hook 已登记，须核对既有记录，不能自动重跑"
                )
            posttool_id = str(uuid.uuid4())
            now = datetime.now(UTC)
            connection.execute(
                "INSERT INTO posttool_runs (posttool_id, invocation_id, invocation_version, "
                "input_hash, result_ref, permission_mode, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    posttool_id,
                    current.invocation_id,
                    current.version,
                    current.input_hash,
                    current.result_ref,
                    permission_mode,
                    now.isoformat(timespec="microseconds"),
                ),
            )
            # 正文仍在结果表；事件只保存本次 Hook 及其输入／结果身份。
            append_event(
                connection,
                event_id=str(uuid.uuid4()),
                task_id=current.task_id,
                attempt_id=current.attempt_id,
                occurred_at=now,
                event_type="tool_posttool_started",
                payload=JsonObject(
                    json.dumps(
                        {
                            "posttool_id": posttool_id,
                            "invocation_id": current.invocation_id,
                            "invocation_version": current.version,
                            "input_hash": current.input_hash,
                            "result_ref": current.result_ref,
                        },
                        ensure_ascii=False,
                    )
                ),
            )
        # 只有登记和事件提交成功，运行时才可进入外部 Hook 的 await。
        return posttool_id

    def complete_posttool_run(self, posttool_id: str, *, outcome: JsonObject) -> None:
        """保存运行时实际收到的 Hook 返回；不修改工具结果及调用版本。"""
        _text("posttool_id", posttool_id)
        if not isinstance(outcome, JsonObject):
            raise ContractError("后置 Hook 返回必须是 JsonObject")
        with self.database.transaction() as connection:
            row = connection.execute(
                "SELECT p.*, i.task_id, i.attempt_id FROM posttool_runs AS p "
                "JOIN tool_invocations AS i ON i.invocation_id = p.invocation_id "
                "WHERE p.posttool_id = ?",
                (posttool_id,),
            ).fetchone()
            if row is None:
                raise ExecutionStoreError("后置 Hook 记录不存在")
            if row["outcome_json"] is not None:
                if JsonObject(row["outcome_json"]) != outcome:
                    raise ExecutionConflict("后置 Hook 已保存不同返回，不能覆盖")
                return
            # 即使等待期间任务已停止，也保留旧 Hook 实际返回的事实。
            # 此处不重新执行 Hook，不把其反馈写成工具的新结果。
            now = datetime.now(UTC)
            cursor = connection.execute(
                "UPDATE posttool_runs SET outcome_json = ?, completed_at = ? "
                "WHERE posttool_id = ? AND outcome_json IS NULL",
                (outcome.text, now.isoformat(timespec="microseconds"), posttool_id),
            )
            if cursor.rowcount != 1:
                raise ExecutionConflict("后置 Hook 完成条件已经变化")
            append_event(
                connection,
                event_id=str(uuid.uuid4()),
                task_id=row["task_id"],
                attempt_id=row["attempt_id"],
                occurred_at=now,
                event_type="tool_posttool_completed",
                payload=JsonObject(
                    json.dumps(
                        {
                            "posttool_id": posttool_id,
                            "invocation_id": row["invocation_id"],
                            "invocation_version": row["invocation_version"],
                            "input_hash": row["input_hash"],
                            "result_ref": row["result_ref"],
                        },
                        ensure_ascii=False,
                    )
                ),
            )
        # 返回正文、完成事件和 outbox 共用事务；失败保留未确认状态并抛出。

    def get_posttool_run(self, invocation_id: str) -> JsonObject | None:
        """区分未登记、已登记无返回与已确认返回，不自动重跑 Hook。"""
        _text("invocation_id", invocation_id)
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT * FROM posttool_runs WHERE invocation_id = ?",
                (invocation_id,),
            ).fetchone()
            if row is None:
                return None
            return JsonObject(
                json.dumps(
                    {
                        "posttool_id": row["posttool_id"],
                        "invocation_id": row["invocation_id"],
                        "invocation_version": row["invocation_version"],
                        "input_hash": row["input_hash"],
                        "result_ref": row["result_ref"],
                        "permission_mode": row["permission_mode"],
                        "created_at": row["created_at"],
                        "completed_at": row["completed_at"],
                        "outcome": (
                            None
                            if row["outcome_json"] is None
                            else JsonObject(row["outcome_json"]).as_dict()
                        ),
                    },
                    ensure_ascii=False,
                )
            )

    def get_message_invocation(
        self,
        session_id: str,
        assistant_uuid: str,
        tool_use_id: str,
    ) -> ToolInvocation | None:
        """按原助手消息与模型调用 ID 查当前执行事实，不自动创建或重跑。"""
        _text("session_id", session_id)
        _text("assistant_uuid", assistant_uuid)
        _text("tool_use_id", tool_use_id)
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT i.*, t.session_id AS actual_session_id "
                "FROM tool_message_links AS m "
                "JOIN tool_invocations AS i ON i.invocation_id = m.invocation_id "
                "JOIN tasks AS t ON t.task_id = i.task_id "
                "WHERE m.session_id = ? AND m.assistant_uuid = ? AND m.tool_use_id = ?",
                (session_id, assistant_uuid, tool_use_id),
            ).fetchone()
            if row is None:
                return None
            # 查到跨会话的损坏绑定时显式停止，不能当作无记录再执行一次。
            if row["actual_session_id"] != session_id:
                raise ExecutionStoreError("模型消息绑定与任务所属会话不一致")
            return _invocation_from_row(row)
    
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
