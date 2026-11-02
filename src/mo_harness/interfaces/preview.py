"""前端关于文件的展示：编辑会产生的变更、文件夹、文件。

``preview_change`` 在不触碰磁盘的情况下计算 Write 或 Edit 的结果，
因此用户审批的是差异而非 JSON 块。浏览辅助函数仅对项目目录内的路径作答。
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mo_harness.tools.base import ToolContext
from mo_harness.tools.files import SKIP_DIRS

MAX_VIEW_BYTES = 1_000_000
MAX_DIFF_LINES = 2_000


@dataclass
class Change:
    # 保存展示路径、修改前后文本，以及是否为新文件。
    # Web 会将这些字段序列化；字段名保持原版。
    path: str
    before: str
    after: str
    is_new: bool

    def unified(self) -> str:
        # 生成统一差异格式；新文件使用 /dev/null 作为原文件名。
        rows = list(
            difflib.unified_diff(
                self.before.splitlines(keepends=True),
                self.after.splitlines(keepends=True),
                fromfile="/dev/null" if self.is_new else f"a/{self.path}",
                tofile=f"b/{self.path}",
            )
        )

        # 截取前 MAX_DIFF_LINES 行，并为缺少换行符的行补上换行。
        text = "".join(
            row if row.endswith("\n") else row + "\n"
            for row in rows[:MAX_DIFF_LINES]
        )
        if len(rows) > MAX_DIFF_LINES:
            text += (
                f"[差异已截断至 {MAX_DIFF_LINES} 行，"
                f"原差异共 {len(rows)} 行]\n"
            )
        return text


def preview_change(
    tool_name: str, tool_input: dict[str, Any], ctx: ToolContext
) -> Change | None:
    """返回 Write 或 Edit 将产生的变更；无法推演时返回 None。"""
    # 审批界面只为这两类文件修改生成差异。
    if tool_name not in ("Write", "Edit") or not tool_input.get("file_path"):
        return None

    # 使用会话工具上下文解析路径；权限判断仍由原调用链负责。
    path = ctx.resolve(str(tool_input["file_path"]))

    # 项目内尽量显示相对路径，项目外保留完整路径。
    try:
        shown = str(path.relative_to(ctx.cwd))
    except ValueError:
        shown = str(path)

    # 读取旧内容用于比较，不执行写入。
    before = ""
    if path.is_file():
        try:
            before = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None

    if tool_name == "Write":
        # Write 的结果是整体替换；不存在的目标标记为新文件。
        return Change(
            shown, before, str(tool_input.get("content") or ""), not path.exists()
        )

    # Edit 按原版规则整理替换文本，再检查匹配数量。
    old, new = (
        str(tool_input.get("old_string") or ""),
        str(tool_input.get("new_string") or ""),
    )
    found = before.count(old) if old else 0

    # 无匹配，或多处匹配却未允许全部替换时，不生成预览。
    # 具体拒绝原因由工具自身的检查提供。
    if found == 0 or (found > 1 and not tool_input.get("replace_all")):
        return None

    # 唯一匹配时替换一处；允许多处匹配时替换全部。
    return Change(shown, before, before.replace(old, new), False)


class OutsideProject(Exception):
    pass


def inside(root: Path, relative: str) -> Path:
    """解析 root 下的路径；符号链接和 .. 均不得指向项目外。"""
    # resolve 会处理 .. 和符号链接，再依据解析后的路径检查归属。
    path = (root / relative).resolve()
    if path != root.resolve() and root.resolve() not in path.parents:
        raise OutsideProject(relative)
    return path


def list_dir(root: Path, relative: str = "") -> list[dict[str, Any]]:
    # 先检查项目边界；OutsideProject 交由界面调用方处理。
    folder = inside(root, relative)
    if not folder.is_dir():
        return []

    entries = []

    # 文件夹优先，同类条目按忽略大小写的名称排序。
    for child in sorted(
        folder.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())
    ):
        if child.name in SKIP_DIRS:
            continue

        # 跳过指向项目外的符号链接，以及无法形成相对路径的条目。
        try:
            inside(root, str(child.relative_to(root)))
        except (OutsideProject, ValueError):
            continue

        # Web 文件浏览器消费这些原版字段。
        entries.append(
            {
                "name": child.name,
                "path": str(child.relative_to(root)),
                "dir": child.is_dir(),
            }
        )
    return entries


def read_file(root: Path, relative: str) -> dict[str, Any]:
    # 项目外路径仍抛出 OutsideProject，不转成普通文件错误。
    path = inside(root, relative)
    if not path.is_file():
        return {"path": relative, "error": "目标不是文件"}

    # 按磁盘字节数限制文件浏览大小；等于上限时允许读取。
    size = path.stat().st_size
    if size > MAX_VIEW_BYTES:
        return {"path": relative, "error": f"文件大小 {size:,} 字节；预览上限为 1 MB"}

    # 成功返回 content；读取失败返回 error，供界面展示。
    # stat 位于此 try 外，保持原版异常传播边界。
    try:
        return {"path": relative, "content": path.read_text(encoding="utf-8")}
    except UnicodeDecodeError:
        return {"path": relative, "error": "二进制文件，无法显示文本预览"}
    except OSError as exc:
        return {"path": relative, "error": str(exc)}