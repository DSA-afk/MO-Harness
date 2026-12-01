"""V2-06 按实际发送、流边界、历史恢复和后台工具事实验收。"""
import asyncio
import json

import httpx
import pytest

from mo_harness.config import CONTEXT_WINDOW, ModelSpec, Settings
from mo_harness.core import events
from mo_harness.core.messages import Message, tool_use_block, tool_result_block
from mo_harness.providers import request_policy as policy
from mo_harness.providers.client import OpenAICompatProvider, ProviderError, ScriptedProvider, chunks_for
from mo_harness.runtime.loop import Session
from mo_harness.storage.transcript import load_messages
from mo_harness.tasks import worker
from tests.v2.test_background_worker import WriteThenAnswer, prepared


def make_session(tmp_path, provider, window=12000, soft=9000, **extra):
    return Session(tmp_path, ModelSpec("test", "https://test.invalid", "DUMMY",
                                      context_window=window, soft_budget=soft), provider,
                   settings=Settings(mcp_enabled=False), tools={}, skills={}, commands={},
                   agents={}, hook_settings=[], system_prompt="保留本规则",
                   sessions_dir=tmp_path / "sessions", **extra)


def model_rows(path):
    return [r for line in path.read_text(encoding="utf-8").splitlines()
            if (r := json.loads(line)).get("subtype") == "model_request"]


def test_retry_after_completed_write_uses_separate_ledger_entries(prepared, monkeypatch, tmp_path):
    database, _, registered, _, args = prepared()
    base = WriteThenAnswer()

    class BusyOnce:
        requests = 0

        async def stream(self, *params):
            self.requests += 1
            if self.requests == 2:
                raise ProviderError("限流", 429, retry_after="0")
            async for chunk in base.stream(*params):
                yield chunk

    provider = BusyOnce()
    monkeypatch.setattr(worker, "OpenAICompatProvider", lambda _: provider)
    assert asyncio.run(worker.run_one(database, args))["reason"] == "done"
    with database.read() as db:
        assert tuple(db.execute("SELECT requests_used,tokens_charged FROM background_runs").fetchone()) == (
            3, CONTEXT_WINDOW + 50)
        assert db.execute("SELECT count(*) FROM tool_invocations WHERE tool_name='Write'").fetchone()[0] == 1
    from pathlib import Path
    rows = model_rows(Path(registered.transcript_path))
    assert [r["attempt"] for r in rows] == [1, 1, 2]
    assert len({r["attempt_id"] for r in rows}) == 3 and rows[1]["http_status"] == 429
    assert rows[2]["cached_tokens"] is None and rows[2]["estimate_error"] is not None


@pytest.mark.parametrize("status", ["partial", "auth", "long_retry"])
def test_http_failure_preserves_partial_and_never_dispatches_tool(tmp_path, monkeypatch, status):
    requests = []
    def respond(req):
        requests.append(req)
        if status == "auth":
            return httpx.Response(401)
        if status == "long_retry":
            return httpx.Response(429, headers={"Retry-After": "120"})
        chunk = {"choices": [{"delta": {"content": "已收到文字", "tool_calls": [{
            "id": "unconfirmed", "function": {"name": "Write", "arguments": "{}"}}]}}]}
        # 没有 finish_reason 和 [DONE]，即使 JSON 参数完整也不能执行。
        return httpx.Response(200, text="data: " + json.dumps(chunk) + "\n\n")
    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(respond), **kw))
    session = make_session(tmp_path, OpenAICompatProvider({"DUMMY": "fixture"}))
    displayed = []
    session.bus.subscribe(displayed.append)
    ended = asyncio.run(session.send("开始"))
    rows = model_rows(session.transcript.path)
    assert ended.reason == "error" and len(requests) == len(rows) == 1
    assert not any(m.tool_uses() for m in session.messages)
    if status == "partial":
        assert session.messages[-1].text() == "已收到文字"
        assert rows[0]["stream_stage"] == "tool_fragments" and "未执行" in ended.text
        assert [e.text for e in displayed if isinstance(e, events.TextDelta)] == ["已收到文字"]
        assert not any(isinstance(e, events.ToolStarted) for e in displayed)
        assert any(isinstance(e, events.Notice) and "已保留部分" in e.text for e in displayed)


def test_preflight_compacts_older_history_and_resumes_without_recutting(tmp_path):
    provider = ScriptedProvider([chunks_for("旧内容摘要"), chunks_for("最终回复")])
    session = make_session(tmp_path, provider, window=10000, soft=2700)
    session._add(Message("user", "旧输入" + "a" * 2900))
    session._add(Message("assistant", [tool_use_block("Read", {}, "confirmed")]))
    session._add(Message("user", [tool_result_block("confirmed", "已保存结果")]))
    assert asyncio.run(session.send("最新目标不能遗失")).reason == "done"
    rows = [json.loads(line) for line in session.transcript.path.read_text(encoding="utf-8").splitlines()]
    mark, = [r for r in rows if r.get("isCompactSummary")]
    assert mark["summary_version"] == 1 and len(mark["input_sha256"]) == 64 and mark["preservedMessages"] == 1
    assert len(provider.requests) == 2 and session.meter.compactions == 1
    assert load_messages(session.transcript.path) == session.messages
    compact_message = session.messages[0]
    session.transcript.append(compact_message, isCompactSummary=True, summary_version=1, preservedMessages=1,
                              input_sha256=mark["input_sha256"], source_message_ref=mark["source_message_ref"])
    assert load_messages(session.transcript.path) == session.messages  # 同一摘要边界不再裁剪最新对话。
    assert "最新目标不能遗失" in provider.requests[-1]["messages"][-1]["content"]
    assert sum(m.get("role") == "tool" for m in provider.requests[0]["messages"]) == 1
    rows = model_rows(session.transcript.path)
    assert [r["kind"] for r in rows] == ["summary", "main"] and rows[0]["first_delta_seconds"] is not None


