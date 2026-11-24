"""检查后台任务的合法状态迁移；执行权与完成证据由写入事务核验。"""

from __future__ import annotations

from mo_harness.tasks.models import ContractError, TaskStatus


class InvalidTransition(ContractError):
    """当前任务状态不允许转入目标状态。"""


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
        TaskStatus.RECOVERING,  # 独立子执行结果未知，父调用随之进入核对。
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


def validate_task_transition(source: TaskStatus, target: TaskStatus) -> None:
    # 两个任务写入入口在更新前共用此检查，拒绝跨状态类型或跳过必要阶段。
    if not isinstance(source, TaskStatus) or not isinstance(target, TaskStatus):
        raise ContractError("任务状态必须使用 TaskStatus")
    if target not in _TASK_TRANSITIONS[source]:
        raise InvalidTransition(f"不允许任务迁移：{source.value} → {target.value}")
