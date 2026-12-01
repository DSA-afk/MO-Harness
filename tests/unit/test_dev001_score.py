import json
from uuid import uuid4

import pytest

from mo_harness.config import ModelSpec
from mo_harness.evaluation import dev001_score
from mo_harness.providers.client import ScriptedProvider, chunks_for


ANSWER = "stdout 输出 JSON，退出码 0。归属不符先拒绝。错误写 stderr，退出码 1。查询只读。"


@pytest.fixture
def trial():
    ids = {key: uuid4().hex for key in ("run_id", "trial_id", "task_id", "session_id")}
    protocol = {**ids, "case_id": "DEV-001", "case_version": 2,
                "source_revision": "f4b38f788691c06bb13b4d64462ec0e33ea8997c",
                "tools_allowed": ["Read", "Glob", "Grep"],
                "limits": {"max_requests": 2, "token_limit": 3_000_000, "timeout": 60}}
    outcome = {"execution": {"task_id": ids["task_id"], "task_status": "paused", "worker_returncode": 0},
               "answer_present": True, "input_unchanged": True, "runtime_unchanged": True}
    report = {"tasks": [{"task_id": ids["task_id"], "session_id": ids["session_id"]}],
              "tools": {"calls": [{"tool_name": "Read", "status": "succeeded"}]},
              "execution_ledgers": [{"task_id": ids["task_id"], "uncertain": 0,
                                     "requests_used": 2, "tokens_charged_including_reservations": 1800}]}
    judge = ModelSpec("judge", "http://127.0.0.1:1/v1", "FIXTURE_KEY",
                      extra_body={"max_tokens": 20000, "n": 4, "tools": [{"bad": True}], "stream": False})
    return dict(answer=ANSWER, protocol=protocol, report=report, outcome=outcome, judge=judge)


def verdict():
    return {"items": [
        {"id": "success_output", "score": 1, "reason": "输出正确。", "evidence": ["stdout 输出 JSON"]},
        {"id": "ownership", "score": 1, "reason": "归属正确。", "evidence": ["归属不符先拒绝"]},
        {"id": "failure_output", "score": 1, "reason": "失败输出正确。", "evidence": ["错误写 stderr"]},
        {"id": "side_effects", "score": 1, "reason": "副作用说明正确。", "evidence": ["查询只读"]},
    ]}


@pytest.mark.parametrize("last_score", [0, 1])
def test_score_uses_separate_single_toolless_request_and_validated_totals(trial, last_score):
    decision = verdict()
    decision["items"][-1]["score"] = last_score
    provider = ScriptedProvider([chunks_for("\n " + json.dumps(decision) + " \n")])
    result = dev001_score.score_trial(**trial, provider=provider)

    assert result["status"] == "scored"
    assert (result["earned"], result["possible"], result["passed"]) == (3 + last_score, 4, bool(last_score))
    assert result["usage"]["total_tokens"] == 110
    assert result["trial_id"] == trial["protocol"]["trial_id"]
    assert len(provider.requests) == result["usage"]["requests"] == 1
    request = provider.requests[0]
    assert request["stream"] is True
    assert "tools" not in request and "n" not in request
    assert request["max_tokens"] == dev001_score.judge_configuration(trial["judge"])["output_token_limit"]


@pytest.mark.parametrize("failure", ["duplicate", "fake_quote", "truncated"])
def test_invalid_judge_results_stay_ungraded(trial, failure):
    decision = verdict()
    if failure == "duplicate":
        decision["items"][-1] = decision["items"][0]
    if failure == "fake_quote":
        decision["items"][-1]["evidence"] = ["答卷并未出现的引用"]
    chunks = chunks_for(json.dumps(decision))
    if failure == "truncated":
        chunks[-2]["choices"][0]["finish_reason"] = "length"
    provider = ScriptedProvider([chunks])

    result = dev001_score.score_trial(**trial, provider=provider)

    assert result["status"] == "needs_review" and result["error_code"] == "judge_invalid_result"
    assert result["earned"] is None and result["passed"] is None


def test_v3_skill_use_reaches_the_judge(trial):
    trial["protocol"].update(case_version=3, tools_allowed=["Read", "Glob", "Grep", "Skill"],
                             skills_allowed=["reason-audit"])
    trial["report"]["tools"]["calls"].append({"tool_name": "Skill", "status": "succeeded"})
    provider = ScriptedProvider([chunks_for(json.dumps(verdict()))])

    result = dev001_score.score_trial(**trial, provider=provider)

    assert (result["status"], result["earned"], result["passed"]) == ("scored", 4, True)
    assert len(provider.requests) == 1


@pytest.mark.parametrize(("case_version", "tool_name"), [(2, "Skill"), (3, "Write")])
def test_out_of_scope_tool_skips_the_judge(trial, case_version, tool_name):
    if case_version == 3:
        trial["protocol"].update(case_version=3, tools_allowed=["Read", "Glob", "Grep", "Skill"],
                                 skills_allowed=["reason-audit"])
    trial["report"]["tools"]["calls"].append({"tool_name": tool_name, "status": "denied"})
    provider = ScriptedProvider([])

    result = dev001_score.score_trial(**trial, provider=provider)

    assert (result["status"], result["error_code"], result["passed"]) == ("skipped", "permission_violation", False)
    assert not provider.requests


def test_scores_respect_judge_budget_even_when_provider_usage_disagrees(trial):
    response = chunks_for(json.dumps(verdict()), usage={"prompt_tokens": 40_000, "completion_tokens": 100,
                                                        "total_tokens": 100})
    provider = ScriptedProvider([response])

    result = dev001_score.score_trial(**trial, provider=provider)

    assert (result["status"], result["error_code"], result["earned"]) == ("needs_review", "judge_budget_exceeded", None)
    assert result["usage"]["total_tokens"] == 40_100 and len(provider.requests) == 1


def test_answer_larger_than_judge_input_budget_never_enters_provider(trial):
    trial["answer"] = "大" * 40_000
    provider = ScriptedProvider([])

    result = dev001_score.score_trial(**trial, provider=provider)

    assert (result["status"], result["error_code"]) == ("needs_review", "judge_input_limit")
    assert not provider.requests
