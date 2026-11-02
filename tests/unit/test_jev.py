"""Jev 独立模块：冻结客户端场景及受控边界，不包含 Session 集成。"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from mo_harness.extensions import jev
from mo_harness.extensions.jev import DecisionLog, JevClient, JevError, check_questions, report


@pytest.fixture(autouse=True)
def isolated_environment(tmp_path, monkeypatch):
    # 不读取主机密钥、不访问真实服务，所有默认日志和配置均限定在本次 basetemp。
    for key in (jev.KEY_ENV, jev.CF_TOKEN_ENV, jev.CF_ACCOUNT_ENV):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("AGENTFORGE_HARNESS_CONFIG", str(tmp_path / "config"))
    monkeypatch.setenv("AGENTFORGE_WORKSPACE", str(tmp_path / "workspace"))
    monkeypatch.setenv("AGENTFORGE_JEV_LOG", str(tmp_path / "default-log" / "decisions.jsonl"))
    monkeypatch.setattr(
        asyncio.BaseEventLoop,
        "getaddrinfo",
        AsyncMock(side_effect=AssertionError("测试不允许真实 DNS")),
    )

QUESTIONS = {
    "is_setup": {"type": "noul", "instructions": "Is a liquidity sweep described?"},
    "kind": {
        "type": "choice",
        "instructions": "What is the note about?",
        "criteria": {"trading": "markets", "infra": "servers"},
    },
    "grade": {"type": "score", "instructions": "Quality", "criteria": ["poor", "fair", "good"]},
}
ANSWERS = {
    "is_setup": {"type": "noul", "noul": 0.9},
    "kind": {
        "type": "choice",
        "choice": "trading",
        "probabilities": {"trading": 0.8, "infra": 0.2},
        "confidence": 0.7,
    },
    "grade": {"type": "score", "score": 1.6, "probabilities": {}, "confidence": 0.5},
}


def make_client(tmp_path, responses, seen=None, cloudflare=()):
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        status, body = queue.pop(0)
        return httpx.Response(status, json=body)

    log = DecisionLog(tmp_path / "jev" / "decisions.jsonl")
    client = JevClient(
        api_key="k-test", log=log, transport=httpx.MockTransport(handler), cloudflare=cloudflare
    )
    return client, log


def ok(answers=ANSWERS):
    usage = {"input_tokens": 300, "output_tokens": 40}
    return (200, {"model": "jev-1.13.0", "answers": answers, "usage": usage})


def test_a_call_sends_the_documented_body_and_logs_the_decision(tmp_path):
    seen = []
    client, log = make_client(tmp_path, [ok()], seen)
    verdict = asyncio.run(client.ask("swept the Asia low", QUESTIONS, domain="trading", label="x"))
    body = json.loads(seen[0].content)
    assert seen[0].url == jev.API_URL and seen[0].headers["authorization"] == "Bearer k-test"
    assert body == {"state": "swept the Asia low", "model": "jev-latest", "questions": QUESTIONS}
    assert verdict.decisions() == {"is_setup": True, "kind": "trading", "grade": 2}
    (row,) = log.records()
    assert (row["kind"], row["id"], row["domain"], row["label"]) == (
        "decision",
        verdict.id,
        "trading",
        "x",
    )
    assert row["state_preview"] == "swept the Asia low" and len(row["state_sha256"]) == 64
    assert "k-test" not in log.path.read_text()


def test_outcomes_give_a_hit_rate_and_a_brier_score(tmp_path):
    miss = {"is_setup": {"type": "noul", "noul": 0.8}}
    client, log = make_client(tmp_path, [ok(), ok(miss)])
    first = asyncio.run(client.ask("a", QUESTIONS, domain="trading", label="sweep"))
    only_noul = {"is_setup": QUESTIONS["is_setup"]}
    second = asyncio.run(client.ask("b", only_noul, domain="trading", label="sweep"))
    log.outcome(first.id, "is_setup", True)
    log.outcome(first.id, "kind", "infra")
    log.outcome(first.id, "grade", 2)
    log.outcome(second.id, "is_setup", "false", note="no sweep on the chart")
    data = report(log)
    assert (data["calls"], data["questions_asked"], data["questions_with_outcome"]) == (2, 4, 4)
    group = data["groups"]["trading/sweep"]
    assert (group["judged"], group["hits"], group["hit_rate"]) == (4, 2, 0.5)
    assert group["brier"] == pytest.approx((0.1**2 + 0.8**2) / 2, abs=1e-4)
    assert "50.0%" in jev.format_report(data)


def test_a_later_outcome_for_the_same_question_replaces_the_earlier_one(tmp_path):
    client, log = make_client(tmp_path, [ok()])
    verdict = asyncio.run(client.ask("a", QUESTIONS))
    log.outcome(verdict.id, "is_setup", False)
    log.outcome(verdict.id, "is_setup", True)
    assert report(log)["groups"]["all"] == {"judged": 1, "hits": 1, "hit_rate": 1.0, "brier": 0.01}


def test_an_outcome_for_an_unknown_decision_or_question_is_refused(tmp_path):
    client, log = make_client(tmp_path, [ok()])
    verdict = asyncio.run(client.ask("a", QUESTIONS))
    with pytest.raises(JevError, match="不存在 id 为"):
        log.outcome("nope", "is_setup", True)
    with pytest.raises(JevError, match="没有问题"):
        log.outcome(verdict.id, "typo", True)


def test_overload_is_retried_and_a_hard_failure_is_logged_not_hidden(tmp_path, monkeypatch):
    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(jev.asyncio, "sleep", no_sleep)
    client, log = make_client(tmp_path, [(529, {}), ok(), (401, {"detail": "bad key"})])
    assert asyncio.run(client.ask("a", QUESTIONS)).model == "jev-1.13.0"
    with pytest.raises(JevError, match="HTTP 401"):
        asyncio.run(client.ask("a", QUESTIONS, domain="brain"))
    kinds = [r["kind"] for r in log.records()]
    assert kinds == ["decision", "failure"]
    assert report(log)["failures"] == 1


@pytest.mark.parametrize(
    "questions",
    [
        {},
        {"q": {"type": "essay", "instructions": "x"}},
        {"q": {"type": "noul"}},
        {"q": {"type": "choice", "instructions": "x", "criteria": ["a", "b"]}},
        {"q": {"type": "score", "instructions": "x", "criteria": ["only one"]}},
    ],
)
def test_malformed_questions_never_reach_the_api(questions):
    assert check_questions(questions)




CHOICE_ONLY = {"kind": QUESTIONS["kind"]}
CF = ("acct-1", "cf-test")


def clef_ok():
    result = {"model": "clef", "answers": {"kind": ANSWERS["kind"]}, "usage": {"input_tokens": 200}}
    return (200, {"success": True, "result": result, "errors": []})


def test_choice_only_calls_go_to_clef_when_cloudflare_is_set(tmp_path):
    seen = []
    client, log = make_client(tmp_path, [clef_ok()], seen, cloudflare=CF)
    verdict = asyncio.run(client.ask("a", CHOICE_ONLY, domain="brain"))
    assert str(seen[0].url) == jev.CLEF_URL.format(account="acct-1", model="clef")
    assert seen[0].headers["authorization"] == "Bearer cf-test"
    assert json.loads(seen[0].content)["model"] == "clef"
    assert verdict.model == "clef" and verdict.decisions() == {"kind": "trading"}
    assert [r["kind"] for r in log.records()] == ["decision"]


def test_mixed_questions_stay_on_jev_even_with_cloudflare(tmp_path):
    seen = []
    client, _ = make_client(tmp_path, [ok()], seen, cloudflare=CF)
    asyncio.run(client.ask("a", QUESTIONS))
    assert seen[0].url == jev.API_URL


def test_choice_only_without_cloudflare_uses_jev(tmp_path):
    seen = []
    client, _ = make_client(tmp_path, [ok({"kind": ANSWERS["kind"]})], seen)
    asyncio.run(client.ask("a", CHOICE_ONLY))
    assert seen[0].url == jev.API_URL


def test_a_failed_clef_call_is_logged_and_retried_on_jev(tmp_path):
    seen = []
    client, log = make_client(
        tmp_path, [(401, {"success": False}), ok({"kind": ANSWERS["kind"]})], seen, CF
    )
    verdict = asyncio.run(client.ask("a", CHOICE_ONLY))
    assert seen[1].url == jev.API_URL and json.loads(seen[1].content)["model"] == jev.DEFAULT_MODEL
    assert verdict.model == "jev-1.13.0"
    kinds = [r["kind"] for r in log.records()]
    assert kinds == ["failure", "decision"] and "已改用 Jev 重试" in log.records()[0]["error"]


def test_an_explicit_clef_model_does_not_fall_back(tmp_path):
    client, log = make_client(tmp_path, [(401, {"success": False})], cloudflare=CF)
    with pytest.raises(JevError, match="Clef 请求失败"):
        asyncio.run(client.ask("a", CHOICE_ONLY, model="clef"))
    assert [r["kind"] for r in log.records()] == ["failure"]


@pytest.mark.parametrize(
    "kind, count, valid",
    [
        ("choice", 1, False), ("choice", 2, True),
        ("choice", 255, True), ("choice", 256, False),
        ("score", 1, False), ("score", 2, True),
        ("score", 10, True), ("score", 11, False),
    ],
)
def test_criteria_size_boundaries_keep_exact_original_limits(kind, count, valid):
    criteria = {str(i): str(i) for i in range(count)} if kind == "choice" else list(range(count))
    error = check_questions({"q": {"type": kind, "instructions": "判断", "criteria": criteria}})
    assert (error is None) is valid
    if not valid:
        expected = (
            "问题 'q'：choice 需要 criteria = {option: description}，包含 2 至 255 项"
            if kind == "choice"
            else "问题 'q'：score 需要 criteria = [等级说明]，包含 2 至 10 项"
        )
        assert error == expected


def test_question_checks_keep_truthiness_and_do_not_add_nested_string_validation():
    assert check_questions({"q": {
        "type": "choice", "instructions": 1, "criteria": {"a": None, "b": 3}
    }}) is None
    assert check_questions({"q": {"type": "noul", "instructions": " ", "criteria": 3}}) is None


@pytest.mark.parametrize(
    "answer, expected",
    [
        ({"type": "noul", "noul": 0.499}, False),
        ({"type": "noul", "noul": 0.5}, True),
        ({"type": "score", "score": 1.5}, 2),
        ({"type": "score", "score": 2.5}, 2),
    ],
)
def test_decision_threshold_and_python_rounding_are_preserved(answer, expected):
    assert jev.decision_of(answer) == expected


@pytest.mark.parametrize(
    "state, questions, error",
    [
        ("", QUESTIONS, "state 为空：Jev 需要待判断的内容"),
        (None, QUESTIONS, "state 为空：Jev 需要待判断的内容"),
        ([], QUESTIONS, "state 为空：Jev 需要待判断的内容"),
        ({}, QUESTIONS, "state 为空：Jev 需要待判断的内容"),
        ("有效内容", {}, "questions 必须是非空对象：{name: {type, instructions, criteria}}"),
    ],
)
def test_validation_fails_before_network_or_failure_logging(tmp_path, state, questions, error):
    seen = []
    client, log = make_client(tmp_path, [], seen)
    with pytest.raises(JevError) as raised:
        asyncio.run(client.ask(state, questions))
    assert str(raised.value) == error
    assert seen == [] and not log.path.exists()


@pytest.mark.parametrize("explicit, env, expected", [
    ("explicit", "env", "explicit"), (None, "env", "env"), (None, None, "file")
])
def test_api_key_priority_uses_actual_isolated_secrets_file(tmp_path, monkeypatch, explicit, env, expected):
    folder = tmp_path / "config"
    folder.mkdir()
    (folder / "secrets.env").write_text("TYPESAFE_API_KEY=file\n", encoding="utf-8")
    if env is not None:
        monkeypatch.setenv(jev.KEY_ENV, env)
    assert JevClient(api_key=explicit)._api_key() == expected


def test_missing_key_propagates_config_error_without_logging_or_request(tmp_path):
    seen = []

    def handler(request):
        seen.append(request)
        raise AssertionError("缺少密钥不应请求")

    log = DecisionLog(tmp_path / "log.jsonl")
    client = JevClient(log=log, transport=httpx.MockTransport(handler), cloudflare=())
    with pytest.raises(jev.ConfigError) as raised:
        asyncio.run(client.ask("内容", QUESTIONS))
    assert str(raised.value) == "缺少 Jev 密钥：请在环境变量或 secrets.env 中设置 TYPESAFE_API_KEY"
    assert seen == [] and not log.path.exists()


def test_cloudflare_environment_priority_and_positive_negative_cache(tmp_path, monkeypatch):
    folder = tmp_path / "config"
    folder.mkdir()
    file = folder / "secrets.env"
    file.write_text("CLOUDFLARE_API_TOKEN=file-token\nCLOUDFLARE_ACCOUNT_ID=file-account\n", encoding="utf-8")
    monkeypatch.setenv(jev.CF_TOKEN_ENV, "env-token")
    client = JevClient()
    assert client._cloudflare() == ("file-account", "env-token")
    monkeypatch.setenv(jev.CF_TOKEN_ENV, "changed")
    assert client._cloudflare() == ("file-account", "env-token")

    file.write_text("", encoding="utf-8")
    empty = JevClient()
    assert empty._cloudflare() is None and empty._cf == ()
    monkeypatch.setenv(jev.CF_ACCOUNT_ENV, "new-account")
    assert empty._cloudflare() is None


def test_log_path_override_existing_workspace_then_home_fallback(tmp_path, monkeypatch):
    from pathlib import Path

    assert jev.log_path() == tmp_path / "default-log" / "decisions.jsonl"
    monkeypatch.delenv("AGENTFORGE_JEV_LOG")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    assert jev.log_path() == workspace / "data" / "jev" / "decisions.jsonl"
    monkeypatch.setenv("AGENTFORGE_WORKSPACE", str(tmp_path / "missing-workspace"))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "test-home"))
    assert jev.log_path() == tmp_path / "test-home" / ".local/share/agentforge-harness/jev/decisions.jsonl"


def test_metadata_state_hash_preview_and_append_only_outcome(tmp_path, monkeypatch):
    monkeypatch.setattr(jev, "time", SimpleNamespace(monotonic=Mock(side_effect=[10.0, 10.25])))
    monkeypatch.setattr(jev, "uuid", SimpleNamespace(uuid4=lambda: SimpleNamespace(hex="a" * 32)))
    state = {"note": "中文" * 240}
    client, log = make_client(tmp_path, [(200, {"answers": ANSWERS, "model": "", "usage": None})])
    verdict = asyncio.run(client.ask(state, QUESTIONS, domain="research", label="标签", caller="测试调用方"))
    text = json.dumps(state, ensure_ascii=False)
    row, = log.records()
    assert row["id"] == verdict.id == "a" * 12
    assert verdict.model == jev.DEFAULT_MODEL and verdict.usage == {} and verdict.latency_ms == 250
    assert row["state_sha256"] == hashlib.sha256(text.encode("utf-8")).hexdigest()
    assert row["state_preview"] == text[:400]
    assert row["questions"] == QUESTIONS and row["answers"] == ANSWERS
    assert row["caller"] == "测试调用方" and row["label"] == "标签"
    before = log.path.read_bytes()
    log.outcome(verdict.id, "is_setup", True, "实际结果")
    assert log.path.read_bytes().startswith(before)
    assert log.records()[-1]["note"] == "实际结果"


def test_failure_truncation_missing_log_and_malformed_json_lines(tmp_path):
    log = DecisionLog(tmp_path / "nested" / "log.jsonl")
    assert log.records() == []
    log.failure("错" * 501, "other", "x", "caller")
    with log.path.open("a", encoding="utf-8") as handle:
        handle.write('{"partial":\n')
    log.failure("第二条", "other", "y", "caller")
    rows = log.records()
    assert [row["error"] for row in rows] == ["错" * 500, "第二条"]


@pytest.mark.parametrize("mode", ["success", "failure"])
def test_log_io_error_propagates_without_hiding_or_recovering(tmp_path, monkeypatch, mode):
    client, log = make_client(tmp_path, [ok() if mode == "success" else (401, {})])
    error = PermissionError("受控日志写入失败")
    monkeypatch.setattr(log, "_append", Mock(side_effect=error))
    with pytest.raises(PermissionError) as raised:
        asyncio.run(client.ask("内容", QUESTIONS))
    assert raised.value is error


@pytest.mark.parametrize("kind", ["status", "transport"])
def test_retries_are_three_total_attempts_with_half_and_one_second_backoff(tmp_path, monkeypatch, kind):
    seen = []
    sleep = AsyncMock()
    monkeypatch.setattr(jev.asyncio, "sleep", sleep)

    def handler(request):
        seen.append(request)
        if len(seen) < 3:
            if kind == "transport":
                raise httpx.ConnectError("受控连接失败", request=request)
            return httpx.Response(429, json={})
        return httpx.Response(200, json={"answers": ANSWERS})

    log = DecisionLog(tmp_path / "log.jsonl")
    client = JevClient(api_key="fake", log=log, transport=httpx.MockTransport(handler), cloudflare=())
    verdict = asyncio.run(client.ask("内容", QUESTIONS))
    assert verdict.answers == ANSWERS and len(seen) == 3
    assert [call.args for call in sleep.await_args_list] == [(0.5,), (1.0,)]
    assert [row["kind"] for row in log.records()] == ["decision"]


@pytest.mark.parametrize("status", [401, 500])
def test_non_retry_status_stops_immediately_and_records_failure(tmp_path, monkeypatch, status):
    sleep = AsyncMock()
    monkeypatch.setattr(jev.asyncio, "sleep", sleep)
    seen = []
    client, log = make_client(tmp_path, [(status, {"error": "受控拒绝"})], seen)
    with pytest.raises(JevError, match=f"HTTP {status}"):
        asyncio.run(client.ask("内容", QUESTIONS))
    assert len(seen) == 1
    sleep.assert_not_awaited()
    assert [row["kind"] for row in log.records()] == ["failure"]


def test_zero_attempts_keeps_original_empty_last_error(tmp_path):
    client, log = make_client(tmp_path, [], [])
    client._retries = 0
    with pytest.raises(JevError) as raised:
        asyncio.run(client.ask("内容", QUESTIONS))
    assert str(raised.value) == "Jev 请求失败："
    assert log.records()[0]["error"] == "Jev 请求失败："


@pytest.mark.parametrize("kind", ["json", "key", "type"])
def test_unreadable_success_response_is_not_retried(tmp_path, monkeypatch, kind):
    sleep = AsyncMock()
    monkeypatch.setattr(jev.asyncio, "sleep", sleep)
    seen = []

    def handler(request):
        seen.append(request)
        if kind == "json":
            return httpx.Response(200, text="invalid json")
        return httpx.Response(200, json={} if kind == "key" else [])

    log = DecisionLog(tmp_path / "log.jsonl")
    client = JevClient(api_key="fake", log=log, transport=httpx.MockTransport(handler), cloudflare=())
    with pytest.raises(JevError, match="无法读取 Jev 的回答"):
        asyncio.run(client.ask("内容", QUESTIONS))
    assert len(seen) == 1 and [row["kind"] for row in log.records()] == ["failure"]
    sleep.assert_not_awaited()


def test_failed_auto_clef_then_failed_jev_records_two_failures(tmp_path):
    seen = []
    client, log = make_client(tmp_path, [(401, {}), (401, {})], seen, CF)
    with pytest.raises(JevError, match="Jev 请求失败"):
        asyncio.run(client.ask("内容", CHOICE_ONLY))
    assert [str(request.url) for request in seen] == [
        jev.CLEF_URL.format(account=CF[0], model=jev.CLEF_DEFAULT), jev.API_URL
    ]
    assert [row["kind"] for row in log.records()] == ["failure", "failure"]
    assert "已改用 Jev 重试" in log.records()[0]["error"]


def test_explicit_clef_without_credentials_fails_before_request(tmp_path):
    seen = []
    client, log = make_client(tmp_path, [], seen)
    with pytest.raises(JevError) as raised:
        asyncio.run(client.ask("内容", CHOICE_ONLY, model="clef"))
    assert str(raised.value) == "缺少 Clef 凭据：请设置 CLOUDFLARE_API_TOKEN 和 CLOUDFLARE_ACCOUNT_ID"
    assert seen == [] and [row["kind"] for row in log.records()] == ["failure"]


@pytest.mark.parametrize("frontier", ["request", "backoff"])
def test_cancellation_propagates_without_failure_log_or_next_attempt(tmp_path, monkeypatch, frontier):
    async def scenario():
        started, cancelled = asyncio.Event(), asyncio.Event()
        seen = []

        async def pending():
            started.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        async def handler(request):
            seen.append(request)
            if frontier == "request":
                await pending()
            return httpx.Response(429, json={})

        async def pause(seconds):
            assert seconds == 0.5
            await pending()

        if frontier == "backoff":
            monkeypatch.setattr(jev.asyncio, "sleep", pause)
        log = DecisionLog(tmp_path / "log.jsonl")
        client = JevClient(api_key="fake", log=log, transport=httpx.MockTransport(handler), cloudflare=())
        task = asyncio.create_task(client.ask("内容", QUESTIONS))
        try:
            await started.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert task.cancelled() and cancelled.is_set() and len(seen) == 1
            assert not log.path.exists()
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


def test_no_outcomes_report_keeps_fields_and_chinese_explanation(tmp_path):
    client, log = make_client(tmp_path, [ok()])
    asyncio.run(client.ask("内容", QUESTIONS))
    data = report(log)
    assert data == {
        "log": str(log.path), "calls": 1, "failures": 0,
        "questions_asked": 3, "questions_with_outcome": 0, "groups": {}
    }
    rendered = jev.format_report(data)
    assert "尚未记录真实结果，暂时无法计算命中率。" in rendered
    assert "agentforge-jev outcome DECISION_ID QUESTION TRUTH" in rendered


def test_main_ask_reads_question_file_and_stdin_and_returns_json(tmp_path, monkeypatch, capsys):
    client, log = make_client(tmp_path, [ok()])
    monkeypatch.setattr(jev, "JevClient", lambda: client)
    monkeypatch.setattr(jev.sys, "stdin", io.StringIO("输入文本"))
    file = tmp_path / "questions.json"
    file.write_text(json.dumps(QUESTIONS), encoding="utf-8")
    code = jev.main([
        "ask", "--questions", "@" + str(file), "--domain", "research", "--label", "x"
    ])
    output = capsys.readouterr()
    result = json.loads(output.out)
    assert code == 0 and output.err == ""
    assert set(result) == {"id", "decisions", "answers", "latency_ms"}
    assert result["decisions"] == {"is_setup": True, "kind": "trading", "grade": 2}
    row, = log.records()
    assert row["id"] == result["id"] and row["state_preview"] == "输入文本"
    assert row["caller"] == "agentforge-jev" and row["domain"] == "research"


def test_main_outcome_and_json_report_use_append_only_default_log(capsys):
    log = DecisionLog()
    verdict = jev.Verdict("decision-id", ANSWERS, "fake-model", {}, 1)
    log.decision(verdict, "状态", QUESTIONS, "research", "label", "test")
    before = log.path.read_bytes()
    assert jev.main(["outcome", verdict.id, "is_setup", "false", "--note", "实际结果"]) == 0
    assert log.path.read_bytes().startswith(before)
    assert log.records()[-1]["truth"] is False
    assert "已记录：decision-id is_setup = false" in capsys.readouterr().out
    assert jev.main(["report", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["groups"]["all"] == {"judged": 1, "hits": 0, "hit_rate": 0.0, "brier": 0.81}


def test_main_help_and_invalid_json_do_not_request_or_create_log(tmp_path, capsys):
    with pytest.raises(SystemExit) as raised:
        jev.main(["--help"])
    assert raised.value.code == 0 and "向 Jev 提问" in capsys.readouterr().out
    assert jev.main(["ask", "--questions", "invalid-json", "--state", "内容"]) == 1
    assert capsys.readouterr().err.startswith("agentforge-jev: ")
    assert not (tmp_path / "default-log" / "decisions.jsonl").exists()
