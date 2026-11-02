"""Judge 的工具契约、参数传递、异常边界及受控 Jev 衔接。"""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from mo_harness.config import ConfigError
from mo_harness.extensions.jev import DecisionLog, JevClient, JevError, Verdict
from mo_harness.security.permissions import Permissions
from mo_harness.security.sandbox import Sandbox
from mo_harness.tools import judge
from mo_harness.tools.base import ToolContext


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    # 默认配置与日志只指向本次临时目录；禁止意外解析真实主机。
    for key in ("TYPESAFE_API_KEY", "CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ACCOUNT_ID"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("AGENTFORGE_HARNESS_CONFIG", str(tmp_path / "config"))
    monkeypatch.setenv("AGENTFORGE_WORKSPACE", str(tmp_path / "workspace"))
    monkeypatch.setenv("AGENTFORGE_JEV_LOG", str(tmp_path / "default-log.jsonl"))
    monkeypatch.setattr(
        asyncio.BaseEventLoop, "getaddrinfo",
        AsyncMock(side_effect=AssertionError("测试不允许真实 DNS")),
    )


@pytest.fixture
def ctx(tmp_path):
    return ToolContext(tmp_path, tmp_path / "scratch", Sandbox("off", []), output_cap=1)


@pytest.fixture
def arguments():
    return {
        "state": " \n待判断原文\n ",
        "questions": {"q": {"type": "noul", "instructions": "是否符合条件？"}},
    }


@pytest.fixture
def verdict():
    return Verdict(
        "0123456789ab",
        {
            "q": {"type": "noul", "noul": 0.8},
            "kind": {"type": "choice", "choice": "中文类别"},
            "grade": {"type": "score", "score": 1.6},
        },
        "fake-model", {}, 123,
    )


@pytest.fixture
def client(tmp_path, verdict):
    return SimpleNamespace(
        ask=AsyncMock(return_value=verdict),
        log=SimpleNamespace(path=tmp_path / "log.jsonl"),
    )


def run(tool, arguments, ctx):
    return asyncio.run(tool.run(arguments, ctx))


def test_tool_schema_keeps_machine_fields_and_required_parameters():
    tool = judge.Judge()
    assert tool.name == "Judge" and tool.read_only is False
    assert tool.input_schema == {
        "type": "object",
        "properties": {
            "state": {"type": "string", "description": "待判断的文本或数据"},
            "questions": {
                "type": "object",
                "description": "{name: {type: noul|choice|score, instructions, criteria}}",
            },
            "domain": {"type": "string", "description": "research、brain、trading 或 other"},
            "label": {"type": "string", "description": "判断对象，例如策略名称"},
        },
        "required": ["state", "questions"],
    }


@pytest.mark.parametrize("mode, expected", [
    ("default", "ask"), ("acceptEdits", "ask"),
    ("bypassPermissions", "allow"), ("plan", "deny"),
])
def test_permission_classification_is_kept_without_simulating_session(ctx, arguments, mode, expected):
    tool = judge.Judge()
    assert Permissions(mode, ctx.cwd).decide(tool.name, arguments, tool.read_only).verdict == expected


@pytest.mark.parametrize("questions, expected", [
    (None, "questions 必须是非空对象：{name: {type, instructions, criteria}}"),
    ({}, "questions 必须是非空对象：{name: {type, instructions, criteria}}"),
    ({"q": {"type": "essay", "instructions": "说明"}}, "问题 'q'：type 必须是 noul, choice, score 之一"),
    ({"q": {"type": "noul", "instructions": "判断"}}, None),
])
def test_refusal_checks_questions_without_awaiting_client(ctx, client, questions, expected):
    tool = judge.Judge(client)
    tool_input = {} if questions is None else {"questions": questions}
    assert tool.refusal(tool_input, ctx) == expected
    client.ask.assert_not_called()


def test_shallow_base_check_leaves_object_validation_to_refusal(ctx):
    tool = judge.Judge()
    invalid = {"state": "内容", "questions": 42}
    assert tool.check(invalid) is None
    assert tool.refusal(invalid, ctx) == "questions 必须是非空对象：{name: {type, instructions, criteria}}"


@pytest.mark.parametrize("optional, domain, label", [
    ({}, "other", ""),
    ({"domain": None, "label": None}, "other", ""),
    ({"domain": "", "label": ""}, "other", ""),
    ({"domain": 0, "label": False}, "other", ""),
    ({"domain": 123, "label": ["x"]}, "123", "['x']"),
    ({"domain": "research", "label": "x"}, "research", "x"),
])
def test_run_preserves_inputs_and_normalizes_only_optional_fields(ctx, client, arguments, optional, domain, label):
    tool = judge.Judge(client)
    result = run(tool, {**arguments, **optional}, ctx)
    client.ask.assert_awaited_once_with(
        arguments["state"], arguments["questions"],
        domain=domain, label=label, caller="harness:Judge",
    )
    call = client.ask.await_args
    assert call.args[0] is arguments["state"] and call.args[1] is arguments["questions"]
    assert not result.is_error and tool._client is client


def test_success_returns_exact_json_fields_indentation_and_unescaped_text_without_cap(ctx, client, arguments, verdict, monkeypatch):
    cap = Mock(side_effect=AssertionError("原版 Judge 直接返回 JSON"))
    monkeypatch.setattr(ctx, "cap", cap)
    result = run(judge.Judge(client), arguments, ctx)
    expected = {
        "decision_id": verdict.id,
        "decisions": {"q": True, "kind": "中文类别", "grade": 2},
        "answers": verdict.answers,
        "latency_ms": 123,
        "logged_to": str(client.log.path),
    }
    assert not result.is_error
    assert result.content == json.dumps(expected, ensure_ascii=False, indent=1)
    assert json.loads(result.content) == expected
    cap.assert_not_called()
    assert not ctx.scratch.exists()


def test_default_client_is_created_lazily_for_each_run(ctx, arguments, verdict, monkeypatch, tmp_path):
    clients = [SimpleNamespace(ask=AsyncMock(return_value=verdict), log=SimpleNamespace(path=tmp_path / str(i))) for i in range(2)]
    factory = Mock(side_effect=clients)
    monkeypatch.setattr(judge, "JevClient", factory)
    tool = judge.Judge()
    factory.assert_not_called()
    first, second = run(tool, arguments, ctx), run(tool, arguments, ctx)
    assert factory.call_count == 2 and tool._client is None
    assert all(client.ask.await_count == 1 for client in clients)
    assert json.loads(first.content)["logged_to"] != json.loads(second.content)["logged_to"]


def test_constructor_error_remains_outside_the_run_exception_handler(ctx, arguments, monkeypatch):
    error = ConfigError("受控构造失败")
    monkeypatch.setattr(judge, "JevClient", Mock(side_effect=error))
    with pytest.raises(ConfigError) as raised:
        run(judge.Judge(), arguments, ctx)
    assert raised.value is error


@pytest.mark.parametrize("error", [JevError("判断服务失败"), ConfigError("配置失败")])
def test_expected_client_errors_become_exact_tool_error(ctx, arguments, client, error):
    client.ask.side_effect = error
    result = run(judge.Judge(client), arguments, ctx)
    assert result.is_error
    assert result.content == f"Jev 未给出判断（{error}）。请在没有该意见的情况下继续决策。"
    assert client.ask.await_count == 1


@pytest.mark.parametrize("error", [OSError("日志失败"), ValueError("转换失败"), RuntimeError("执行失败")])
def test_other_exceptions_propagate_as_original_objects(ctx, arguments, client, error):
    client.ask.side_effect = error
    with pytest.raises(type(error)) as raised:
        run(judge.Judge(client), arguments, ctx)
    assert raised.value is error


def test_cancellation_reaches_pending_client_and_propagates(ctx, arguments, client):
    async def scenario():
        started, cancelled = asyncio.Event(), asyncio.Event()

        async def pending(*args, **kwargs):
            started.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        client.ask.side_effect = pending
        task = asyncio.create_task(judge.Judge(client).run(arguments, ctx))
        try:
            await started.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert task.cancelled() and cancelled.is_set()
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


def test_actual_jev_client_preserves_request_log_caller_and_returned_decision_id(ctx, arguments):
    requests = []
    answers = {"q": {"type": "noul", "noul": 0.9}}

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"answers": answers, "model": "fake-model"})

    log = DecisionLog(ctx.scratch / "decisions.jsonl")
    client = JevClient(api_key="fake-key", log=log, transport=httpx.MockTransport(handler), cloudflare=())
    result = run(judge.Judge(client), {**arguments, "domain": "research", "label": "样本"}, ctx)
    assert not result.is_error and len(requests) == 1
    assert json.loads(requests[0].content) == {
        "state": arguments["state"], "model": "jev-latest", "questions": arguments["questions"]
    }
    row, = log.records()
    body = json.loads(result.content)
    assert row["id"] == body["decision_id"]
    assert row["caller"] == "harness:Judge" and row["domain"] == "research" and row["label"] == "样本"
    assert body["answers"] == answers and body["decisions"] == {"q": True}
    assert body["logged_to"] == str(log.path)
