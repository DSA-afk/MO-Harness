"""持久任务的数据契约。

这些对象表示待提交或已读取的记录，不负责数据库提交、授权或工具执行。
跨记录归属、依赖关系及业务证据，由后续存储和服务入口核验。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

CONTRACT_SCHEMA_VERSION = 1


class ContractError(ValueError):
    """数据不满足当前任务契约。"""

class SessionStatus(StrEnum):
    ACTIVE = "active"
    CLOSED = "closed"

class TaskStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    WAITING_APPROVAL = "waiting_approval"
    WAITING_CHILDREN = "waiting_children"
    PAUSED = "paused"
    RECOVERING = "recovering"
    NEEDS_REVIEW = "needs_review"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"

class StepStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"

class InvocationStatus(StrEnum):
    PROPOSED = "proposed"
    AUTHORIZED = "authorized"
    RUNNING = "running"
    DENIED = "denied"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"
    SUCCEEDED = "succeeded"
    FAILED = "failed"

class RecoveryCapability(StrEnum):
    # 声明指向当前受管理运行时实际提供的核对方式，不能代替本次授权或已确认结果。
    MANUAL_REVIEW = "manual_review"
    REREAD = "reread"
    FILE_CHECKPOINT = "file_checkpoint"
    CHILD_RESULT = "child_result"
    EXTERNAL_IDEMPOTENT = "external_idempotent"


def _check_texts(**values: str) -> None:
    # 只验证字段形状，不把字段值放进异常，避免输出敏感正文。
    for name, value in values.items():
        if not isinstance(value, str) or not value.strip():
            raise ContractError(f"{name} 必须是非空字符串")


def _check_integer(name: str, value: int, minimum: int) -> None:
    # bool 是 int 的子类，必须明确排除。
    if type(value) is not int or value < minimum:
        raise ContractError(f"{name} 必须是大于等于 {minimum} 的整数")


def _check_schema(version: int) -> None:
    # 格式版本与任务状态版本分开；未知格式交给显式迁移处理。
    if type(version) is not int or version != CONTRACT_SCHEMA_VERSION:
        raise ContractError("不支持该数据契约版本")


def _check_status(value: StrEnum, expected: type[StrEnum]) -> None:
    # 外部字符串应先经过相应枚举构造，不能直接混入记录。
    if not isinstance(value, expected):
        raise ContractError(f"status 必须使用 {expected.__name__}")


def _check_utc(name: str, value: datetime) -> None:
    # 时间用于记录发生时刻；提交先后由事件 seq 决定。
    if not isinstance(value, datetime) or value.utcoffset() != timedelta(0):
        raise ContractError(f"{name} 必须是带 UTC 时区的 datetime")


def _check_refs(name: str, values: tuple[str, ...]) -> None:
    # 使用不可变元组，避免记录创建后被列表修改。
    if not isinstance(values, tuple):
        raise ContractError(f"{name} 必须是元组")
    for value in values:
        _check_texts(**{name: value})


def _json_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("JSON 对象存在重复字段")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> None:
    raise ValueError("JSON 不允许非有限数值")


@dataclass(frozen=True, slots=True)
class JsonObject:
    """保存不可变的 JSON 对象正文，读取时返回独立副本。"""

    text: str = "{}"

    def __post_init__(self) -> None:
        if not isinstance(self.text, str):
            raise ContractError("JSON 正文必须是字符串")
        try:
            value = json.loads(
                self.text,
                object_pairs_hook=_json_pairs,
                parse_constant=_reject_json_constant,
            )
            if not isinstance(value, dict):
                raise ValueError("顶层必须是对象")

            # 本框架统一键顺序和分隔符，供本地存储及参数哈希使用。
            normalized = json.dumps(
                value,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            )
            normalized.encode("utf-8")
        except (TypeError, ValueError, RecursionError) as error:
            raise ContractError("正文必须是有效的 UTF-8 JSON 对象") from error

        object.__setattr__(self, "text", normalized)

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()

    def as_dict(self) -> dict[str, Any]:
        # 每次重新解析；调用方修改返回值不会改变当前记录。
        return json.loads(self.text)


@dataclass(frozen=True, slots=True, kw_only=True)
class SessionRecord:
    session_id: str
    requested_cwd: str
    cwd: str
    transcript_path: str
    config_version: str
    created_at: datetime
    updated_at: datetime
    message_seq: int = 0
    parent_session_id: str | None = None
    source_message_seq: int | None = None
    status: SessionStatus = SessionStatus.ACTIVE
    schema_version: int = CONTRACT_SCHEMA_VERSION

    def __post_init__(self) -> None:
        _check_schema(self.schema_version)
        _check_status(self.status, SessionStatus)
        _check_texts(
            session_id=self.session_id,
            requested_cwd=self.requested_cwd,
            cwd=self.cwd,
            transcript_path=self.transcript_path,
            config_version=self.config_version,
        )
        _check_integer("message_seq", self.message_seq, 0)
        _check_utc("created_at", self.created_at)
        _check_utc("updated_at", self.updated_at)
        if self.parent_session_id is not None:
            _check_texts(parent_session_id=self.parent_session_id)
        if self.source_message_seq is not None:
            _check_integer("source_message_seq", self.source_message_seq, 0)
            if self.parent_session_id is None:
                raise ContractError("来源消息位置必须关联父会话")


@dataclass(frozen=True, slots=True, kw_only=True)
class TaskState:
    task_id: str
    session_id: str
    root_task_id: str
    goal: str
    created_at: datetime
    updated_at: datetime
    parent_task_id: str | None = None
    status: TaskStatus = TaskStatus.QUEUED
    version: int = 1
    plan: str = ""
    budget: JsonObject = field(default_factory=JsonObject)
    schema_version: int = CONTRACT_SCHEMA_VERSION

    def __post_init__(self) -> None:
        _check_schema(self.schema_version)
        _check_status(self.status, TaskStatus)
        _check_texts(
            task_id=self.task_id,
            session_id=self.session_id,
            root_task_id=self.root_task_id,
            goal=self.goal,
        )
        _check_integer("version", self.version, 1)
        _check_utc("created_at", self.created_at)
        _check_utc("updated_at", self.updated_at)
        if not isinstance(self.plan, str) or not isinstance(self.budget, JsonObject):
            raise ContractError("plan 必须是字符串，budget 必须是 JsonObject")
        if self.parent_task_id is None:
            if self.root_task_id != self.task_id:
                raise ContractError("根任务的 root_task_id 必须等于 task_id")
        else:
            _check_texts(parent_task_id=self.parent_task_id)
            if self.parent_task_id == self.task_id:
                raise ContractError("任务不能以自身为父任务")


@dataclass(frozen=True, slots=True, kw_only=True)
class TaskStep:
    step_id: str
    task_id: str
    description: str
    depends_on: tuple[str, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    status: StepStatus = StepStatus.PENDING
    version: int = 1
    schema_version: int = CONTRACT_SCHEMA_VERSION

    def __post_init__(self) -> None:
        _check_schema(self.schema_version)
        _check_status(self.status, StepStatus)
        _check_texts(
            step_id=self.step_id,
            task_id=self.task_id,
            description=self.description,
        )
        _check_integer("version", self.version, 1)
        _check_refs("depends_on", self.depends_on)
        _check_refs("evidence_refs", self.evidence_refs)
        if self.step_id in self.depends_on:
            raise ContractError("步骤不能依赖自身")
        if len(set(self.depends_on)) != len(self.depends_on):
            raise ContractError("步骤依赖不能重复")
        # 跨步骤的归属、引用存在性与依赖环，交给存储入口核验。


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolInvocation:
    invocation_id: str
    logical_operation_id: str
    task_id: str
    attempt_id: str
    tool_name: str
    recovery_capability: RecoveryCapability = RecoveryCapability.MANUAL_REVIEW
    status: InvocationStatus = InvocationStatus.PROPOSED
    final_input: JsonObject | None = None
    input_hash: str | None = None
    result_ref: str | None = None
    version: int = 1
    schema_version: int = CONTRACT_SCHEMA_VERSION

    def __post_init__(self) -> None:
        _check_schema(self.schema_version)
        _check_status(self.status, InvocationStatus)
        _check_status(self.recovery_capability, RecoveryCapability)
        _check_texts(
            invocation_id=self.invocation_id,
            logical_operation_id=self.logical_operation_id,
            task_id=self.task_id,
            attempt_id=self.attempt_id,
            tool_name=self.tool_name,
        )
        _check_integer("version", self.version, 1)

        # 最终输入尚未形成时，两项均为 None，不能用空对象假装已经确定。
        if (self.final_input is None) != (self.input_hash is None):
            raise ContractError("最终输入和参数哈希必须同时存在或同时缺失")
        if self.final_input is not None:
            if not isinstance(self.final_input, JsonObject):
                raise ContractError("final_input 必须是 JsonObject")
            if self.input_hash != self.final_input.sha256:
                raise ContractError("参数哈希与最终输入不一致")

        if self.status in {
            InvocationStatus.AUTHORIZED,
            InvocationStatus.RUNNING,
            InvocationStatus.SUCCEEDED,
        } and self.final_input is None:
            raise ContractError("当前调用状态必须具有最终输入及其哈希")

        if self.result_ref is not None:
            _check_texts(result_ref=self.result_ref)
        if self.status in {
            InvocationStatus.SUCCEEDED,
            InvocationStatus.FAILED,
        } and self.result_ref is None:
            raise ContractError("已确认的调用结果必须具有持久结果引用")


@dataclass(frozen=True, slots=True, kw_only=True)
class TaskEvent:
    event_id: str
    task_id: str
    seq: int
    occurred_at: datetime
    event_type: str
    payload: JsonObject
    parent_task_id: str | None = None
    attempt_id: str | None = None
    schema_version: int = CONTRACT_SCHEMA_VERSION

    def __post_init__(self) -> None:
        _check_schema(self.schema_version)
        _check_texts(
            event_id=self.event_id,
            task_id=self.task_id,
            event_type=self.event_type,
        )
        _check_integer("seq", self.seq, 1)
        _check_utc("occurred_at", self.occurred_at)
        if not isinstance(self.payload, JsonObject):
            raise ContractError("payload 必须是 JsonObject")
        if self.parent_task_id is not None:
            _check_texts(parent_task_id=self.parent_task_id)
        if self.attempt_id is not None:
            _check_texts(attempt_id=self.attempt_id)
