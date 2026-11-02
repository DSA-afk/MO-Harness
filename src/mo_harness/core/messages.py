"""
对话模型：Anthropic 风格的内容块。

框架内部（历史、转录、Hook）均使用此格式：

    {"role": "user" | "assistant", "content": str | [block, ...]}

包含 ``text``、``thinking``、``tool_use`` 和 ``tool_result`` 块。现有的
Stop 拦截门精确解析此格式，因此它是存储格式。仅在发出请求时在此处
转换为 OpenAI 线路格式。
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import Any

from mo_harness.core.streaming import AssembledTurn

Block = dict[str, Any]


@dataclass
class Message:
    role: str
    content: str | list[Block]
    # 元消息会到达模型但不是用户输入的内容（Hook 反馈、注入的上下文）。
    # 拦截门在查找提示词时跳过它们。
    is_meta: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    def blocks(self) -> list[Block]:
        if isinstance(self.content, str):
            return [text_block(self.content)] if self.content else []
        return self.content

    def text(self) -> str:
        return "\n".join(
            b.get("text") or "" for b in self.blocks() if b.get("type") == "text"
        ).strip()

    def tool_uses(self) -> list[Block]:
        return [b for b in self.blocks() if b.get("type") == "tool_use"]


def text_block(text: str) -> Block:
    return {"type": "text", "text": text}


def tool_use_block(name: str, tool_input: dict[str, Any], call_id: str = "") -> Block:
    return {
        "type": "tool_use",
        "id": call_id or f"toolu_{uuid.uuid4().hex[:24]}",
        "name": name,
        "input": tool_input,
    }


def tool_result_block(tool_use_id: str, content: str, is_error: bool = False) -> Block:
    block: Block = {"type": "tool_result", "tool_use_id": tool_use_id, "content": content}
    if is_error:
        block["is_error"] = True
    return block



def assistant_from_turn(turn: AssembledTurn) -> tuple[Message, dict[str, str]]:
    """从流式轮次构建助手消息。

    返回消息和 ``tool_use_id -> error`` 映射，后者记录参数解析失败的工具调用。
    这些调用保留空输入以保持历史有效；循环以错误结果回答而非实际运行。
    """
    blocks: list[Block] = []
    errors: dict[str, str] = {}
    if turn.reasoning:
        blocks.append({"type": "thinking", "thinking": turn.reasoning})
    if turn.text:
        blocks.append(text_block(turn.text))
    for call in turn.tool_calls:
        block = tool_use_block(call.name or "unknown_tool", call.arguments or {}, call.id)
        blocks.append(block)
        if call.error:
            errors[block["id"]] = f"{call.error}。原始参数：{call.raw_arguments[:500]}"
    return Message("assistant", blocks), errors





def to_openai(
    system: str, messages: list[Message], echo_reasoning: bool = False
) -> list[dict[str, Any]]:
    """将块历史转换为 OpenAI 聊天消息。

    工具结果变为 ``role: tool`` 消息，必须紧跟发起调用的助手消息，
    因此在共享同一用户消息的文本之前发出。相邻的纯文本用户消息会合并，
    因为某些端点拒绝连续两条用户消息。
    """
    out: list[dict[str, Any]] = []
    if system:
        out.append({"role": "system", "content": system})
    for message in messages:
        if message.role == "assistant":
            out.append(_assistant_to_openai(message, echo_reasoning))
            continue
        texts: list[str] = []
        for block in message.blocks():
            if block.get("type") == "tool_result":
                out.append(
                    {
                        "role": "tool",
                        "tool_call_id": block.get("tool_use_id", ""),
                        "content": _result_text(block.get("content")),
                    }
                )
            elif block.get("type") == "text" and block.get("text"):
                texts.append(block["text"])
        if texts:
            joined = "\n\n".join(texts)
            if out and out[-1]["role"] == "user":
                out[-1]["content"] += "\n\n" + joined
            else:
                out.append({"role": "user", "content": joined})
    return out



def _assistant_to_openai(message: Message, echo_reasoning: bool) -> dict[str, Any]:
    entry: dict[str, Any] = {"role": "assistant", "content": message.text() or None}
    calls = [
        {
            "id": block["id"],
            "type": "function",
            "function": {
                "name": block["name"],
                "arguments": json.dumps(block.get("input") or {}, ensure_ascii=False),
            },
        }
        for block in message.tool_uses()
    ]
    if calls:
        entry["tool_calls"] = calls
    if echo_reasoning:
        reasoning = "".join(
            b.get("thinking") or "" for b in message.blocks() if b.get("type") == "thinking"
        )
        if reasoning:
            entry["reasoning_content"] = reasoning
    return entry


def _result_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text") or "" for b in content if isinstance(b, dict))
    return "" if content is None else str(content)


def tools_to_openai(specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``specs`` 是包含 ``name``、``description`` 和 ``input_schema`` 的字典列表。"""
    return [
        {
            "type": "function",
            "function": {
                "name": spec["name"],
                "description": spec["description"],
                "parameters": spec["input_schema"],
            },
        }
        for spec in specs
    ]
