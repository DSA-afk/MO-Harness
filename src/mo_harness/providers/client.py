"""模型提供商：每个提供商为一个请求生成 OpenAI 风格的流式块。

循环拥有 ``StreamAssembler``，而非提供商。这样在流式传输中途取消时，
循环仍持有已接收的文本。
"""
from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from typing import Any, Protocol

import httpx

from mo_harness.config import ModelSpec, api_key_for
from mo_harness.core.messages import Message, to_openai, tools_to_openai
from mo_harness.core.streaming import parse_sse_line


class ProviderError(Exception):
    """端点拒绝或中断请求，附带可核对的故障位置。"""

    def __init__(
        self, message: str, status: int | None = None, *,
        transient: bool = False, retry_after: str | None = None,
        error_code: str = "unknown", error_boundary: str = "unknown",
    ) -> None:
        super().__init__(message)

        # 原有重试判定继续由 transient 和 HTTP 状态决定。
        self.status = status
        self.transient = transient or status in (408, 429, 500, 502, 503, 504)
        self.retry_after = retry_after

        # 记录发生位置与类别，责任归因由后续评测结合证据完成。
        self.error_code = error_code
        self.error_boundary = error_boundary


class Provider(Protocol):
    def stream(
        self,
        spec: ModelSpec,
        system: str,
        messages: list[Message],
        tools: list[dict[str, Any]],
    ) -> AsyncIterator[dict[str, Any]]: ...




