"""V2-02 第一批：检查语义路径和核验要求，不从实现迁移表生成预期结果。"""

from __future__ import annotations

import pytest

from mo_harness.tasks.models import ContractError, InvocationStatus as I, StepStatus as S, TaskStatus as T
from mo_harness.tasks.state_machine import (
    InvalidTransition,
    TransitionCheck as C,
    invocation_transition_requirements as invocation_rule,
    step_transition_requirements as step_rule,
    task_transition_requirements as task_rule,
)


def test_wait_resume_and_restart_paths_require_boundary_and_continuation_checks():
    assert task_rule(T.QUEUED, T.RUNNING) == frozenset({
        C.SAFE_BOUNDARY, C.EXECUTION_OWNER_VALID, C.CONTINUATION_VERIFIED,
    })
    for waiting in (T.WAITING_APPROVAL, T.WAITING_CHILDREN):
        assert task_rule(T.RUNNING, waiting) == frozenset({C.SAFE_BOUNDARY, C.WAIT_REGISTERED})
    for source in (T.WAITING_APPROVAL, T.WAITING_CHILDREN, T.PAUSED, T.RECOVERING):
        assert task_rule(source, T.QUEUED) == frozenset({C.SAFE_BOUNDARY, C.CONTINUATION_VERIFIED})
    assert task_rule(T.QUEUED, T.PAUSED) == frozenset({C.SAFE_BOUNDARY})


def test_task_success_returns_unfulfilled_requirements_instead_of_completion_proof():
    required = task_rule(T.RUNNING, T.SUCCEEDED)
    assert isinstance(required, frozenset)
    assert required == frozenset({C.SAFE_BOUNDARY, C.ACCEPTANCE_PASSED})
    # 返回类型没有布尔“已通过”标记，也不接收客户端的通过参数。
    with pytest.raises(TypeError):
        task_rule(T.RUNNING, T.SUCCEEDED, acceptance_passed=True)


@pytest.mark.parametrize("rule,source,target", [
    (task_rule, T.SUCCEEDED, T.QUEUED), (task_rule, T.FAILED, T.QUEUED),
    (task_rule, T.CANCELLED, T.QUEUED),
    (invocation_rule, I.DENIED, I.RUNNING), (invocation_rule, I.CANCELLED, I.RUNNING),
    (invocation_rule, I.SUCCEEDED, I.RUNNING), (invocation_rule, I.FAILED, I.RUNNING),
    (step_rule, S.SUCCEEDED, S.RUNNING), (step_rule, S.FAILED, S.RUNNING),
    (step_rule, S.CANCELLED, S.RUNNING),
])
def test_terminal_records_cannot_be_revived(rule, source, target):
    with pytest.raises(InvalidTransition):
        rule(source, target)


@pytest.mark.parametrize("rule,source,target", [
    (task_rule, T.QUEUED, T.QUEUED), (task_rule, T.RUNNING, T.QUEUED),
    (task_rule, T.NEEDS_REVIEW, T.SUCCEEDED),
    (invocation_rule, I.PROPOSED, I.SUCCEEDED),
    (invocation_rule, I.AUTHORIZED, I.SUCCEEDED),
    (invocation_rule, I.UNKNOWN, I.RUNNING), (step_rule, S.PENDING, S.SUCCEEDED),
])
def test_retries_and_shortcuts_cannot_skip_execution_or_review(rule, source, target):
    with pytest.raises(InvalidTransition):
        rule(source, target)


@pytest.mark.parametrize("rule,source,target", [
    (task_rule, "queued", T.RUNNING), (task_rule, T.QUEUED, I.RUNNING),
    (invocation_rule, I.AUTHORIZED, "running"), (step_rule, T.RUNNING, S.SUCCEEDED),
])
def test_rule_entry_rejects_raw_strings_and_foreign_status_families(rule, source, target):
    with pytest.raises(ContractError):
        rule(source, target)


def test_authorization_is_rechecked_at_execution_and_revocation_is_recorded():
    assert invocation_rule(I.PROPOSED, I.AUTHORIZED) == frozenset({C.AUTHORIZATION_VALID})
    assert invocation_rule(I.AUTHORIZED, I.RUNNING) == frozenset({C.AUTHORIZATION_VALID})
    assert invocation_rule(I.AUTHORIZED, I.DENIED) == frozenset({C.DECISION_RECORDED})


@pytest.mark.parametrize("target", [I.SUCCEEDED, I.FAILED, I.CANCELLED])
def test_unknown_outcome_requires_reconciliation_before_a_confirmed_outcome(target):
    checks = invocation_rule(I.UNKNOWN, target)
    assert C.EXECUTION_RECONCILED in checks
    if target is I.CANCELLED:
        assert checks == frozenset({C.SAFE_BOUNDARY, C.CANCELLATION_VERIFIED, C.EXECUTION_RECONCILED})
    else:
        assert C.RESULT_PERSISTED in checks
        if target is I.FAILED:
            assert C.FAILURE_RECORDED in checks


def test_interrupting_a_running_call_cannot_masquerade_as_never_started():
    proposed = invocation_rule(I.PROPOSED, I.CANCELLED)
    running = invocation_rule(I.RUNNING, I.CANCELLED)
    assert proposed == frozenset({C.SAFE_BOUNDARY, C.CANCELLATION_VERIFIED})
    assert running == proposed | {C.EXECUTION_RECONCILED}
    assert invocation_rule(I.RUNNING, I.UNKNOWN) == frozenset()


def test_pre_execution_failure_still_needs_a_saved_known_failure():
    assert invocation_rule(I.PROPOSED, I.FAILED) == frozenset({C.RESULT_PERSISTED, C.FAILURE_RECORDED})
    assert task_rule(T.RUNNING, T.FAILED) == frozenset({C.SAFE_BOUNDARY, C.FAILURE_RECORDED})


def test_recovery_does_not_require_false_certainty_about_active_execution():
    assert task_rule(T.RUNNING, T.RECOVERING) == frozenset({C.RECOVERY_REQUIRED})
    assert task_rule(T.RECOVERING, T.NEEDS_REVIEW) == frozenset()


@pytest.mark.parametrize("target", [T.QUEUED, T.FAILED, T.CANCELLED])
def test_leaving_review_requires_an_explicit_resolution(target):
    checks = task_rule(T.NEEDS_REVIEW, target)
    assert {C.SAFE_BOUNDARY, C.REVIEW_RESOLVED} <= checks


def test_step_requires_dependency_checks_and_does_not_complete_the_parent_task():
    assert step_rule(S.PENDING, S.RUNNING) == frozenset({
        C.SAFE_BOUNDARY, C.EXECUTION_OWNER_VALID, C.CONTINUATION_VERIFIED,
    })
    assert step_rule(S.RUNNING, S.SUCCEEDED) == frozenset({C.SAFE_BOUNDARY, C.RESULT_PERSISTED})
    assert C.ACCEPTANCE_PASSED in task_rule(T.RUNNING, T.SUCCEEDED)
