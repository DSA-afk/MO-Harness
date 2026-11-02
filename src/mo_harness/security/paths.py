"""统一工具路径解析、规则匹配文本和目录归属判断。"""

from __future__ import annotations

from pathlib import Path


def resolve_path(raw: str, base: Path) -> Path:
    """将工具输入解析为基于 base 的绝对路径。"""
    # 展开 ~；绝对路径会覆盖 base，相对路径则拼接到 base。
    candidate = Path(raw).expanduser()

    # 解析父目录及可解析的链接，但允许目标尚不存在，供 Write 使用。
    # 不创建文件，不决定权限；解析异常交给调用方处理。
    return (base / candidate).resolve()


def path_rule_forms(target: Path) -> tuple[str, str]:
    """提供同一路径用于正则匹配的两种文本形式。"""
    # 原生表示兼容已有自定义规则；正斜杠表示匹配内置凭证规则。
    # 不修改实际路径，也不自行转换大小写。
    return str(target), target.as_posix()


def is_within(target: Path, root: Path) -> bool:
    """判断已解析的绝对 target 是否等于 root 或位于其内部。"""
    try:
        # 按路径组成部分判断，避免把 project-copy 当成 project 内部。
        # 不同盘符或不同目录树会抛出 ValueError。
        target.relative_to(root)
    except ValueError:
        return False
    return True