"""版本化迁移定义及 SQL 包资源加载。

这里只读取和组织迁移，不连接数据库，也不提交事务。
数据库执行器继续逐条执行 Migration.statements。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass, field
from importlib.resources import files
from textwrap import indent


class MigrationError(RuntimeError):
    """迁移资源缺失，或内容不符合加载与兼容约定。"""


@dataclass(frozen=True, slots=True)
class Migration:
    version: int
    name: str
    statements: tuple[str, ...]
    checksum: str = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        # 迁移定义不可变，加载时算一次；数据库每次读写仍与库内历史逐项比对。
        body = json.dumps(
            {
                "version": self.version,
                "name": self.name,
                "statements": self.statements,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        object.__setattr__(self, "checksum", hashlib.sha256(body.encode("utf-8")).hexdigest())


# 显式登记版本，不自动扫描并执行目录中的任意 SQL 文件。
# 已应用的版本保持冻结；后续迁移按版本追加。
_MIGRATION_FILES = (
    (1, "initial_tasks", "0001_initial_tasks.sql"),
    (2, "task_events_and_outbox", "0002_task_events_and_outbox.sql"),
    (3, "tool_invocations", "0003_tool_invocations.sql"),
    (4, "approval_requests", "0004_approval_requests.sql"),
    (5, "tool_results", "0005_tool_results.sql"),
    (6, "posttool_runs", "0006_posttool_runs.sql"),
    (7, "tool_message_links", "0007_tool_message_links.sql"),
    (8, "file_checkpoints", "0008_file_checkpoints.sql"),
    (9, "background_sessions", "0009_background_sessions.sql"),
    (10, "background_worker", "0010_background_worker.sql"),
    (11, "review_slots", "0011_review_slots.sql"),
    (12, "workflows", "0012_workflows.sql"),
    (13, "workflow_pairs", "0013_workflow_pairs.sql"),
    (14, "tool_recovery", "0014_tool_recovery.sql"),
)

# 第 1 版已经使用旧字符串格式计算过身份，必须保持兼容。
_LEGACY_INITIAL_CHECKSUM = (
    "cffad94879f6b122a58ce60d0141d617"
    "228bb5dd18c0cd316fd6837961980390"
)


def _has_sql(text: str) -> bool:
    """判断尾部是否还有 SQL，允许纯空白和完整注释。"""
    cursor = 0

    while cursor < len(text):
        if text[cursor].isspace():
            cursor += 1
        elif text.startswith("--", cursor):
            end = text.find("\n", cursor + 2)
            cursor = len(text) if end < 0 else end + 1
        elif text.startswith("/*", cursor):
            end = text.find("*/", cursor + 2)
            if end < 0:
                raise MigrationError("迁移 SQL 存在未闭合的块注释")
            cursor = end + 2
        else:
            return True

    return False


def _split_statements(script: str) -> tuple[str, ...]:
    """依据 SQLite 完整语句边界拆分，保留语句内部正文。"""
    statements: list[str] = []
    start = 0

    for index, character in enumerate(script):
        if character != ";":
            continue

        candidate = script[start:index + 1]
        # 字符串、注释或触发器正文中的分号不一定结束整条语句。
        # complete_statement 只判断完整性，SQL 正确性仍由执行器核验。
        if sqlite3.complete_statement(candidate):
            statements.append(candidate.strip())
            start = index + 1

    if _has_sql(script[start:]):
        raise MigrationError("每条迁移 SQL 必须以分号结束")
    if not statements:
        raise MigrationError("迁移 SQL 不能为空")

    return tuple(statements)


def _restore_initial_statements(
    statements: tuple[str, ...],
) -> tuple[str, ...]:
    """仅还原第 1 版已经冻结的 Python 字符串排版。"""
    prefix = " " * 12

    # 原语句没有终止分号，首部有换行，正文缩进为 12 个空格，
    # 尾部为换行及 12 个空格。这些字符均参与旧 checksum。
    return tuple(
        "\n" + indent(statement[:-1].rstrip(), prefix) + "\n" + prefix
        for statement in statements
    )


def _read_script(filename: str) -> str:
    try:
        # 从包资源读取，兼容源码目录及安装后的包，不依赖启动目录。
        raw = files(__package__).joinpath(filename).read_bytes()
        script = raw.decode("utf-8")
    except (OSError, UnicodeError) as error:
        raise MigrationError(f"无法读取 UTF-8 迁移资源：{filename}") from error

    # 与 Python 源文件的换行处理保持一致，避免 Windows 换行改变身份。
    return script.replace("\r\n", "\n").replace("\r", "\n")


def load_migrations() -> tuple[Migration, ...]:
    """加载显式清单，并验证第 1 版的历史身份。"""
    versions = tuple(version for version, _, _ in _MIGRATION_FILES)
    if not versions or versions != tuple(range(1, len(versions) + 1)):
        raise MigrationError("迁移版本必须从 1 开始连续递增")

    migrations: list[Migration] = []

    for version, name, filename in _MIGRATION_FILES:
        statements = _split_statements(_read_script(filename))

        if version == 1:
            # 后续版本直接使用 SQL 文件解析结果，不沿用历史缩进兼容。
            statements = _restore_initial_statements(statements)

        migration = Migration(
            version=version,
            name=name,
            statements=statements,
        )

        if (
            version == 1
            and migration.checksum != _LEGACY_INITIAL_CHECKSUM
        ):
            raise MigrationError("第 1 版迁移与已冻结 checksum 不一致")

        migrations.append(migration)

    return tuple(migrations)
