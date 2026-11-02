"""ExitPlanMode：模型将计划提交给用户并等待回答。"""

from __future__ import annotations

from typing import Any

from mo_harness.tools.base import Tool, ToolContext, ToolResult


class ExitPlanMode(Tool):
    name = "ExitPlanMode"
    description = (
        "在规划模式中，将已完成的计划（Markdown）提交给用户审批。"
        "批准后退出规划模式，编辑工具恢复可用；"
        "拒绝后保持规划模式并修改计划。仅在计划完成时调用。"
    )
    input_schema = {  # noqa: RUF012
        "type": "object",
        "properties": {
            "plan": {
                "type": "string",
                "description": "Markdown 格式的计划",
            }
        },
        "required": ["plan"],
    }

    # 实际审批在 plan_handler 内部完成，保留原版权限分类。
    read_only = True

    async def run(self, tool_input: dict[str, Any], ctx: ToolContext) -> ToolResult:
        # 转换并去除首尾空白，再检查是否存在可展示的计划。
        plan = str(tool_input["plan"]).strip()
        if not plan:
            return ToolResult("计划为空", True)

        # Session 负责设置回调；工具不自行创建审批界面。
        if ctx.plan_handler is None:
            return ToolResult("当前会话无法展示计划", True)

        # 等待计划处理结果；异常和取消继续向调用方传播。
        # 展示计划、请求审批及切换模式由回调负责。
        if await ctx.plan_handler(plan):
            return ToolResult("用户已批准计划，规划模式已关闭，可以开始执行。")

        return ToolResult(
            "用户已拒绝计划，仍处于规划模式。"
            "请询问需要调整的内容，或修改计划。",
            True,
        )