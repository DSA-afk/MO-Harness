"""ToolSearch：当模型需要时加载延迟 MCP 工具的完整定义。

小上下文模型无法在每次请求中携带所有 MCP 工具的定义
（2026-10-05 时 146 个工具约 30,000 Token）。此时会话仅发送其名称，
在此工具的描述中，模型按需加载所需工具。已加载的工具在会话剩余请求中保留。
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

from mo_harness.tools.base import Tool, ToolContext, ToolResult


class ToolSearch(Tool):
    name = "ToolSearch"
    input_schema = {  # noqa: RUF012
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": (
                    '"select:NAME1,NAME2" 精确加载这些工具；'
                    "其他文本按工具名称和描述进行关键词搜索"
                ),
            },
            "max_results": {
                "type": "integer",
                "description": "仅用于关键词搜索（默认 5）",
            },
        },
        "required": ["query"],
    }
    read_only = True

    def __init__(
        self,
        deferred: Callable[[], dict[str, Tool]],
        loaded: set[str],
    ) -> None:
        # deferred 每次返回当前仍需延迟加载的工具。
        # loaded 与 Session 共享，保留传入集合的对象身份。
        self._deferred = deferred
        self.loaded = loaded

    @property
    def description(self) -> str:  # type: ignore[override]
        # 动态读取并排序名称，使模型看到当前可加载的工具列表。
        names = sorted(self._deferred())
        return (
            "以下工具已存在，但其定义尚未加载。"
            "调用前请先通过本工具加载定义，从下一步起即可调用。"
            "延迟工具：\n" + "\n".join(names)
        )

    async def run(
        self,
        tool_input: dict[str, Any],
        ctx: ToolContext,
    ) -> ToolResult:
        deferred = self._deferred()
        query = str(tool_input["query"]).strip()

        if query.startswith("select:"):
            # 精确选择保留输入顺序和重复项，并分别记录存在与缺失的名称。
            # 此分支沿用原版行为，不使用 max_results。
            wanted = [
                n.strip()
                for n in query[len("select:") :].split(",")
                if n.strip()
            ]
            found = [n for n in wanted if n in deferred]
            missing = [n for n in wanted if n not in deferred]
        else:
            # 缺省或零值回退为 5；保留 int 转换及 Python 切片语义。
            limit = int(tool_input.get("max_results") or 5)
            found = _rank(query, deferred)[:limit]
            missing = []

        if not found:
            return ToolResult(
                f"没有延迟工具匹配 {query!r}",
                True,
            )

        # 先更新共享集合，再生成完整工具定义，顺序保持冻结原版。
        # 后续 spec 调用若抛出异常，异常传播且集合更新已经发生。
        self.loaded.update(found)
        specs = [deferred[n].spec() for n in found]

        # 精确选择部分成功时，返回已找到的定义并附上缺失名称。
        note = (
            f"\n未找到：{', '.join(missing)}"
            if missing
            else ""
        )

        # 保留原版 JSON 参数；完整结果直接作为工具文本返回。
        return ToolResult(
            f"已加载 {len(found)} 个工具：\n"
            f"{json.dumps(specs, indent=1)}{note}"
        )


def _rank(query: str, tools: dict[str, Tool]) -> list[str]:
    # 沿用原版的小写 ASCII 字母和数字分词，不增加中文分词或去重。
    words = [
        w
        for w in re.split(r"[^a-z0-9]+", query.lower())
        if w
    ]
    scored = []

    for name, tool in tools.items():
        lowered = name.lower()
        text = f"{lowered} {tool.description.lower()}"

        # 每个命中名称的词计 3 分，仅命中描述的词计 1 分。
        score = sum(
            3 if w in lowered else 1
            for w in words
            if w in text
        )
        if score:
            scored.append((-score, name))

    # 负分使高分排在前面；同分时按工具名称排序。
    return [name for _, name in sorted(scored)]