"""文件工具：Read、Write、Edit、Glob、Grep。

名称和参数名与 Claude Code 一致，因为 Hook 匹配器如 ``Write|Edit`` 和
读取 ``tool_input.file_path`` 的 Hook 脚本依赖它们。Grep 是原生 Python 实现：
工作区 Hook 会重写 Shell ``grep``，其输出在该重写下会少计。
"""

from __future__ import annotations

import fnmatch
import os
import re
from pathlib import Path
from typing import Any

from mo_harness.tools.base import Tool, ToolContext, ToolResult

# Glob 和 Grep 跳过这些目录，保留原版集合。
SKIP_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    "__pycache__",
    ".ruff_cache",
    ".pytest_cache",
}
MAX_READ_LINES = 2000
MAX_LINE_CHARS = 2000


class Read(Tool):
    name = "Read"
    description = (
        "读取文本文件并返回带行号的内容。"
        "读取大文件的部分内容时使用 offset 和 limit。"
    )
    input_schema = {  # noqa: RUF012
        "type": "object",
        "properties": {
            "file_path": {
                "type": "string",
                "description": "待读取文件的路径",
            },
            "offset": {
                "type": "integer",
                "description": "返回内容的起始行号，从 1 开始",
            },
            "limit": {
                "type": "integer",
                "description": "返回的行数",
            },
        },
        "required": ["file_path"],
    }
    read_only = True

    async def run(self, tool_input: dict[str, Any], ctx: ToolContext) -> ToolResult:
        # 工具接收参数字典，共享上下文负责把路径解析为规范路径。
        path = ctx.resolve(tool_input["file_path"])
        if path.is_dir():
            return ToolResult(f"{path} 是目录，请使用 Glob 或 Bash ls 查看", True)

        # 原版先读取完整文件，再选择需要返回的行。
        # 无法解码的字节使用替换字符；仅在此处理这两种文件访问异常。
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            return ToolResult(f"文件不存在：{path}", True)
        except PermissionError:
            return ToolResult(f"无权访问：{path}", True)

        # 读取成功即记录为已读，即使本次只返回部分内容或空范围。
        # 后续 Write、Edit 使用同一个集合检查已读状态。
        ctx.read_files.add(path)
        lines = text.splitlines()
        start = max(int(tool_input.get("offset") or 1), 1)
        count = int(tool_input.get("limit") or MAX_READ_LINES)
        chosen = lines[start - 1 : start - 1 + count]
        if not chosen:
            return ToolResult(f"（该范围内无内容：文件共 {len(lines)} 行）")

        # 行号从文件中的实际位置开始；单行显示长度保持原版上限。
        body = "\n".join(
            f"{number:>6}\t{line[:MAX_LINE_CHARS]}"
            for number, line in enumerate(chosen, start)
        )
        left = len(lines) - (start - 1 + len(chosen))
        if left > 0:
            body += f"\n[另有 {left} 行；请使用 offset={start + len(chosen)} 继续读取]"

        # 统一限制返回文本长度；超长结果由上下文保存完整输出。
        return ToolResult(ctx.cap(body))



class Write(Tool):
    name = "Write"
    description = (
        "创建文件或替换其全部内容。"
        "覆盖已有文件前必须先使用 Read 读取。"
    )
    input_schema = {  # noqa: RUF012
        "type": "object",
        "properties": {
            "file_path": {"type": "string"},
            "content": {"type": "string"},
        },
        "required": ["file_path", "content"],
    }

    async def run(self, tool_input: dict[str, Any], ctx: ToolContext) -> ToolResult:
        path = ctx.resolve(tool_input["file_path"])

        # 已有文件必须先读；新文件可以直接创建。
        # 此检查发生在实际执行时，不为 Write 新增 refusal 覆盖。
        if path.exists() and path not in ctx.read_files:
            return ToolResult(f"{path} 已存在，请先使用 Read 读取，再覆盖", True)

        try:
            # 受管理路径先保存原始字节；普通路径仍由上下文直接写入。
            ctx.write_text(path, tool_input["content"], create_parents=True)
        except OSError as exc:
            return ToolResult(f"无法写入 {path}：{exc}", True)

        # 成功写入后登记为已读，后续可继续编辑该文件。
        ctx.read_files.add(path)
        return ToolResult(f"已写入 {len(tool_input['content'])} 字符至 {path}")


