"""TodoWrite 的整批校验、共享列表更新及模型可见契约。"""

import asyncio

import pytest

from mo_harness.security.permissions import MODES, Permissions
from mo_harness.security.sandbox import Sandbox
from mo_harness.tools.base import ToolContext
from mo_harness.tools.todo import STATUSES, TodoWrite


@pytest.fixture
def ctx(tmp_path):
    return ToolContext(tmp_path, tmp_path / "scratch", Sandbox("off", []))


def run(ctx, todos):
    return asyncio.run(TodoWrite().run({"todos": todos}, ctx))


def test_spec_retains_status_values_and_optional_active_form():
    tool = TodoWrite()
    assert STATUSES == ("pending", "in_progress", "completed")
    assert tool.spec() == {
        "name": "TodoWrite",
        "description": (
            "替换当前会话的任务列表，每次都提交完整列表。"
            "每一项包含 content、status（pending、in_progress、completed）"
            "和 activeForm。工作期间始终保持恰好一项为 in_progress。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "todos": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "content": {"type": "string"},
                            "status": {"type": "string", "enum": list(STATUSES)},
                            "activeForm": {"type": "string"},
                        },
                        "required": ["content", "status"],
                    },
                }
            },
            "required": ["todos"],
        },
    }


@pytest.mark.parametrize(
    "tool_input, error",
    [
        ({}, "缺少必需参数：todos"),
        ({"todos": None}, "参数 todos 必须为 array 类型"),
        ({"todos": {}}, "参数 todos 必须为 array 类型"),
        # 基类不递归检查；项目内容留给 TodoWrite.run 判断。
        ({"todos": [None]}, None),
    ],
)
def test_top_level_check_preserves_shallow_validation(tool_input, error):
    assert TodoWrite().check(tool_input) == error


@pytest.mark.parametrize(
    "item",
    [
        None,
        "任务",
        42,
        [],
        {},
        {"status": "pending"},
        {"content": "", "status": "pending"},
        {"content": 0, "status": "pending"},
        {"content": False, "status": "pending"},
        {"content": [], "status": "pending"},
        {"content": {}, "status": "pending"},
    ],
)
def test_invalid_content_late_in_batch_keeps_previous_list_and_items(ctx, item):
    old_item = {"content": "原任务", "status": "in_progress"}
    ctx.todos.append(old_item)
    shared = ctx.todos
    replacement = {"content": "新任务", "status": "completed"}
    result = run(ctx, [replacement, item])
    assert result.is_error
    assert result.content == "每个待办事项都需要 content 字符串"
    assert ctx.todos is shared and ctx.todos == [old_item]
    assert ctx.todos[0] is old_item


@pytest.mark.parametrize("status", [None, "PENDING", "invalid", [], 1])
def test_invalid_status_late_in_batch_does_not_partially_replace(ctx, status):
    old_item = {"content": "原任务", "status": "pending"}
    ctx.todos.append(old_item)
    shared = ctx.todos
    bad = {"content": "错误任务"}
    if status is not None:
        bad["status"] = status
    result = run(ctx, [{"content": "先通过校验", "status": "completed"}, bad])
    assert result.is_error
    assert result.content == "status 必须是 ('pending', 'in_progress', 'completed') 之一"
    assert ctx.todos is shared and ctx.todos == [old_item]
    assert ctx.todos[0] is old_item


@pytest.mark.parametrize("content", ["   ", 1, ["任务"], {"label": "任务"}])
def test_truthy_content_is_accepted_without_new_string_or_strip_rule(ctx, content):
    item = {"content": content, "status": "pending"}
    # activeForm 缺省也有效，运行时不升级为完整 schema 校验器。
    assert TodoWrite().check({"todos": [item]}) is None
    result = run(ctx, [item])
    assert not result.is_error
    assert result.content == "任务列表已保存：共 1 项，0 项已完成，0 项进行中"
    assert ctx.todos[0] is item and ctx.todos[0]["content"] is content


def test_replacements_keep_list_identity_share_items_count_and_allow_clear(ctx):
    shared = ctx.todos
    ctx.output_cap = 1
    items = [
        {"content": "完成", "status": "completed", "activeForm": "正在完成"},
        {"content": "等待", "status": "pending", "extra": {"source": "user"}},
        {"content": "执行", "status": "in_progress"},
    ]
    result = run(ctx, items)
    assert not result.is_error
    assert result.content == "任务列表已保存：共 3 项，1 项已完成，1 项进行中"
    assert ctx.todos is shared and ctx.todos is not items
    assert all(saved is incoming for saved, incoming in zip(ctx.todos, items, strict=True))
    # 列表不与输入别名，但项目字典沿用输入对象，不添加深拷贝。
    items[1]["content"] = "已更新"
    assert shared[1]["content"] == "已更新"
    items.append({"content": "仅在输入追加", "status": "pending"})
    assert len(shared) == 3

    cleared = run(ctx, [])
    assert ctx.todos is shared and shared == []
    assert not cleared.is_error
    assert cleared.content == "任务列表已保存：共 0 项，0 项已完成，0 项进行中"
    assert not ctx.scratch.exists()  # 此工具直接返回结果，不调用 cap 落盘。


def test_multiple_in_progress_items_are_counted_without_enforcing_description(ctx):
    items = [{"content": str(i), "status": "in_progress"} for i in range(2)]
    result = run(ctx, items)
    assert not result.is_error
    assert result.content == "任务列表已保存：共 2 项，0 项已完成，2 项进行中"
    assert ctx.todos == items


@pytest.mark.parametrize("mode", MODES)
def test_read_only_classification_allows_todos_in_every_permission_mode(ctx, mode):
    tool = TodoWrite()
    permissions = Permissions(mode, ctx.cwd)
    assert tool.read_only is True
    decision = permissions.decide(tool.name, {"todos": []}, tool.read_only)
    assert decision.verdict == "allow" and decision.reason == ""
    assert permissions.mode == mode
