"""受管理工具调用的策略入口。

本批只运行原始权限策略并记录观察；Hook 合并和人工审批随后接入。
策略观察保持 proposed，不表示已授权或已执行。
"""

from __future__ import annotations

from pathlib import Path

from mo_harness.security.hooks import HookOutcome
from mo_harness.security.permissions import Decision, Permissions
from mo_harness.storage.execution_store import ExecutionStore, ExecutionStoreError
from mo_harness.storage.task_store import TaskStore, VersionConflict
from mo_harness.tasks.models import ContractError, InvocationStatus, TaskStatus
from mo_harness.tools.base import Tool



def merge_pretool_permission(
    policy: Decision,
    pre: HookOutcome,
    *,
    hooks_may_approve: bool,
) -> Decision:
    """合并前置 Hook 与原始策略，返回新判定，不修改输入对象。"""
    # 当前 Session 先处理前置 Hook 的阻断／拒绝，保留相同原因优先级。
    if pre.blocked or pre.permission == "deny":
        return Decision(
            "deny",
            pre.reason or pre.permission_reason or "未提供原因",
        )

    # 原始策略拒绝时立即返回；Hook 的 allow 不能覆盖强制拒绝。
    if policy.verdict == "deny":
        return Decision("deny", policy.reason)

    # 保留原始策略对象，用独立对象承载合并结果。
    result = Decision(policy.verdict, policy.reason)
    if (
        result.verdict == "ask"
        and pre.permission == "allow"
        and hooks_may_approve
    ):
        # 复用已有配置开关；只调整合并结果，保留当前 Session 的原因语义。
        result.verdict = "allow"

    if result.verdict == "allow" and pre.permission == "ask":
        # Hook 要求审批时收紧原始 allow，交给后续审批流程处理。
        result.verdict = "ask"
        result.reason = pre.permission_reason or "Hook 要求审批"

    # 无意见或不满足覆盖条件时，保留原始判定值；不迁移调用状态或执行工具。
    return result


def check_tool_permission(
    execution: ExecutionStore,
    invocation_id: str,
    *,
    expected_version: int,
    permissions: Permissions,
    tool: Tool,
) -> Decision:
    """用真实工具及会话权限检查持久输入，保存观察后返回原始判定。"""
    if type(expected_version) is not int or expected_version < 1:
        raise ContractError("expected_version 必须是大于等于 1 的整数")
    invocation = execution.get_invocation(invocation_id)
    if invocation is None:
        raise ExecutionStoreError("调用不存在")
    if invocation.version != expected_version:
        raise VersionConflict("调用版本已经变化")
    if invocation.status != InvocationStatus.PROPOSED:
        raise ExecutionStoreError("只允许检查 proposed 调用的原始策略")
    if invocation.final_input is None or invocation.input_hash is None:
        raise ExecutionStoreError("调用尚未保存最终输入")
    if tool.name != invocation.tool_name:
        raise ExecutionStoreError("实际工具与调用记录不一致")

    # 使用现有任务／会话记录绑定目录，防止拿其他项目的权限上下文检查。
    tasks = TaskStore(execution.database)
    task = tasks.get_task(invocation.task_id)
    if task is None or task.status not in (TaskStatus.QUEUED, TaskStatus.RUNNING):
        raise ExecutionStoreError("当前任务状态不允许检查执行策略")
    session = tasks.get_session(task.session_id)
    if session is None:
        raise ExecutionStoreError("任务所属会话不存在")
    requested = Path(session.requested_cwd)
    actual = Path(session.cwd)
    if not requested.is_absolute() or not actual.is_absolute():
        raise ExecutionStoreError("会话目录必须是绝对路径")
    if (
        permissions.requested_project != requested.absolute()
        or permissions.project != actual.resolve()
    ):
        raise ExecutionStoreError("权限上下文不属于调用所在会话")

    # 参数校验与策略计算均在数据库事务外；两次读取使用独立参数副本。
    problem = tool.check(invocation.final_input.as_dict())
    if problem:
        raise ExecutionStoreError(f"最终参数无效：{problem}")
    mode = permissions.mode
    decision = permissions.decide(
        tool.name,
        invocation.final_input.as_dict(),
        tool.read_only,
    )
    if permissions.mode != mode:
        raise ExecutionStoreError("策略检查期间权限模式已变化")

    # 存储层在短事务内重验版本、哈希和状态，拒绝计算期间产生的陈旧判定。
    # 审计失败或版本冲突继续抛出；本函数不吞错后返回 allow。
    execution.record_policy_check(
        invocation_id,
        expected_version=expected_version,
        expected_input_hash=invocation.input_hash,
        permission_mode=mode,
        decision=decision,
    )
    return decision