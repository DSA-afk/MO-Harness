"""从 OpenAI 兼容的流式块组装一个模型轮次。

端点将一轮作为多个小型 JSON 块发送。文本以字符串增量到达，工具调用以
片段到达：调用的首个片段携带 ``id`` 和 ``name``，后续片段仅携带更多
``arguments`` 字符串，每个片段通过 ``index`` 指明所属调用。并行工具调用
时，不同调用的片段可以交错。Token 用量在 ``choices`` 为空的最终块中到达。

本模块是纯函数：接收块字典并返回完成的轮次，因此无需网络或 API Key 即可测试。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ToolCall:
    """一个完成的工具调用。当 JSON 格式错误时 ``arguments`` 为 None。"""

    index: int
    id: str
    name: str
    raw_arguments: str
    arguments: dict[str, Any] | None
    error: str | None = None


@dataclass
class AssembledTurn:
    text: str
    reasoning: str
    tool_calls: list[ToolCall]
    finish_reason: str | None
    usage: dict[str, Any] | None

    @property
    def cached_tokens(self) -> int | None:
        """提供商缓存提供的提示词 Token 数（当提供商报告时）。"""
        details = (self.usage or {}).get("prompt_tokens_details") or {}
        return details.get("cached_tokens")


@dataclass
class _PartialCall:
    id: str = ""
    name: str = ""
    arguments: list[str] = field(default_factory=list)



def parse_sse_line(line: str) -> dict[str, Any] | None:
    """将一行服务器发送事件转换为块字典。

    空行、注释、``[DONE]`` 标记及非 ``data:`` 行返回 None。
    """
    line = line.strip()
    if not line.startswith("data:"):
        return None
    payload = line[len("data:") :].strip()
    if not payload or payload == "[DONE]":
        return None
    return json.loads(payload)



class StreamAssembler:
    """按到达顺序送入块，然后调用 ``finish()``。"""

    def __init__(self) -> None:
        self._text: list[str] = []
        self._reasoning: list[str] = []
        self._calls: dict[int, _PartialCall] = {}
        self._finish_reason: str | None = None
        self._usage: dict[str, Any] | None = None


    def feed(self, chunk: dict[str, Any]) -> None:
        if chunk.get("usage"):
            self._usage = chunk["usage"]
        for choice in chunk.get("choices") or []:
            if choice.get("finish_reason"):
                self._finish_reason = choice["finish_reason"]
            delta = choice.get("delta") or {}
            if delta.get("content"):
                self._text.append(delta["content"])
            # Alibaba 和 DeepSeek 使用 reasoning_content 字段名，Ollama 和
            # OpenRouter 使用 reasoning（在 Ollama 0.34.0 上测量）。
            thinking = delta.get("reasoning_content") or delta.get("reasoning")
            if thinking:
                self._reasoning.append(thinking)
            for fragment in delta.get("tool_calls") or []:
                self._feed_fragment(fragment)

    def _feed_fragment(self, fragment: dict[str, Any]) -> None:
        # 省略 index 的提供商只能表示单次调用。
        index = fragment.get("index", 0)
        call = self._calls.setdefault(index, _PartialCall())
        if fragment.get("id"):
            call.id = fragment["id"]
        function = fragment.get("function") or {}
        if function.get("name"):
            call.name = function["name"]
        arguments = function.get("arguments")
        if arguments:
            # 某些端点发送已解析的参数而非字符串片段。
            call.arguments.append(
                arguments if isinstance(arguments, str) else json.dumps(arguments)
            )


    def finish(self) -> AssembledTurn:
        calls = [self._finish_call(index, self._calls[index]) for index in sorted(self._calls)]
        return AssembledTurn(
            text="".join(self._text),
            reasoning="".join(self._reasoning),
            tool_calls=calls,
            finish_reason=self._finish_reason,
            usage=self._usage,
        )


    @staticmethod
    def _finish_call(index: int, call: _PartialCall) -> ToolCall:
        raw = "".join(call.arguments)
        arguments: dict[str, Any] | None = None
        error: str | None = None
        if not call.name:
            error = "工具调用缺少函数名"
        try:
            # 无参数的调用是合法的，流式传输为空字符串。
            parsed = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError as exc:
            error = f"参数不是有效的 JSON：{exc.msg}，字符位置：{exc.pos}"
        else:
            if isinstance(parsed, dict):
                arguments = parsed
            else:
                error = f"参数必须是 JSON 对象，实际为 {type(parsed).__name__}"
        return ToolCall(
            index=index,
            id=call.id,
            name=call.name,
            raw_arguments=raw,
            arguments=arguments,
            error=error,
        )
