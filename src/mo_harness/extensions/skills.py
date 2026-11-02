"""Skill（``<folder>/SKILL.md``）和命令文件（``commands/<name>.md``）。

两者使用 Claude Code 和 Qwen Code 共享的布局：``---`` 前置元数据块包含
``name`` 和 ``description``，然后是指令。系统提示词按名称和描述列出每个 Skill；
仅当模型调用 ``Skill`` 工具或用户输入 ``/name`` 时，正文才进入对话。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mo_harness.config import workspace_root
from mo_harness.tools.base import Tool, ToolContext, ToolResult

FRONTMATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?", re.DOTALL)
MAX_DESCRIPTION = 600
# 内置剧本与本模块保持相邻；迁移后对应 extensions/playbooks。
PLAYBOOKS = Path(__file__).parent / "playbooks"


def split_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """仅顶层 ``key: value`` 对；折叠和引号值被展平。"""
    # 只识别位于开头的元数据块；没有匹配时原样返回正文。
    match = FRONTMATTER.match(text)
    if not match:
        return {}, text
    fields: dict[str, str] = {}
    key = ""
    for line in match.group(1).splitlines():
        pair = re.match(r"^([A-Za-z][\w-]*):\s*(.*)$", line)
        if pair:
            key, value = pair.group(1), pair.group(2).strip()
            fields[key] = "" if value in (">", "|", ">-", "|-") else value.strip("'\"")
        elif key and line.startswith((" ", "\t")):
            # 缩进行合并到最近的字段，以空格拼接，保留原版简易解析规则。
            fields[key] = f"{fields[key]} {line.strip()}".strip()
    return fields, text[match.end() :]


@dataclass
class Skill:
    name: str
    description: str
    path: Path

    def body(self) -> str:
        # 使用时重新读文件，不缓存正文；读取异常交给调用方处理。
        return split_frontmatter(self.path.read_text(encoding="utf-8"))[1].strip()

def skill_roots(cwd: Path, extra: list[str]) -> list[tuple[str, Path]]:
    """(前缀, 文件夹) 对。额外条目为 ``文件夹`` 或 ``前缀=文件夹``。"""
    # 根目录按优先级排列；具体重名处理由 load_skills 的 setdefault 完成。
    roots = [
        ("", cwd / ".claude" / "skills"),
        ("", workspace_root() / ".claude" / "skills"),
        ("", Path.home() / ".claude" / "skills"),
    ]
    for entry in extra:
        # 按最后一个等号拆分；没有等号时 prefix 为空，folder 是整个条目。
        prefix, _, folder = entry.rpartition("=")
        roots.append((prefix, Path(folder).expanduser()))
    roots.append(("", PLAYBOOKS))  # 内置剧本最后加载，同名外部 Skill 优先。
    return roots


def load_skills(
    roots: list[tuple[str, Path]], exclude: list[str] | None = None
) -> dict[str, Skill]:
    """首先定义名称的根目录胜出，因此项目 Skill 覆盖用户 Skill。

    全名或去掉前缀的名称在 ``exclude`` 中的 Skill 被排除。
    """
    excluded = set(exclude or ())
    skills: dict[str, Skill] = {}
    for prefix, root in roots:
        if not root.is_dir():
            continue
        # 只查看根目录的直接子项，不递归发现 Skill。
        for folder in sorted(root.iterdir()):
            path = folder / "SKILL.md"
            if not path.is_file():
                continue
            try:
                fields, _ = split_frontmatter(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError):
                # 单个文件读取失败时跳过；目录枚举异常不在此捕获。
                continue
            name = fields.get("name") or folder.name
            if name in excluded or (prefix and f"{prefix}:{name}" in excluded):
                continue
            name = f"{prefix}:{name}" if prefix else name
            # 首个同名定义保留；这里只保存元数据和路径。
            skills.setdefault(name, Skill(name, fields.get("description", ""), path))
    return skills


def skills_prompt(skills: dict[str, Skill]) -> str:
    # Session 用此摘要构造系统提示词，此时不加入完整正文。
    if not skills:
        return ""
    rows = [f"- {s.name}: {s.description[:MAX_DESCRIPTION]}" for s in skills.values()]
    return (
        "# 技能\n"
        "Skill 是针对一类任务的指令集合。当任务匹配下列某个 Skill 时，"
        "先使用它的名称调用 Skill 工具，再遵循工具返回的指令。\n\n"
        + "\n".join(rows)
    )


class SkillTool(Tool):
    name = "Skill"
    description = "按名称加载 Skill 的指令。可用名称列在“技能”部分。"
    input_schema = {  # noqa: RUF012
        "type": "object",
        "properties": {
            "skill": {"type": "string"},
            "args": {"type": "string", "description": "传给 Skill 的可选参数"},
        },
        "required": ["skill"],
    }
    read_only = True

    def __init__(self, skills: dict[str, Skill]) -> None:
        # 保存 Session 传入的字典对象，供后续按名称查找。
        self.skills = skills

    async def run(self, tool_input: dict[str, Any], ctx: ToolContext) -> ToolResult:
        # 仅移除开头的斜杠，不额外去空白或改变名称大小写。
        name = str(tool_input["skill"]).lstrip("/")
        skill = self.skills.get(name)
        if skill is None:
            return ToolResult(f"未知 Skill {name}；可用：{', '.join(self.skills)}", True)
        try:
            body = skill.body()
        except (OSError, UnicodeDecodeError) as exc:
            # 保留原异常详情，只翻译框架生成的说明前缀。
            return ToolResult(f"无法读取 {skill.path}: {exc}", True)
        args = str(tool_input.get("args") or "")
        head = f"Skill 目录：{skill.path.parent}\n"
        if args:
            head += f"参数：{args}\n"
        # 参数作为说明附在正文前，不在 Skill 正文中做占位符替换。
        # 超长输出交给 ctx.cap；其文件写入异常仍向外传播。
        return ToolResult(ctx.cap(f"{head}\n{body}"))


# -------------------------------------------------------------- 命令文件

@dataclass
class Command:
    name: str
    description: str
    path: Path

    def render(self, arguments: str) -> str:
        """发送给模型的提示词：替换 ``$ARGUMENTS`` 和 ``$1``..``$9``。"""
        # 使用时重新读取正文；这里不捕获读取异常。
        body = split_frontmatter(self.path.read_text(encoding="utf-8"))[1].strip()
        words = arguments.split()
        # 在替换前记录是否存在占位符，决定是否需要在末尾追加参数。
        used = "$ARGUMENTS" in body or re.search(r"\$[1-9]", body) is not None
        body = body.replace("$ARGUMENTS", arguments)
        # 按原版顺序继续替换位置参数；缺失的位置替换为空字符串。
        body = re.sub(
            r"\$([1-9])", lambda m: words[int(m[1]) - 1] if int(m[1]) <= len(words) else "", body
        )
        if arguments and not used:
            body += f"\n\n参数：{arguments}"
        return body


def command_roots(cwd: Path) -> list[Path]:
    # 自定义命令使用项目、工作区和用户三个根目录。
    return [
        cwd / ".claude" / "commands",
        workspace_root() / ".claude" / "commands",
        Path.home() / ".claude" / "commands",
    ]


def load_commands(roots: list[Path]) -> dict[str, Command]:
    commands: dict[str, Command] = {}
    for root in roots:
        if not root.is_dir():
            continue
        # 命令递归发现；例如 review/api.md 对应名称 review:api。
        for path in sorted(root.rglob("*.md")):
            relative = path.relative_to(root).with_suffix("")
            name = ":".join(relative.parts)
            try:
                fields, body = split_frontmatter(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError):
                continue
            # 没有非空 description 时，用正文首个非空行生成说明。
            first_line = next(
                (row.strip("# ").strip() for row in body.splitlines() if row.strip()), ""
            )
            commands.setdefault(name, Command(name, fields.get("description") or first_line, path))
    return commands