def test_summary_failure_keeps_pairs_and_rejects_oversize_goal(tmp_path):
    session = make_session(tmp_path, ScriptedProvider([chunks_for("")]), window=4000, soft=500)
    session._add(Message("user", "历史" * 220))
    session._add(Message("assistant", [tool_use_block("Read", {}, "r")]))
    session._add(Message("user", [tool_result_block("r", "原文")]))
    before = list(session.messages)
    assert asyncio.run(session.compact()) == ""
    assert session.messages == before == load_messages(session.transcript.path)
    assert asyncio.run(session.compact()) == "" and len(session.provider.requests) == 1
    resumed = make_session(tmp_path, ScriptedProvider([]), window=4000, soft=500,
                           resume_from=session.transcript.path)
    assert asyncio.run(resumed.compact()) == "" and len(resumed.provider.requests) == 0
    ended = asyncio.run(resumed.send("这条目标无法缩短" * 1200))
    assert ended.reason == "error" and "无法容纳" in ended.text and not resumed.provider.requests


def test_image_only_turn_retains_origin_through_transcript_and_follow_up(tmp_path):
    url = "data:image/png;base64," + "A" * 24_000
    provider = ScriptedProvider([chunks_for("收到图片")])
    session = make_session(tmp_path, provider, window=24_000, soft=20_000)
    session.model.supports_images = True
    seen = []
    session.bus.subscribe(seen.append)

    assert asyncio.run(session.send("", images=(url,))).reason == "done"
    started = next(event for event in seen if isinstance(event, events.TurnStarted))
    assert started.prompt == "请查看所附图片。" and started.images == (url,)
    saved = load_messages(session.transcript.path)
    assert saved == session.messages
    assert saved[0].blocks()[1] == {"type": "image", "data_url": url}
    assert provider.requests[0]["messages"][1]["content"][1] == {
        "type": "image_url", "image_url": {"url": url},
    }

    follow_up = ScriptedProvider([chunks_for("继续解读")])
    resumed = make_session(tmp_path, follow_up, window=24_000, soft=20_000,
                           resume_from=session.transcript.path)
    resumed.model.supports_images = True
    assert asyncio.run(resumed.send("再看一次")).reason == "done"
    assert follow_up.requests[0]["messages"][1] == provider.requests[0]["messages"][1]

    # 切换到纯文本模型后手动压缩也必须保留历史，不能抛异常或发出请求。
    history = list(resumed.messages)
    resumed.model.supports_images = False
    assert asyncio.run(resumed.compact()) == ""
    assert resumed.messages == history and len(follow_up.requests) == 1


def test_image_request_preflight_rejects_unsupported_model_and_payload_limit(monkeypatch):
    url = "data:image/png;base64," + "A" * 24_000
    history = [Message("user", [{"type": "image", "data_url": url}])]
    model = ModelSpec("test", "https://test.invalid", "DUMMY", supports_images=False)
    with pytest.raises(ProviderError) as unsupported:
        policy.request_size(model, "", history, [])
    assert unsupported.value.error_code == "image_input_unsupported"

    model.supports_images = True
    monkeypatch.setattr(policy, "MAX_INLINE_IMAGE_BYTES", 20_000)
    size = policy.request_size(model, "", history, [])
    assert size.estimate < len(url) and size.inline_image_bytes == len(url)
    assert not size.fits
    with pytest.raises(ProviderError) as oversized:
        size.require_fit()
    assert oversized.value.error_code == "image_payload_limit"


def test_circuit_opens_limits_half_open_then_recovers_and_backoff_cancels(tmp_path, monkeypatch):
    model = ModelSpec("circuit-fixture", "https://circuit.invalid", "KEY")
    reports = []
    class Endpoint:
        calls = 0
        async def stream(self, *args):
            self.calls += 1
            if self.calls <= 3:
                raise ProviderError("暂时不可用", 503)
            entered.set()
            await release.wait()
            for chunk in chunks_for("成功"):
                yield chunk
    endpoint = Endpoint()
    async def run():
        return [c async for c in policy.request_chunks(endpoint, model, "sys", [Message("user","x")], [],
                                                        kind="main", record=reports.append)]
    async def scenario():
        nonlocal entered, release
        entered, release = asyncio.Event(), asyncio.Event()
        with pytest.raises(ProviderError, match="暂时不可用"):
            await run()
        with pytest.raises(ProviderError, match="熔断"):
            await run()
        # 只推进此 fixture 熔断时钟边界，真实请求/等待及取消仍由 asyncio 调度。
        policy._circuits[(model.base_url, model.id)].reopen_at = policy.time.monotonic() - 1
        probe = asyncio.create_task(run())
        await entered.wait()
        with pytest.raises(ProviderError, match="熔断"):
            await run()
        release.set()
        assert await probe and await run()
    entered = release = None
    asyncio.run(scenario())
    assert endpoint.calls == 5 and [r["circuit"] for r in reports[-2:]] == ["half_open", "closed"]

    async def cancel():
        endpoint.calls = 0
        backoff = asyncio.Event()
        def observe(row):
            backoff.set()
        async def pending():
            async for _ in policy.request_chunks(endpoint, model, "sys", [], [], kind="main", record=observe):
                pass
        task = asyncio.create_task(pending())
        await backoff.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert endpoint.calls == 1
    asyncio.run(cancel())
