import asyncio
import json
from dataclasses import replace

import httpx
import pytest

from mo_harness.config import MissingKey, ModelSpec
from mo_harness.core.messages import Message
from mo_harness.core.streaming import StreamAssembler
from mo_harness.providers import client as providers


MODEL = ModelSpec(
    id="test-model",
    base_url="https://example.invalid/v1/",
    key_env="MO_PROVIDER_TEST_KEY",
)

READ_SPEC = {
    "name": "Read",
    "description": "Read a file",
    "input_schema": {
        "type": "object",
        "properties": {
            "file_path": {"type": "string"},
        },
        "required": ["file_path"],
    },
}


def collect(
    provider: providers.Provider,
    messages: list[Message] | None = None,
):
    history = messages if messages is not None else []

    async def run():
        return [
            chunk
            async for chunk in provider.stream(
                MODEL,
                "system",
                history,
                [],
            )
        ]

    return asyncio.run(run())


@pytest.fixture
def mock_http(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(MODEL.key_env, "fake-provider-key")
    real_client = httpx.AsyncClient

    def install(handler):
        def make_client(*args, **kwargs):
            return real_client(
                *args,
                transport=httpx.MockTransport(handler),
                **kwargs,
            )

        monkeypatch.setattr(
            providers.httpx,
            "AsyncClient",
            make_client,
        )

    return install


def test_build_request_has_original_minimal_shape():
    body = providers.build_request(
        MODEL,
        "system",
        [Message("user", "hello")],
        [],
    )

    assert body == {
        "model": "test-model",
        "messages": [
            {"role": "system", "content": "system"},
            {"role": "user", "content": "hello"},
        ],
        "stream": True,
        "stream_options": {"include_usage": True},
    }


def test_build_request_applies_model_options_and_tool_flags():
    spec = replace(
        MODEL,
        echo_reasoning=True,
        thinking_field="enable_thinking",
    )
    history = [
        Message(
            "assistant",
            [
                {"type": "thinking", "thinking": "consider"},
                {"type": "text", "text": "answer"},
            ],
        )
    ]

    body = providers.build_request(
        spec,
        "",
        history,
        [READ_SPEC],
    )

    assert body["enable_thinking"] is True
    assert body["parallel_tool_calls"] is True
    assert body["messages"] == [
        {
            "role": "assistant",
            "content": "answer",
            "reasoning_content": "consider",
        }
    ]
    assert body["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "Read",
                "description": "Read a file",
                "parameters": READ_SPEC["input_schema"],
            },
        }
    ]

    disabled = providers.build_request(
        replace(spec, parallel_tool_calls=False),
        "",
        [],
        [READ_SPEC],
    )
    assert "parallel_tool_calls" not in disabled

    no_tools = providers.build_request(spec, "", [], [])
    assert "tools" not in no_tools
    assert "parallel_tool_calls" not in no_tools


def test_build_request_extra_body_overrides_generated_fields():
    spec = replace(
        MODEL,
        extra_body={
            "model": "overridden-model",
            "stream": False,
            "temperature": 0.25,
        },
    )

    body = providers.build_request(spec, "", [], [])

    assert body["model"] == "overridden-model"
    assert body["stream"] is False
    assert body["temperature"] == 0.25


def test_chunks_for_round_trips_through_stream_assembler():
    text = "x" * 45
    usage = {
        "prompt_tokens": 120,
        "completion_tokens": 8,
        "prompt_tokens_details": {"cached_tokens": 100},
    }
    calls = [
        ("Read", {"file_path": "中文.txt"}),
        ("Bash", {"command": "pwd"}),
    ]
    chunks = providers.chunks_for(
        text,
        tool_calls=calls,
        reasoning="think first",
        usage=usage,
    )

    text_parts = [
        choice["delta"]["content"]
        for chunk in chunks
        for choice in chunk.get("choices", [])
        if "content" in choice.get("delta", {})
    ]
    assert [len(part) for part in text_parts] == [20, 20, 5]

    assembler = StreamAssembler()
    for chunk in chunks:
        assembler.feed(chunk)
    turn = assembler.finish()

    assert turn.text == text
    assert turn.reasoning == "think first"
    assert turn.finish_reason == "tool_calls"
    assert turn.usage == usage
    assert turn.cached_tokens == 100
    assert [
        (call.id, call.name, call.arguments, call.error)
        for call in turn.tool_calls
    ] == [
        ("call_0_Read", "Read", {"file_path": "中文.txt"}, None),
        ("call_1_Bash", "Bash", {"command": "pwd"}, None),
    ]


def test_chunks_for_empty_response_keeps_stop_and_default_usage():
    assert providers.chunks_for(usage={}) == [
        {
            "choices": [
                {
                    "delta": {},
                    "finish_reason": "stop",
                }
            ]
        },
        {
            "choices": [],
            "usage": {
                "prompt_tokens": 100,
                "completion_tokens": 10,
            },
        },
    ]


