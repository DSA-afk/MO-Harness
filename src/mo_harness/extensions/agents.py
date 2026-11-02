"""子代理：``agents/<name>.md`` 文件和运行子代理的 ``Task`` 工具。

代理文件由前置元数据（``name``、``description``、可选 ``tools`` 和 ``model``）
及代理的系统提示词组成。子代理是子会话：拥有自己的历史和转录、代理的提示词、
过滤后的工具集、与父级相同的权限规则和审批器，但没有自己的 ``Task`` 工具。
仅其最终答案返回到父级上下文。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from mo_harness.config import ModelSpec, workspace_root
from mo_harness.extensions.skills import split_frontmatter
from mo_harness.tools.base import Tool, ToolContext, ToolResult

# 空字符串或 inherit 表示继承父会话模型；其他名称交给模型映射处理。
INHERIT = ("", "inherit")
# 内置代理资源与本模块相邻，对应 extensions/builtin_agents。
BUILTIN_AGENTS = Path(__file__).parent / "builtin_agents"

@dataclass
class Agent:
    name: str
    description: str
    prompt: str
    path: Path
    tools: list[str] = field(default_factory=list)
    model: str = ""

    def allows(self, tool_name: str) -> bool:
        # 优先排除 Task；即使 tools 为空或包含 *，子代理也不能再启动子代理。
        if tool_name == "Task":
            return False
        if not self.tools or "*" in self.tools:
            return True
        # 按大小写敏感的通配符匹配允许的工具名称。
        return any(fnmatchcase(tool_name, pattern) for pattern in self.tools)


def agent_roots(cwd: Path) -> list[Path]:
    # 按优先级排列；项目、工作区、用户定义均优先于同名内置代理。
    return [
        cwd / ".claude" / "agents",
        workspace_root() / ".claude" / "agents",
        Path.home() / ".claude" / "agents",
        BUILTIN_AGENTS,
    ]


def load_agents(roots: list[Path]) -> dict[str, Agent]:
    """首先定义名称的根目录胜出。"""
    agents: dict[str, Agent] = {}
    for root in roots:
        if not root.is_dir():
            continue
        # 只读取当前目录下的 Markdown 文件，不递归查找。
        for path in sorted(root.glob("*.md")):
            try:
                fields, body = split_frontmatter(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError):
                # 单文件读取失败时跳过；目录枚举异常仍向外传播。
                continue
            name = fields.get("name") or path.stem
            if not body.strip() or name in agents:
                continue
            # 沿用原版逗号分隔和方括号处理，不扩展为完整 YAML 列表解析。
            tools = [t.strip() for t in fields.get("tools", "").strip("[]").split(",") if t.strip()]
            agents[name] = Agent(
                name,
                fields.get("description", ""),
                body.strip(),
                path,
                tools,
                fields.get("model", "").strip(),
            )
    return agents


def resolve_model(
    agent: Agent, parent: ModelSpec, models: dict[str, ModelSpec], mapping: dict[str, str]
) -> tuple[ModelSpec, str]:
    """返回代理使用的模型；无法满足指定模型时附带说明。"""
    wanted = agent.model
    if wanted in INHERIT:
        return parent, ""
    # 先解析名称映射，再查找已配置模型；未配置时返回父模型和说明。
    target = mapping.get(wanted, wanted)
    if target in models:
        return models[target], ""
    return parent, f"代理 {agent.name} 请求使用模型 {wanted!r}，但该模型未配置"


# 接收代理名称和任务提示词，异步返回 ToolResult；由 Session 注入实际执行方法。
Runner = Callable[[str, str], Awaitable[ToolResult]]



class TaskTool(Tool):
    name = "Task"
    input_schema = {  # noqa: RUF012
        "type": "object",
        "properties": {
            "description": {"type": "string", "description": "用 3 到 5 个词概括任务"},
            "prompt": {"type": "string", "description": "子代理执行任务所需的全部信息"},
            "subagent_type": {"type": "string", "description": "列表中的代理名称"},
        },
        "required": ["prompt", "subagent_type"],
    }
    # 子代理自己的工具调用仍逐个经过权限检查。
    read_only = True

    def __init__(self, agents: dict[str, Agent], runner: Runner) -> None:
        # 保留传入字典和回调；描述在构造时生成，列出每个代理的摘要。
        self.agents = agents
        self.runner = runner
        rows = [f"- {a.name}: {a.description[:220]}" for a in agents.values()]
        self.description = (  # type: ignore[misc]
            "将一个信息完整的任务交给子代理。它开始时不了解当前对话，"
            "使用自己的工具执行任务，并返回一份最终报告。代理列表：\n"
            + "\n".join(rows)
        )

    async def run(self, tool_input: dict[str, Any], ctx: ToolContext) -> ToolResult:
        # 名称只转换为字符串；保持原版不去除名称首尾空白的行为。
        name = str(tool_input["subagent_type"])
        if name not in self.agents:
            return ToolResult(f"未知代理 {name}；可用：{', '.join(self.agents)}", True)
        prompt = str(tool_input["prompt"]).strip()
        if not prompt:
            return ToolResult("提示词为空", True)
        # 子会话的创建与执行交给 Session；结果原样返回，异常和取消向外传播。
        return await self.runner(name, prompt)