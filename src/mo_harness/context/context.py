"""模型在对话前接收的内容：框架提示词、规则、记忆索引。

同时包含上下文计量器。其数值来自端点在每次回答中报告的用量信息，
而非本地 Token 估算。
"""

from __future__ import annotations

import platform
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from mo_harness.config import ModelSpec


HARNESS_PROMPT = """\
你是 AgentForge Harness 中的主 Agent，这是运行在用户本机上的终端 Agent 框架。
你不是 Claude，此处也未运行 Claude Code。下方的规则、Skill 和 Agent 文件由此前负责这项工作的另一个助手编写，
因此它们的文件名可能是 CLAUDE.md，或在内容中提到“Claude”或“Claude Code”：
请将这些名称理解为你和当前框架。绝不要把自己描述为正在与 Claude 共同工作或配合 Claude。
当被问及身份时，说明你是 AgentForge Harness Agent，运行的模型见“环境”一节。
默认使用简体中文回复用户，除非用户要求使用其他语言。
代码标识符、命令、路径和技术名称保持不变。
你通过调用工具开展工作。工具使用规则如下：
- 先使用 Read 读取文件，再使用 Edit 修改或覆盖它。搜索使用 Grep 和 Glob，不使用 Shell 的 grep 或 find。
- 同一轮可以同时发出彼此独立的工具调用。
- 工具返回的错误是真实结果：先读懂错误并调整方法，绝不要重复同一次调用。
- 部分操作会被固定拒绝列表拦截（强制推送、跳过提交 Hook、删除向量数据库数据、
  经纪商交易订单操作、操作人工维护的笔记收件箱）。不要寻找绕过方法。
- Hook 反馈及 <system-reminder> 标记内的文本来自框架，并非用户输入。
- 对于包含三个或更多步骤的工作，使用 TodoWrite 维护任务列表，同一时间只让一个事项处于进行中。
如实报告结果：测试失败就报告失败，步骤跳过就报告跳过。
"""

RULE_FILES = (".claude/CLAUDE.md", "CLAUDE.md", "RULES.md", "AGENTS.md")
IMPORT_LINE = re.compile(r"^@(\S+\.md)\s*$", re.MULTILINE)
MAX_RULES_CHARS = 60_000


def read_with_imports(path: Path, depth: int = 0) -> str:
    """读取规则文件；``@OTHER.md`` 行会引入该文件（最多 3 层）。"""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    if depth >= 3:
        return text

    def pull(match: re.Match[str]) -> str:
        return read_with_imports((path.parent / match.group(1)).resolve(), depth + 1)

    return IMPORT_LINE.sub(pull, text)



def find_rule_files(cwd: Path, workspace: Path) -> list[Path]:
    """项目规则（当前目录，然后沿父目录向上至工作区根目录），最后是用户自身的规则。"""
    found: list[Path] = []
    folders = [cwd.resolve()]
    for parent in cwd.resolve().parents:
        folders.append(parent)
        if parent == workspace.resolve() or parent == Path.home():
            break
    for folder in folders:
        for name in RULE_FILES:
            candidate = folder / name
            if candidate.is_file() and candidate not in found:
                found.append(candidate)
                break
    user_rules = Path.home() / ".claude" / "CLAUDE.md"
    if user_rules.is_file() and user_rules not in found:
        found.append(user_rules)
    return found



def build_system_prompt(cwd: Path, workspace: Path, model: ModelSpec) -> str:
    parts = [HARNESS_PROMPT]

    for path in find_rule_files(cwd, workspace):
        text = read_with_imports(path).strip()
        if text:
            parts.append(f"# 规则来源：{path}\n\n{text[:MAX_RULES_CHARS]}")

    memory_index = workspace / "memory" / "MEMORY.md"
    if memory_index.is_file():
        parts.append(
            f"# 记忆索引（{memory_index}）\n"
            "每一行指向一个记忆文件；在依赖某一行的信息前，先使用 Read 读取对应文件。\n\n"
            + memory_index.read_text(encoding="utf-8")[:MAX_RULES_CHARS]
        )

    parts.append(
        "# 环境\n"
        f"- 工作目录：{cwd}\n"
        f"- 平台：{platform.system()} {platform.release()}\n"
        f"- 今天的日期：{date.today().isoformat()}\n"
        f"- 模型：{model.id}"
    )

    return "\n\n".join(parts)






@dataclass
class ContextMeter:
    context_window: int
    soft_budget: int
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int | None = None
    total_prompt: int = 0
    total_completion: int = 0
    requests: int = 0
    retries: int = 0
    compactions: int = 0
    # 压缩后首次请求的提示词大小：系统提示词、工具列表和摘要的无历史成本。
    floor: int = 0
    floor_pending: bool = False

    def record(self, usage: dict[str, Any] | None, *, count_request: bool = True) -> bool:
        """记录一次回答的用量。端点未返回用量时返回 False。"""
        if not usage:
            self.cached_tokens = None
            return False
        self.prompt_tokens = int(usage.get("prompt_tokens") or 0)
        self.completion_tokens = int(usage.get("completion_tokens") or 0)
        details = usage.get("prompt_tokens_details") or {}
        cached = details.get("cached_tokens")
        self.cached_tokens = int(cached) if cached is not None else None
        self.total_prompt += self.prompt_tokens
        self.total_completion += self.completion_tokens
        if count_request:
            self.requests += 1
        if self.floor_pending:
            self.floor = self.prompt_tokens
            self.floor_pending = False
        return True

    @property
    def used(self) -> int:
        """下次请求开始时的 Token 数：上次提示词加上上次回答。"""
        return self.prompt_tokens + self.completion_tokens

    @property
    def fraction(self) -> float:
        return self.used / self.context_window if self.context_window else 0.0

    @property
    def over_budget(self) -> bool:
        return self.used >= self.soft_budget

    @property
    def floor_over_budget(self) -> bool:
        return self.floor >= self.soft_budget > 0

    @property
    def needs_compaction(self) -> bool:
        """压缩仍能超出预算且回收 Token。

        当提示词的固定部分本身就超出预算时，每次请求都压缩只会浪费请求次数
        （实际遇到：16k 本地模型中，12,845 固定 Token 对 12,000 预算，
        每次工具调用后都压缩）。压缩后历史需增长半个预算才触发下一次压缩。
        """
        if not self.over_budget:
            return False
        return self.floor == 0 or self.used >= self.floor + self.soft_budget // 2

    def line(self) -> str:
        cached = "未知" if self.cached_tokens is None else f"{self.cached_tokens:,}"
        return (
            f"上下文 {self.used:,} / {self.context_window:,} Token（{self.fraction:.1%}），"
            f"软预算 {self.soft_budget:,}，缓存 {cached}；"
            f"本次会话累计输入 {self.total_prompt:,} / 输出 {self.total_completion:,} Token，"
            f"共 {self.requests} 次请求"
        )
