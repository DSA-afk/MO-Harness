"""状态迁移的结构规则及其业务核验要求。

返回的条件集合是调用方必须核验的职责清单，不是已经通过的证据。
本模块不接受客户端布尔值来证明授权或完成，也不直接修改状态。
"""

from __future__ import annotations

from enum import StrEnum

from mo_harness.tasks.models import (
    ContractError,
    InvocationStatus,
    StepStatus,
    TaskStatus,
)


class InvalidTransition(ContractError):
    """状态迁移不在当前完整迁移表中。"""


class TransitionCheck(StrEnum):
    SAFE_BOUNDARY = "safe_boundary"
    EXECUTION_OWNER_VALID = "execution_owner_valid"
    RECOVERY_REQUIRED = "recovery_required"
    CONTINUATION_VERIFIED = "continuation_verified"
    WAIT_REGISTERED = "wait_registered"
    REVIEW_RESOLVED = "review_resolved"
    ACCEPTANCE_PASSED = "acceptance_passed"
    FAILURE_RECORDED = "failure_recorded"
    AUTHORIZATION_VALID = "authorization_valid"
    DECISION_RECORDED = "decision_recorded"
    RESULT_PERSISTED = "result_persisted"
    CANCELLATION_VERIFIED = "cancellation_verified"
    EXECUTION_RECONCILED = "execution_reconciled"


# 每个状态均显式列出；空集合表示终态不能继续迁移。
_TASK_TRANSITIONS = {
    TaskStatus.QUEUED: frozenset({
        TaskStatus.RUNNING,
        TaskStatus.PAUSED,
        TaskStatus.CANCELLED,
    }),
    TaskStatus.RUNNING: frozenset({
        TaskStatus.WAITING_APPROVAL,
        TaskStatus.WAITING_CHILDREN,
        TaskStatus.PAUSED,
        TaskStatus.RECOVERING,
        TaskStatus.SUCCEEDED,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    }),
    TaskStatus.WAITING_APPROVAL: frozenset({
        TaskStatus.QUEUED,
        TaskStatus.PAUSED,
        TaskStatus.CANCELLED,
    }),
    TaskStatus.WAITING_CHILDREN: frozenset({
        TaskStatus.QUEUED,
        TaskStatus.PAUSED,
        TaskStatus.CANCELLED,
    }),
    TaskStatus.PAUSED: frozenset({
        TaskStatus.QUEUED,
        TaskStatus.CANCELLED,
        # 完成入口必须提供程序验收事实，此处只开放迁移形状。
        TaskStatus.SUCCEEDED,
    }),
    TaskStatus.RECOVERING: frozenset({
        TaskStatus.QUEUED,
        TaskStatus.NEEDS_REVIEW,
        TaskStatus.FAILED,
    }),
    TaskStatus.NEEDS_REVIEW: frozenset({
        TaskStatus.QUEUED,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    }),
    TaskStatus.SUCCEEDED: frozenset(),
    TaskStatus.FAILED: frozenset(),
    TaskStatus.CANCELLED: frozenset(),
}


_INVOCATION_TRANSITIONS = {
    InvocationStatus.PROPOSED: frozenset({
        InvocationStatus.AUTHORIZED,
        InvocationStatus.DENIED,
        InvocationStatus.CANCELLED,
        InvocationStatus.FAILED,
    }),
    InvocationStatus.AUTHORIZED: frozenset({
        InvocationStatus.RUNNING,
        InvocationStatus.DENIED,
        InvocationStatus.CANCELLED,
    }),
    InvocationStatus.RUNNING: frozenset({
        InvocationStatus.SUCCEEDED,
        InvocationStatus.FAILED,
        InvocationStatus.CANCELLED,
        InvocationStatus.UNKNOWN,
    }),
    InvocationStatus.UNKNOWN: frozenset({
        InvocationStatus.SUCCEEDED,
        InvocationStatus.FAILED,
        InvocationStatus.CANCELLED,
    }),
    InvocationStatus.DENIED: frozenset(),
    InvocationStatus.CANCELLED: frozenset(),
    InvocationStatus.SUCCEEDED: frozenset(),
    InvocationStatus.FAILED: frozenset(),
}


_STEP_TRANSITIONS = {
    StepStatus.PENDING: frozenset({
        StepStatus.RUNNING,
        StepStatus.CANCELLED,
    }),
    StepStatus.RUNNING: frozenset({
        StepStatus.SUCCEEDED,
        StepStatus.FAILED,
        StepStatus.CANCELLED,
    }),
    StepStatus.SUCCEEDED: frozenset(),
    StepStatus.FAILED: frozenset(),
    StepStatus.CANCELLED: frozenset(),
}