class Edit(Tool):
    name = "Edit"
    description = (
        "替换文件中的精确字符串。除非 replace_all 为 true，"
        "否则 old_string 必须只出现一次。必须先使用 Read 读取文件。"
    )
    input_schema = {  # noqa: RUF012
        "type": "object",
        "properties": {
            "file_path": {"type": "string"},
            "old_string": {"type": "string"},
            "new_string": {"type": "string"},
            "replace_all": {"type": "boolean"},
        },
        "required": ["file_path", "old_string", "new_string"],
    }

    def _read_for_edit(
        self, tool_input: dict[str, Any], ctx: ToolContext,
    ) -> tuple[Path, str, int] | str:
        # 预检与执行使用相同规则。成功返回路径、原文及匹配数，失败返回拒绝原因。
        path = ctx.resolve(tool_input["file_path"])
        old, new = tool_input["old_string"], tool_input["new_string"]
        if not path.is_file():
            return f"文件不存在：{path}"
        if path not in ctx.read_files:
            return f"编辑前请先使用 Read 读取 {path}"
        if old == new:
            return "old_string 与 new_string 内容相同"

        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            return f"无法读取 {path}：{exc}"

        found = text.count(old)
        if found == 0:
            return (
                "文件中未找到 old_string，内容可能已发生变化。"
                "请重新使用 Read 读取，并复制当前的准确文本"
            )
        if found > 1 and not tool_input.get("replace_all"):
            return f"old_string 匹配到 {found} 处，请补充上下文或设置 replace_all"
        return path, text, found

    def refusal(self, tool_input: dict[str, Any], ctx: ToolContext) -> str | None:
        # 审批前只返回拒绝原因，批准后执行时会读取当时的文件版本。
        checked = self._read_for_edit(tool_input, ctx)
        return checked if isinstance(checked, str) else None

    async def run(self, tool_input: dict[str, Any], ctx: ToolContext) -> ToolResult:
        checked = self._read_for_edit(tool_input, ctx)
        if isinstance(checked, str):
            return ToolResult(checked, True)
        path, text, found = checked
        old, new = tool_input["old_string"], tool_input["new_string"]

        try:
            # 用通过唯一性检查的文本替换，并把同一版本交给受管写入器核对。
            ctx.write_text(path, text.replace(old, new), source_text=text)
        except OSError as exc:
            return ToolResult(f"无法写入 {path}：{exc}", True)
        return ToolResult(f"已替换 {path} 中的 {found} 处匹配")


def _walk(root: Path):
    # 原位调整 dirs，控制 os.walk 后续遍历范围与目录顺序。
    for folder, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in sorted(files):
            yield Path(folder) / name


class Glob(Tool):
    name = "Glob"
    description = (
        "列出匹配 **/*.py 等 glob 模式的文件，按修改时间从新到旧排序。"
    )
    input_schema = {
        "type": "object",
        "properties": {
            "pattern": {"type": "string"},
            "path": {
                "type": "string",
                "description": "搜索目录，默认为 cwd",
            },
        },
        "required": ["pattern"],
    }
    read_only = True

    async def run(self, tool_input: dict[str, Any], ctx: ToolContext) -> ToolResult:
        root = ctx.resolve(tool_input.get("path") or ".")
        if not root.is_dir():
            return ToolResult(f"目标不是目录：{root}", True)

        check_path = ctx.search_path_allowed
        if check_path is None:
            return ToolResult("搜索权限检查器未配置，无法执行搜索。", True)

        matches: list[Path] = []
        skipped = False
        for path in root.glob(tool_input["pattern"]):
            # 先检查权限和范围，再探测文件及读取排序所需元数据。
            if not check_path(self.name, path, root):
                skipped = True
                continue
            if SKIP_DIRS.intersection(path.relative_to(root).parts):
                continue
            if path.is_file():
                matches.append(path)

        # 保留原来的修改时间排序和最多 1000 个文件的上限。
        matches.sort(key=lambda path: path.stat().st_mtime, reverse=True)
        text = "\n".join(str(path) for path in matches[:1000]) or "未找到匹配文件"
        if skipped:
            # 不输出受限路径名称，但告知结果经过权限过滤。
            text += "\n[已跳过受限路径，结果仅包含允许访问的文件。]"
        return ToolResult(ctx.cap(text))


