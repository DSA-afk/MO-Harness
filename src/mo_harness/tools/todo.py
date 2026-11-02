"""TodoWrite：前端实时渲染的任务列表。"""

from __future__ import annotations

from typing import Any

from mo_harness.tools.base import Tool, ToolContext, ToolResult

STATUSES = ("pending", "in_progress", "completed")


class TodoWrite(Tool):
    name = "TodoWrite"
    description = (
        "替换当前会话的任务列表，每次都提交完整列表。"
        "每一项包含 content、status（pending、in_progress、completed）"
        "和 activeForm。工作期间始终保持恰好一项为 in_progress。"
    )
    input_schema = {  # noqa: RUF012
        "type": "object",
        "properties": {
            "todos": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "content": {"type": "string"},
                        "status": {
                            "type": "string",
                            "enum": list(STATUSES),
                        },
                        "activeForm": {"type": "string"},
                    },
                    "required": ["content", "status"],
                },
            }
        },
        "required": ["todos"],
    }

    # 保留原版权限分类：更新会话待办列表无需额外人工审批。
    read_only = True

    async def run(self, tool_input: dict[str, Any], ctx: ToolContext) -> ToolResult:
        todos = tool_input["todos"]

        # 先检查所有项目；任意一项失败时，不覆盖原有任务列表。
        for item in todos:
            # 保留原版的真值检查，不额外增加 content 类型校验。
            if not isinstance(item, dict) or not item.get("content"):
                return ToolResult("每个待办事项都需要 content 字符串", True)
            if item.get("status") not in STATUSES:
                return ToolResult(f"status 必须是 {STATUSES} 之一", True)

        # 原位替换列表内容，保留 ctx.todos 本身的对象身份。
        # 列表中的项目沿用输入对象，不增加深拷贝或持久化。
        ctx.todos[:] = todos

        # 统计当前完整列表，生成本次工具调用的结果说明。
        active = sum(1 for item in todos if item["status"] == "in_progress")
        done = sum(1 for item in todos if item["status"] == "completed")
        return ToolResult(
            f"任务列表已保存：共 {len(todos)} 项，"
            f"{done} 项已完成，{active} 项进行中"
        )