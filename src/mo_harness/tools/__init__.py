"""内置工具。名称与 Claude Code 一致，以保持现有 Hook 匹配器正常工作。"""

from mo_harness.tools.base import Tool, ToolContext, ToolResult
from mo_harness.tools.files import Edit, Glob, Grep, Read, Write
from mo_harness.tools.judge import Judge
from mo_harness.tools.plan import ExitPlanMode
from mo_harness.tools.shell import Bash
from mo_harness.tools.todo import TodoWrite
from mo_harness.tools.web import WebFetch, WebSearch


def default_tools(web_allow_private: bool = False) -> dict[str, Tool]:
    # 每次调用都新建工具实例；列表顺序保持原版，后续字典也保留该顺序。
    tools = [
        Bash(),
        Read(),
        Write(),
        Edit(),
        Glob(),
        Grep(),
        TodoWrite(),
        ExitPlanMode(),
        # 仅将私有地址访问配置传e给 WebFetch，其余工具使用原版默认参数。
        WebFetch(web_allow_private),
        WebSearch(),
        Judge(),
    ]

    # 将工具名映射到实例，供 Session 按模型给出的名称查找并调用。
    # 不在这里捕获构造异常；同名工具按原版字典规则由后者覆盖。
    return {tool.name: tool for tool in tools}


# 保持原版公开导出；ToolSearch 由 Session 单独构造和管理共享加载状态。
__all__ = ["Tool", "ToolContext", "ToolResult", "default_tools"]