def test_scripted_provider_consumes_turns_and_records_requests():
    history = [Message("user", "question")]
    seen = []

    def dynamic(messages):
        seen.append(messages)
        return providers.chunks_for("reply:" + messages[-1].text())

    turns = [
        providers.chunks_for("first"),
        dynamic,
    ]
    provider = providers.ScriptedProvider(turns)
    turns.clear()

    assert collect(provider, history) == providers.chunks_for("first")
    assert collect(provider, history) == providers.chunks_for("reply:question")
    assert seen[0] is history

    with pytest.raises(
        providers.ProviderError,
        match="预设轮次已耗尽",
    ):
        collect(provider, history)

    expected = providers.build_request(
        MODEL,
        "system",
        history,
        [],
    )
    assert provider.requests == [expected, expected, expected]


def test_openai_provider_posts_request_and_parses_sse(mock_http):
    expected_chunks = providers.chunks_for("hello")
    history = [Message("user", "question")]
    payload = ": keep-alive\n\nevent: ping\n\n"
    payload += "".join(
        "data: " + json.dumps(chunk) + "\n\n"
        for chunk in expected_chunks
    )
    payload += "data: [DONE]\n\n"

    def handler(request: httpx.Request):
        assert request.method == "POST"
        assert str(request.url) == (
            "https://example.invalid/v1/chat/completions"
        )
        assert request.headers["Authorization"] == (
            "Bearer fake-provider-key"
        )
        assert json.loads(request.content) == providers.build_request(
            MODEL,
            "system",
            history,
            [],
        )
        return httpx.Response(
            200,
            text=payload,
            headers={"Content-Type": "text/event-stream"},
        )

    mock_http(handler)
    provider = providers.OpenAICompatProvider(secrets={})

    assert collect(provider, history) == expected_chunks


def test_openai_provider_redacts_key_in_http_error(mock_http):
    def handler(request: httpx.Request):
        return httpx.Response(
            429,
            text="fake-provider-key was rejected",
        )

    mock_http(handler)
    provider = providers.OpenAICompatProvider(secrets={})

    with pytest.raises(providers.ProviderError) as raised:
        collect(provider)

    assert raised.value.status == 429
    assert "fake-provider-key" not in str(raised.value)
    assert "<key> was rejected" in str(raised.value)


def test_openai_provider_omits_image_request_echo_on_http_error(mock_http):
    url = "data:image/png;base64,aW1hZ2U="
    mock_http(lambda request: httpx.Response(400, text=f"Rejected image: {url}"))
    provider = providers.OpenAICompatProvider(secrets={})

    with pytest.raises(providers.ProviderError) as raised:
        collect(provider, [Message("user", [{"type": "image", "data_url": url}])])

    assert raised.value.status == 400
    assert url not in str(raised.value)
    assert "图像请求失败" in str(raised.value)


def test_openai_provider_wraps_invalid_sse_json(mock_http):
    def handler(request: httpx.Request):
        return httpx.Response(
            200,
            text="data: {broken}\n\n",
        )

    mock_http(handler)
    provider = providers.OpenAICompatProvider(secrets={})

    with pytest.raises(
        providers.ProviderError,
        match="无法解析流式响应行",
    ) as raised:
        collect(provider)

    assert raised.value.status is None
    assert isinstance(
        raised.value.__cause__,
        json.JSONDecodeError,
    )


def test_openai_provider_wraps_http_errors(mock_http):
    def handler(request: httpx.Request):
        raise httpx.ReadTimeout(
            "read timed out",
            request=request,
        )

    mock_http(handler)
    provider = providers.OpenAICompatProvider(secrets={})

    with pytest.raises(
        providers.ProviderError,
        match="ReadTimeout",
    ) as raised:
        collect(provider)

    assert raised.value.status is None
    assert isinstance(
        raised.value.__cause__,
        httpx.ReadTimeout,
    )


def test_openai_provider_propagates_cancellation(mock_http):
    def handler(request: httpx.Request):
        raise asyncio.CancelledError()

    mock_http(handler)
    provider = providers.OpenAICompatProvider(secrets={})

    with pytest.raises(asyncio.CancelledError):
        collect(provider)


def test_openai_provider_requires_key_before_http(
    mock_http,
    monkeypatch: pytest.MonkeyPatch,
):
    def handler(request: httpx.Request):
        pytest.fail("missing key must prevent the HTTP request")

    mock_http(handler)
    monkeypatch.delenv(MODEL.key_env)
    provider = providers.OpenAICompatProvider(secrets={})

    with pytest.raises(MissingKey):
        collect(provider)