def build_request(
    spec: ModelSpec, system: str, messages: list[Message], tools: list[dict[str, Any]]
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": spec.id,
        "messages": to_openai(system, messages, spec.echo_reasoning),
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if tools:
        body["tools"] = tools_to_openai(tools)
        if spec.parallel_tool_calls:
            body["parallel_tool_calls"] = True
    if spec.thinking_field:
        body[spec.thinking_field] = True
    body.update(spec.extra_body)
    return body





class OpenAICompatProvider:
    """任何使用 ``/chat/completions`` 端点并以服务器发送事件响应的提供商。"""

    def __init__(self, secrets: dict[str, str] | None = None, timeout: float = 600.0) -> None:
        self._secrets = secrets
        self._timeout = httpx.Timeout(timeout, connect=20.0)

    async def stream(
        self,
        spec: ModelSpec,
        system: str,
        messages: list[Message],
        tools: list[dict[str, Any]],
    ) -> AsyncIterator[dict[str, Any]]:
        key = api_key_for(spec, self._secrets)
        url = spec.base_url.rstrip("/") + "/chat/completions"
        headers = {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        }
        body = build_request(spec, system, messages, tools)
        options = {}

        if (
            spec.key_env == "MO_ISOLATED_MODEL"
            and spec.base_url == "http://mo-provider.invalid/v1"
        ):
            options["transport"] = httpx.AsyncHTTPTransport(uds="/run/mo/provider.sock")

        try:
            async with (
                httpx.AsyncClient(timeout=self._timeout, **options) as client,
                client.stream("POST", url, headers=headers, json=body) as response,
            ):
                if response.status_code != 200:
                    # 服务商可能在错误正文中回显请求。图片数据只用于模型输入，
                    # 含图片时保留 HTTP 状态及重试信息，不把回显写入聊天或诊断。
                    has_images = any(
                        isinstance(part, dict) and part.get("type") == "image_url"
                        for message in body["messages"]
                        if isinstance(message, dict)
                        and message.get("role") == "user"
                        and isinstance(message.get("content"), list)
                        for part in message["content"]
                    )
                    if has_images:
                        detail = "图像请求失败，请检查模型连接和图片输入限制"
                    else:
                        detail = (await response.aread()).decode("utf-8", errors="replace")[:600]
                    raise ProviderError(
                        f"{spec.id}: HTTP {response.status_code}: "
                        f"{detail.replace(key, '<key>')}",
                        response.status_code,
                        retry_after=response.headers.get("Retry-After"),
                        error_code="http_error",
                        error_boundary="http_response",
                    )

                finished = False
                async for line in response.aiter_lines():
                    # 完成标记与 finish_reason 共同提供响应完整性证据。
                    if line.startswith("data:") and line[5:].strip() == "[DONE]":
                        finished = True
                        break

                    try:
                        chunk = parse_sse_line(line)
                    except json.JSONDecodeError as exc:
                        raise ProviderError(
                            f"{spec.id}：无法解析流式响应行：{exc}",
                            error_code="invalid_sse",
                            error_boundary="response_parse",
                        ) from exc

                    if chunk is not None:
                        if not isinstance(chunk, dict) or "error" in chunk:
                            raise ProviderError(
                                f"{spec.id}：端点返回无效或错误的流式响应",
                                error_code="invalid_response",
                                error_boundary="response_parse",
                            )

                        if any(
                            choice.get("finish_reason")
                            for choice in chunk.get("choices") or []
                        ):
                            finished = True
                        yield chunk

                if not finished:
                    raise ProviderError(
                        f"{spec.id}：流在完成标记前中断",
                        transient=True,
                        error_code="incomplete_stream",
                        error_boundary="stream_end",
                    )

        except httpx.HTTPError as exc:
            # 请求记录另存异常类型，指标字段使用稳定类别和发生边界。
            raise ProviderError(
                f"{spec.id}: {type(exc).__name__}: {exc}",
                transient=isinstance(
                    exc,
                    (
                        httpx.NetworkError,
                        httpx.TimeoutException,
                        httpx.RemoteProtocolError,
                    ),
                ),
                error_code="transport_error",
                error_boundary="transport",
            ) from exc



def chunks_for(
    text: str = "",
    tool_calls: list[tuple[str, dict[str, Any]]] | None = None,
    reasoning: str = "",
    usage: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """构建一个脚本化轮次流式传输的块列表。用于测试和演示。"""
    chunks: list[dict[str, Any]] = []
    if reasoning:
        chunks.append({"choices": [{"delta": {"reasoning_content": reasoning}}]})
    for start in range(0, len(text), 20):
        chunks.append({"choices": [{"delta": {"content": text[start : start + 20]}}]})
    for index, (name, arguments) in enumerate(tool_calls or []):
        raw = json.dumps(arguments)
        half = len(raw) // 2
        first = {"index": index, "id": f"call_{index}_{name}", "function": {"name": name}}
        first["function"]["arguments"] = raw[:half]
        rest = {"index": index, "function": {"arguments": raw[half:]}}
        chunks.append({"choices": [{"delta": {"tool_calls": [first]}}]})
        chunks.append({"choices": [{"delta": {"tool_calls": [rest]}}]})
    reason = "tool_calls" if tool_calls else "stop"
    chunks.append({"choices": [{"delta": {}, "finish_reason": reason}]})
    chunks.append(
        {"choices": [], "usage": usage or {"prompt_tokens": 100, "completion_tokens": 10}}
    )
    return chunks


Script = list[dict[str, Any]] | Callable[[list[Message]], list[dict[str, Any]]]



class ScriptedProvider:
    """回放预设轮次。每次请求消耗一个脚本条目。"""

    def __init__(self, turns: list[Script]) -> None:
        self._turns = list(turns)
        self.requests: list[dict[str, Any]] = []

    async def stream(
        self,
        spec: ModelSpec,
        system: str,
        messages: list[Message],
        tools: list[dict[str, Any]],
    ) -> AsyncIterator[dict[str, Any]]:
        self.requests.append(build_request(spec, system, messages, tools))
        if not self._turns:
            raise ProviderError("脚本化 Provider 的预设轮次已耗尽")
        turn = self._turns.pop(0)
        for chunk in turn(messages) if callable(turn) else turn:
            yield chunk
