"""Bash 工具。"""

from __future__ import annotations

from typing import Any

from mo_harness.tools.base import Tool, ToolContext, ToolResult

DEFAULT_TIMEOUT_MS = 120_000
MAX_TIMEOUT_MS = 600_000


class Bash(Tool):
    name = "Bash"
    description = (
        "在项目目录中运行 bash 命令，并返回合并后的输出。"
        "timeout 的单位为毫秒（默认 120000，最大 600000）。"
        "搜索时使用 Grep 和 Glob，而不是 Shell 的 grep 和 find。"
    )
    input_schema = {
        "type": "object",
        "properties": {
            "command": {"type": "string"},
            "description": {
                "type": "string",
                "description": "说明该命令的用途",
            },
            "timeout": {"type": "integer"},
        },
        "required": ["command"],
    }

    async def run(self, tool_input: dict[str, Any], ctx: ToolContext) -> ToolResult:
        # 输入超时使用毫秒；未提供或为 0 时采用默认值。
        # 仅限制最大值，保留原版对其他输入值的处理方式。
        timeout_ms = min(
            int(tool_input.get("timeout") or DEFAULT_TIMEOUT_MS),
            MAX_TIMEOUT_MS,
        )

        # 调用链：Session -> Bash.run -> Sandbox.run。
        # Sandbox 接收秒数，负责环境过滤、进程执行、超时与取消清理。
        # 此处不捕获异常，取消及执行异常继续向调用方传播。
        result = await ctx.sandbox.run(
            tool_input["command"],
            ctx.cwd,
            timeout_ms / 1000,
        )

        # 保留原版输出整理方式：去掉末尾空白，再判断执行结果。
        output = result.output.rstrip()

        # 超时优先于退出码判断，返回已收集的部分输出和错误标记。
        if result.timed_out:
            note = f"[在 {timeout_ms} 毫秒后超时，进程已终止]"
            return ToolResult(
                ctx.cap(f"{output}\n{note}" if output else note),
                True,
            )

        # 非零退出码作为工具错误返回；保留原版 lstrip 的处理位置。
        if result.exit_code != 0:
            return ToolResult(
                ctx.cap(f"{output}\n[退出码 {result.exit_code}]".lstrip()),
                True,
            )

        # 成功且没有输出时返回明确说明。
        # 非空长输出由 cap 保存完整文本，并返回截断内容与路径。
        return ToolResult(ctx.cap(output) if output else "(无输出)")