class Grep(Tool):
    name = "Grep"
    description = (
        "使用 Python 正则表达式搜索文件内容。output_mode："
        "files_with_matches（默认）、content（path:line:text 格式）或 count。"
    )
    input_schema = {  # noqa: RUF012
        "type": "object",
        "properties": {
            "pattern": {"type": "string"},
            "path": {
                "type": "string",
                "description": "文件或目录，默认为 cwd",
            },
            "glob": {
                "type": "string",
                "description": "只搜索文件名匹配此模式的文件",
            },
            "output_mode": {"type": "string"},
            "case_insensitive": {"type": "boolean"},
            "head_limit": {"type": "integer"},
        },
        "required": ["pattern"],
    }
    read_only = True

    async def run(self, tool_input: dict[str, Any], ctx: ToolContext) -> ToolResult:
        # 正则错误转换为工具错误结果，不使整个工具批次直接崩溃。
        try:
            flags = re.IGNORECASE if tool_input.get("case_insensitive") else 0
            regex = re.compile(tool_input["pattern"], flags)
        except re.error as exc:
            return ToolResult(f"正则表达式无效：{exc}", True)

        root = ctx.resolve(tool_input.get("path") or ".")
        if not root.exists():
            return ToolResult(f"路径不存在：{root}", True)

        mode = tool_input.get("output_mode") or "files_with_matches"
        if mode not in ("files_with_matches", "content", "count"):
            return ToolResult(f"未知 output_mode：{mode}", True)

        # 保留前面的正则、路径存在性及输出模式检查。
        check_path = ctx.search_path_allowed
        if check_path is None:
            return ToolResult("搜索权限检查器未配置，无法执行搜索。", True)
        skipped = False

        name_glob = tool_input.get("glob")
        limit = int(tool_input.get("head_limit") or 500)
        out: list[str] = []

        # 单文件直接搜索；目录则使用排除指定目录的有序遍历。
        for path in [root] if root.is_file() else _walk(root):
            if name_glob and not fnmatch.fnmatch(path.name, name_glob):
                continue
            # 必须在打开文件前检查，不能读取后再过滤输出。
            if not check_path(self.name, path, root):
                skipped = True
                continue
            hits = _search_file(path, regex)
            if not hits:
                continue

            if mode == "files_with_matches":
                out.append(str(path))
            elif mode == "count":
                out.append(f"{path}:{len(hits)}")
            else:
                out.extend(f"{path}:{number}:{line}" for number, line in hits)

            # 上限针对输出条目；保留原版停止时机和附加提示。
            if len(out) >= limit:
                out = out[:limit] + [f"[已达到 head_limit={limit}，停止搜索]"]
                break

        text = "\n".join(out) if out else "未找到匹配内容"
        if skipped:
            text += "\n[已跳过受限路径，结果仅包含允许访问的文件。]"
        return ToolResult(ctx.cap(text))


def _search_file(path: Path, regex: re.Pattern[str]) -> list[tuple[int, str]]:
    try:
        # 先检查文件开头的零字节，跳过按原规则识别出的二进制文件。
        with path.open("rb") as handle:
            if b"\0" in handle.read(2048):
                return []
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        # 不可读取的单个文件不终止整个搜索。
        return []

    # 使用完整行匹配，命中后才截断显示文本；行号从 1 开始。
    return [
        (number, line[:MAX_LINE_CHARS])
        for number, line in enumerate(text.splitlines(), 1)
        if regex.search(line)
    ]
