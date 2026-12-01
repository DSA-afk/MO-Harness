from mo_harness.core import messages
from mo_harness.core.streaming import AssembledTurn, ToolCall


def test_message_helpers_keep_internal_block_contract():
    call = messages.tool_use_block("Read", {"file_path": "a.txt"}, "call_1")
    message = messages.Message(
        "assistant",
        [
            messages.text_block("first"),
            messages.text_block("second"),
            call,
        ],
    )

    assert messages.Message("user", "hello").blocks() == [
        {"type": "text", "text": "hello"}
    ]
    assert messages.Message("user", "").blocks() == []
    assert message.text() == "first\nsecond"
    assert message.tool_uses() == [call]
    assert messages.tool_result_block("call_1", "failed", True) == {
        "type": "tool_result",
        "tool_use_id": "call_1",
        "content": "failed",
        "is_error": True,
    }


def test_assistant_from_turn_preserves_blocks_and_argument_errors():
    turn = AssembledTurn(
        text="Answer.",
        reasoning="reasoning",
        tool_calls=[
            ToolCall(
                index=0,
                id="call_ok",
                name="Read",
                raw_arguments='{"file_path": "a.txt"}',
                arguments={"file_path": "a.txt"},
            ),
            ToolCall(
                index=1,
                id="call_bad",
                name="",
                raw_arguments='{"file_path":',
                arguments=None,
                error="arguments are not valid JSON",
            ),
        ],
        finish_reason="tool_calls",
        usage=None,
    )

    message, errors = messages.assistant_from_turn(turn)

    assert message == messages.Message(
        "assistant",
        [
            {"type": "thinking", "thinking": "reasoning"},
            {"type": "text", "text": "Answer."},
            {
                "type": "tool_use",
                "id": "call_ok",
                "name": "Read",
                "input": {"file_path": "a.txt"},
            },
            {
                "type": "tool_use",
                "id": "call_bad",
                "name": "unknown_tool",
                "input": {},
            },
        ],
    )
    assert errors == {
        "call_bad": 'arguments are not valid JSON。原始参数：{"file_path":'
    }


def test_to_openai_preserves_order_merges_users_and_optionally_echoes_reasoning():
    assistant = messages.Message(
        "assistant",
        [
            {"type": "thinking", "thinking": "private reasoning"},
            messages.text_block("answer"),
            messages.tool_use_block(
                "Read",
                {"file_path": "中文.txt"},
                "call_1",
            ),
        ],
    )
    history = [
        messages.Message("user", "first"),
        messages.Message("user", [messages.text_block("second")]),
        assistant,
        messages.Message(
            "user",
            [
                messages.tool_result_block(
                    "call_1",
                    [
                        {"type": "text", "text": "line one"},
                        {"type": "text", "text": "line two"},
                    ],
                ),
                messages.text_block("continue"),
            ],
        ),
    ]

    converted = messages.to_openai(
        "system prompt",
        history,
        echo_reasoning=True,
    )

    assert converted == [
        {"role": "system", "content": "system prompt"},
        {"role": "user", "content": "first\n\nsecond"},
        {
            "role": "assistant",
            "content": "answer",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {
                        "name": "Read",
                        "arguments": '{"file_path": "中文.txt"}',
                    },
                }
            ],
            "reasoning_content": "private reasoning",
        },
        {
            "role": "tool",
            "tool_call_id": "call_1",
            "content": "line one\nline two",
        },
        {"role": "user", "content": "continue"},
    ]

    without_reasoning = messages.to_openai("", [assistant])
    assert "reasoning_content" not in without_reasoning[0]


def test_to_openai_keeps_images_and_text_order_after_tool_results():
    url = "data:image/png;base64,aW1hZ2U="
    converted = messages.to_openai("", [
        messages.Message("assistant", [messages.tool_use_block("Read", {}, "call_1")]),
        messages.Message("user", [
            messages.text_block("问题"),
            {"type": "image", "data_url": url},
            messages.tool_result_block("call_1", "工具结果"),
        ]),
        messages.Message("user", "补充说明"),
    ])

    assert converted[1:] == [
        {"role": "tool", "tool_call_id": "call_1", "content": "工具结果"},
        {"role": "user", "content": [
            messages.text_block("问题"),
            {"type": "image_url", "image_url": {"url": url}},
            messages.text_block("补充说明"),
        ]},
    ]


def test_tools_to_openai_maps_internal_schema():
    specs = [
        {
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
    ]

    assert messages.tools_to_openai(specs) == [
        {
            "type": "function",
            "function": {
                "name": "Read",
                "description": "Read a file",
                "parameters": specs[0]["input_schema"],
            },
        }
    ]
