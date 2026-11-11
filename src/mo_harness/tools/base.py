"""所有内置工具共享的工具契约。"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from mo_harness.security.paths import resolve_path
from mo_harness.security.sandbox import Sandbox


@dataclass
class ToolResult:
    # 工具返回内容及错误标记；调用 ID 由 Session 关联到消息块。
    content: str
    is_error: bool = False


@dataclass
class ToolContext:
    # 由 Session 构造，在同一会话的工具调用之间复用。
    cwd: Path
    scratch: Path
    sandbox: Sandbox
    output_cap: int = 30_000

    # 每个上下文默认拥有独立集合；具体工具负责更新这些状态。
    read_files: set[Path] = field(default_factory=set)
    todos: list[dict[str, Any]] = field(default_factory=list)

    # 由 Session 设置；ExitPlanMode 工具会等待该回调的审批结果。
    plan_handler: Callable[[str], Awaitable[bool]] | None = None

    # 由 Session 注入，只检查已批准搜索内的候选路径。
    # 未配置时 Glob/Grep 停止执行，不能默认为允许。
    search_path_allowed: Callable[[str, Path, Path], bool] | None = None

    # 受管理执行器仅向本次上下文副本注入；普通路径保持原来的写入。
    file_writer: Callable[[Path, str, bool, str | None], None] | None = None

    def write_text(
        self, path: Path, text: str, *, create_parents: bool = False,
        source_text: str | None = None,
    ) -> None:
        # 文件工具已完成已读／匹配检查；受控路径先保存快照再实际写入。
        if self.file_writer is not None:
            self.file_writer(path, text, create_parents, source_text)
            return
        if create_parents:
            path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def resolve(self, file_path: str) -> Path:
        # 文件工具与权限模块使用同一个解析入口。
        # 此处仅返回路径，允许/拒绝仍由 Permissions 决定。
        return resolve_path(file_path, self.cwd)

    def cap(self, text: str) -> str:
        """为模型截断过长输出；完整文本保存在临时文件中。"""
        # 按字符数判断；等于上限时也原样返回，不创建临时文件。
        if len(text) <= self.output_cap:
            return text

        # 先保存完整内容，再返回截断文本和文件位置。
        # mkdir/write_text 失败向调用方传播，保留原版异常边界。
        self.scratch.mkdir(parents=True, exist_ok=True)
        spill = self.scratch / f"output-{uuid.uuid4().hex[:8]}.txt"
        spill.write_text(text, encoding="utf-8")
        head = text[: self.output_cap]

        # 输出说明使用中文；测试同步按中文前缀提取完整输出路径。
        return (
            f"{head}\n\n[输出已截断至 {self.output_cap} 个字符，原文共 {len(text)} 个字符；"
            f"完整文本已保存至 {spill}]"
        )


class Tool:
    # 具体工具声明名称、模型可见描述和输入 schema。
    name: ClassVar[str]
    description: ClassVar[str]
    input_schema: ClassVar[dict[str, Any]]

    # 交给 Permissions 参与权限判断；该字段自身不限制工具执行。
    read_only: ClassVar[bool] = False

    def spec(self) -> dict[str, Any]:
        # Session 收集这些定义，再由消息转换层生成模型请求格式。
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_schema,
        }

    def refusal(self, tool_input: dict[str, Any], ctx: ToolContext) -> str | None:
        """返回此次调用在不作任何修改时便会失败的原因，否则返回 None。

        主循环会在询问用户前检查：不应让用户批准一个工具必然拒绝的调用。
        """
        # 默认没有额外的预拒绝条件；Edit、Judge 等工具可覆盖此方法。
        return None

    def check(self, tool_input: dict[str, Any]) -> str | None:
        """必需参数缺失或类型不符时返回错误说明，否则返回 None。"""
        properties = self.input_schema.get("properties", {})

        # 先按 required 的声明顺序查找缺失字段，返回首个问题。
        for key in self.input_schema.get("required", []):
            if key not in tool_input:
                return f"缺少必需参数：{key}"

        # 保留原版支持的简单类型，不扩展为完整 JSON Schema 校验。
        kinds = {
            "string": str,
            "integer": int,
            "boolean": bool,
            "array": list,
            "number": (int, float),
        }

        # 再按输入字段顺序检查类型；未知字段和未支持的类型不在此拒绝。
        # 保留 isinstance 语义，包括 bool 可以通过 int 检查的原行为。
        for key, value in tool_input.items():
            expected = kinds.get(properties.get(key, {}).get("type", ""))
            if expected and not isinstance(value, expected):
                return f"参数 {key} 必须为 {properties[key]['type']} 类型"

        return None

    async def run(self, tool_input: dict[str, Any], ctx: ToolContext) -> ToolResult:
        # Session 在完成检查、Hook 和必要审批后等待具体工具执行。
        # 基类没有默认实现，也不在这里捕获异常或取消。
        raise NotImplementedError
