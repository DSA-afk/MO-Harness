"""后台任务迁移的结构边界，实际领取与收尾由 Worker 用例覆盖。"""

import pytest

from mo_harness.tasks.models import ContractError, InvocationStatus, TaskStatus
from mo_harness.tasks.state_machine import InvalidTransition, validate_task_transition


@pytest.mark.parametrize("source,target", [
    (TaskStatus.SUCCEEDED, TaskStatus.QUEUED),
    (TaskStatus.FAILED, TaskStatus.QUEUED),
    (TaskStatus.CANCELLED, TaskStatus.QUEUED),
    (TaskStatus.RUNNING, TaskStatus.QUEUED),
    (TaskStatus.NEEDS_REVIEW, TaskStatus.SUCCEEDED),
])
def test_illegal_transition_cannot_revive_or_skip_review(source, target):
    with pytest.raises(InvalidTransition):
        validate_task_transition(source, target)


def test_equal_string_from_another_status_family_cannot_authorize_a_transition():
    # 不同 StrEnum 中的 running 值相等，单靠迁移表查找会放过跨类型输入。
    with pytest.raises(ContractError, match="必须使用 TaskStatus"):
        validate_task_transition(TaskStatus.QUEUED, InvocationStatus.RUNNING)