def task_transition_requirements(
    source: TaskStatus,
    target: TaskStatus,
) -> frozenset[TransitionCheck]:
    """检查任务迁移结构，返回提交前必须核验的条件。"""
    if not isinstance(source, TaskStatus) or not isinstance(target, TaskStatus):
        raise ContractError("任务状态必须使用 TaskStatus")
    if target not in _TASK_TRANSITIONS[source]:
        raise InvalidTransition(f"不允许任务迁移：{source.value} → {target.value}")

    checks: set[TransitionCheck] = set()

    # 恢复与待核对允许保留不确定性；其他目的状态要求执行已到安全边界。
    # 安全边界不表示历史操作没有副作用。
    if target not in {TaskStatus.RECOVERING, TaskStatus.NEEDS_REVIEW}:
        checks.add(TransitionCheck.SAFE_BOUNDARY)

    if target == TaskStatus.RUNNING:
        checks.update({
            TransitionCheck.EXECUTION_OWNER_VALID,
            TransitionCheck.CONTINUATION_VERIFIED,
        })
    if target == TaskStatus.QUEUED:
        # 按来源分别核对审批、子任务、显式恢复或恢复核对结果。
        checks.add(TransitionCheck.CONTINUATION_VERIFIED)
    if target in {TaskStatus.WAITING_APPROVAL, TaskStatus.WAITING_CHILDREN}:
        checks.add(TransitionCheck.WAIT_REGISTERED)
    if target == TaskStatus.RECOVERING:
        checks.add(TransitionCheck.RECOVERY_REQUIRED)
    if source == TaskStatus.NEEDS_REVIEW:
        checks.add(TransitionCheck.REVIEW_RESOLVED)
    if target == TaskStatus.SUCCEEDED:
        checks.add(TransitionCheck.ACCEPTANCE_PASSED)
    if target == TaskStatus.FAILED:
        checks.add(TransitionCheck.FAILURE_RECORDED)
    if target == TaskStatus.CANCELLED:
        checks.add(TransitionCheck.CANCELLATION_VERIFIED)

    return frozenset(checks)


def invocation_transition_requirements(
    source: InvocationStatus,
    target: InvocationStatus,
) -> frozenset[TransitionCheck]:
    """检查调用迁移结构；未知结果只能通过核对进入已确认状态。"""
    if not isinstance(source, InvocationStatus) or not isinstance(target, InvocationStatus):
        raise ContractError("调用状态必须使用 InvocationStatus")
    if target not in _INVOCATION_TRANSITIONS[source]:
        raise InvalidTransition(f"不允许调用迁移：{source.value} → {target.value}")

    checks: set[TransitionCheck] = set()

    if target in {InvocationStatus.AUTHORIZED, InvocationStatus.RUNNING}:
        # 真正开始之前再次确认授权仍绑定当前最终输入。
        checks.add(TransitionCheck.AUTHORIZATION_VALID)
    if target == InvocationStatus.DENIED:
        checks.add(TransitionCheck.DECISION_RECORDED)
    if target in {InvocationStatus.SUCCEEDED, InvocationStatus.FAILED}:
        checks.add(TransitionCheck.RESULT_PERSISTED)
    if target == InvocationStatus.FAILED:
        checks.add(TransitionCheck.FAILURE_RECORDED)
    if target == InvocationStatus.CANCELLED:
        checks.update({
            TransitionCheck.SAFE_BOUNDARY,
            TransitionCheck.CANCELLATION_VERIFIED,
        })
    if source == InvocationStatus.UNKNOWN or (
        source == InvocationStatus.RUNNING
        and target == InvocationStatus.CANCELLED
    ):
        checks.add(TransitionCheck.EXECUTION_RECONCILED)

    return frozenset(checks)


def step_transition_requirements(
    source: StepStatus,
    target: StepStatus,
) -> frozenset[TransitionCheck]:
    """检查步骤迁移结构；依赖、完成证据及执行归属由调用方核验。"""
    if not isinstance(source, StepStatus) or not isinstance(target, StepStatus):
        raise ContractError("步骤状态必须使用 StepStatus")
    if target not in _STEP_TRANSITIONS[source]:
        raise InvalidTransition(f"不允许步骤迁移：{source.value} → {target.value}")

    checks = {TransitionCheck.SAFE_BOUNDARY}
    if target == StepStatus.RUNNING:
        checks.update({
            TransitionCheck.EXECUTION_OWNER_VALID,
            TransitionCheck.CONTINUATION_VERIFIED,
        })
    if target in {StepStatus.SUCCEEDED, StepStatus.FAILED}:
        checks.add(TransitionCheck.RESULT_PERSISTED)
    if target == StepStatus.FAILED:
        checks.add(TransitionCheck.FAILURE_RECORDED)
    if target == StepStatus.CANCELLED:
        checks.add(TransitionCheck.CANCELLATION_VERIFIED)

    return frozenset(checks)
