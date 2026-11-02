"""权限模式及硬性拒绝列表。

本模块接收工具名称、工具输入和只读属性，返回 allow、ask 或 deny。
它只负责判断，实际审批和工具执行由后续 Session 完成。

模式：
    default            只读工具直接运行，其余操作通常需确认
    acceptEdits        项目内 Write/Edit 可直接运行
    bypassPermissions  命中强制拒绝规则之外的操作可直接运行
    plan               按原版判断顺序限制修改操作

强制拒绝检查使用 Hook 重写后的最终工具输入。
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from mo_harness.security.paths import (
    is_within,
    path_rule_forms,
    resolve_path,
)

# 这些字符串会被配置和 Hook 使用，保持原版名称。
MODES = ("default", "acceptEdits", "bypassPermissions", "plan")

# TodoWrite 虽然会更新任务状态，但原版将它归入无需审批的工具集合。
READ_ONLY_TOOLS = {"Read", "Glob", "Grep", "TodoWrite"}
EDIT_TOOLS = {"Write", "Edit"}

# 不同读取工具用不同参数表示目标位置。
READ_PATH_KEYS = {
    "Read": "file_path",
    "Glob": "path",
    "Grep": "path",
}

# 部分规则需要忽略引号中的说明文字，例如提交消息里的“-n”。
QUOTED = re.compile(r"'[^']*'|\"(?:[^\"\\]|\\.)*\"")


@dataclass(frozen=True)
class DenyRule:
    # id 用于标识命中的规则，why 用于向用户解释拒绝原因。
    id: str
    why: str

    # 每种匹配条件分别针对不同输入，空字符串表示不启用该条件。
    bash: str = ""  # 在 Bash 命令中搜索
    path: str = ""  # 检查 Write/Edit 的原始写法及解析后目标
    tool: str = ""  # 匹配完整工具名称
    read: str = ""  # 检查读取及编辑目标解析前后的完整路径
    strip_quotes: bool = False


# 拒绝规则按顺序检查，命中第一条就返回。
# 规则顺序与 ID 保留；V2 补齐凭证目录本身的匹配边界。
BUILTIN_DENY = (
    DenyRule(
        "git-force-push",
        "强制推送会改写共享历史",
        bash=r"\bgit\b[^|;&]*\bpush\b[^|;&]*(\s--force\b|\s--force-with-lease\b|\s-f\b|\s\+\S)",
    ),
    DenyRule(
        "no-verify",
        "提交与推送必须经过 pre-commit Hook",
        bash=r"\bgit\b[^|;&]*--no-verify",
    ),
    DenyRule(
        "no-verify-short",
        "提交必须经过 pre-commit Hook（-n 等同于 --no-verify）",
        bash=r"\bgit\b[^|;&]*\bcommit\b[^|;&]*\s-[a-mo-zA-Z]*n[a-zA-Z]*\b",
        strip_quotes=True,
    ),
    DenyRule(
        "rm-root-or-home",
        "禁止递归删除文件系统根目录或用户主目录",
        bash=r"\brm\s+(-{1,2}[\w-]+\s+)*(-\w*[rR]\w*|--recursive)\s+(-{1,2}[\w-]+\s+)*"
        r"(/|~|\$HOME|/home/?\w*)/?(\s|$|['\"])",
    ),
    DenyRule(
        "find-delete-root-or-home",
        "禁止使用 find -delete 删除根目录或用户主目录下的内容",
        bash=r"\bfind\s+(/|~|\$HOME|/home/?\w*)/?\s[^|;&]*(-delete\b|-exec\s+rm\b)",
    ),
    DenyRule(
        "git-hooks-off",
        "提交必须经过 pre-commit Hook（禁止通过 core.hooksPath 绕过）",
        bash=r"\bgit\b[^|;&]*core\.hookspath|\bGIT_CONFIG[\w]*=[^\s]*hookspath",
    ),
    DenyRule(
        "decode-into-shell",
        "解码后直接传入 Shell 的命令会绕过规则检查",
        bash=r"\b(base64\s+(-d|--decode)|xxd\s+-r|openssl\s+enc\s+-d)\b[^;&]*\|\s*(ba|z|da)?sh\b",
    ),
    DenyRule(
        "secret-files",
        "禁止将密钥和凭证文件读入模型上下文",
        # 目录名后允许斜杠或字符串结束，覆盖目录本身及内部路径。
        read=(
            r"/\.(?:ssh|gnupg|aws)(?:/|$)"
            r"|/\.config/agentforge-harness/secrets\.env$"
            r"|/\.qwen/settings\.json$"
            r"|/\.config/gh/hosts\.yml$"
            r"|/\.netrc$"
            r"|/\.git-credentials$"
        ),
        bash=r"(/|~|\$HOME)[^\s|;&]*(\.ssh/id_|secrets\.env|\.git-credentials|\.netrc)|/proc/\w+/environ",
    ),
    DenyRule(
        "vector-collection-delete",
        "禁止从 vector-brain 集合删除数据",
        bash=r"(-X\s*DELETE|--request\s+DELETE)[^|;&]*/collections|/points/delete|delete_collection",
    ),
    DenyRule(
        "vector-brain-delete-tool",
        "禁止从 vector-brain 集合删除数据",
        # 匹配工具行为，保持原版对不同 MCP 服务器名称的处理。
        tool=r"mcp__.+__(delete|drop|wipe|purge)_(source|collection|point|vector|index)s?\b.*",
    ),
    DenyRule(
        "broker-mutation",
        "Harness 禁止创建、修改或取消交易订单",
        bash=r"topstepx?[^|;&]*/api/(Order/(place|cancel|modify)|Position/(close|partialClose))",
    ),
    DenyRule(
        "broker-mutation-tool",
        "Harness 禁止创建、修改或取消交易订单",
        tool=r"mcp__.+__(place|cancel|modify|close|flatten)_?(order|position|bracket|all).*",
    ),
    DenyRule(
        "curated-inbox",
        "笔记收件箱由用户手动维护",
        bash=r"\b(mv|rm|rmdir|rename|truncate)\b[^|;&]*notes/inbox",
        path=r"(^|/)notes/inbox(/|$)",
    ),
)


@dataclass
class Decision:
    # 三种机器状态保持原值，reason 是可展示给用户的说明。
    verdict: str  # allow / ask / deny
    reason: str = ""


def load_extra_deny(path: Path) -> tuple[DenyRule, ...]:
    """从 deny.toml 的 [[rule]] 表加载额外规则。"""
    if not path.is_file():
        return ()

    # TOML 解析或字段不匹配时，异常按原版直接向外传播。
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    return tuple(DenyRule(**entry) for entry in data.get("rule", []))




class Permissions:
    def __init__(
        self,
        mode: str,
        project: Path,
        extra_deny: tuple[DenyRule, ...] = (),
        allow_patterns: tuple[str, ...] = (),
        read_roots: tuple[Path, ...] = (),
    ) -> None:
        # 先验证模式，避免带着无效配置继续建立权限对象。
        self.set_mode(mode)
        self.allow_patterns = allow_patterns

        # 入口名称供拒绝规则匹配；真实目录供执行及目录归属检查。
        # absolute 不解析链接，避免项目根本身是 .ssh 等别名时丢失限制。
        self.requested_project = project.absolute()
        self.project = self.requested_project.resolve()
        # 项目本身默认可读，额外读取根目录仍按真实目标追加。
        self.read_roots = (
            self.project,
            *(root.resolve() for root in read_roots),
        )

        self.rules = BUILTIN_DENY + extra_deny

        # 初始化时编译正则，后续每次工具调用直接复用。
        # 仅编译规则中非空的条件；拒绝规则使用忽略大小写匹配。
        self._compiled = {
            rule.id: {
                kind: re.compile(pattern, re.IGNORECASE)
                for kind, pattern in (
                    ("bash", rule.bash),
                    ("path", rule.path),
                    ("tool", rule.tool),
                    ("read", rule.read),
                )
                if pattern
            }
            for rule in self.rules
        }

        # 保存本会话已授权的工具名，由后续审批流程维护。
        self.session_allow: set[str] = set()

    def set_mode(self, mode: str) -> None:
        if mode not in MODES:
            raise ValueError(
                f"权限模式必须为 {MODES} 之一，当前值为 {mode!r}"
            )
        self.mode = mode

    def denied(
        self,
        tool_name: str,
        tool_input: dict[str, Any],
    ) -> DenyRule | None:
        # 按工具类别提取需要检查的输入，避免混用不同工具的参数。
        command = (
            str(tool_input.get("command") or "")
            if tool_name == "Bash"
            else ""
        )
        file_path = (
            str(tool_input.get("file_path") or "")
            if tool_name in EDIT_TOOLS
            else ""
        )
        # 读取工具的目标已展开用户目录，并解析为绝对路径。
        read_target = self._read_target(tool_name, tool_input)

        # 原生形式兼容已有自定义正则；正斜杠形式供内置规则匹配。
        # 没有读取目标时使用空元组，后续不会触发路径匹配。
        # read 规则检查解析前的完整路径和解析后的实际目标。
        # 没有读取目标时保持空元组，不给无关工具附加文件检查。
        read_paths: tuple[str, ...] = ()
        if read_target is not None:
            # _read_target 已保证工具属于 READ_PATH_KEYS。
            # 搜索工具的空路径仍使用 .；Read 缺参不会进入此分支。
            raw = str(tool_input.get(READ_PATH_KEYS[tool_name]) or ".")
            read_paths = self._target_rule_forms(raw, read_target)
            
        for rule in self.rules:
            compiled = self._compiled[rule.id]

            # 工具名称要求完整匹配；其他几类条件在输入中搜索。
            if "tool" in compiled and compiled["tool"].fullmatch(tool_name):
                return rule

            if command and "bash" in compiled:
                # 只在该规则明确要求时移除引号文本，保留其他规则的原行为。
                subject = (
                    QUOTED.sub("''", command)
                    if rule.strip_quotes
                    else command
                )
                if compiled["bash"].search(subject):
                    return rule

            if file_path and "path" in compiled:
                pattern = compiled["path"]

                # 保留原始文本匹配，兼容依赖 ./ 或特定写法的自定义规则。
                if pattern.search(file_path):
                    return rule

                # 按当前平台解释路径，再生成原生和正斜杠形式。
                # 相对路径仍保持相对形式，供 ^blocked/ 等规则匹配。
                raw_forms = path_rule_forms(Path(file_path))
                if any(pattern.search(path) for path in raw_forms):
                    return rule

                # 与文件工具共用解析入口，并保留项目入口下的名称。
                # 覆盖 cwd、~、.. 和可解析的链接；解析失败继续抛出。
                target = resolve_path(file_path, self.project)
                if any(pattern.search(path) for path in self._target_rule_forms(file_path, target)):
                    return rule

            if read_paths and "read" in compiled:
                # 任意一种表示命中，都返回同一条强制拒绝规则。
                if any(compiled["read"].search(path) for path in read_paths):
                    return rule

            # 编辑操作也需要检查敏感路径，检查前先展开用户目录和相对路径。
            # read 规则同样约束 Write/Edit，不能通过编辑访问受限路径。
            if file_path and "read" in compiled:
                # 与文件工具使用相同的解析入口；失败继续抛出。
                resolved = resolve_path(file_path, self.project)

                # 读写使用相同候选，不能通过编辑绕过项目入口的限制。
                edit_paths = self._target_rule_forms(file_path, resolved)
                if any(compiled["read"].search(path) for path in edit_paths):
                    return rule

        return None

    def _target_rule_forms(self, raw: str, target: Path) -> tuple[str, ...]:
        """生成拒绝规则的路径候选，不改变工具输入和实际访问目标。"""
        # raw 保留调用者写法；target 已由共用入口解析，解析异常不在此吞掉。
        paths = [self.requested_project / Path(raw).expanduser(), target]
        try:
            relative = target.relative_to(self.project)
        except ValueError:
            # 外部目录不套用项目入口名称，仍检查其原始路径及真实目标。
            pass
        else:
            # 搜索工具传回真实绝对路径时，补回同一文件在项目入口下的名称。
            # 只保留已知项目入口的限制，不扫描其他链接或扩大允许读取范围。
            paths.append(self.requested_project / relative)
        # 两种分隔符兼容既有正则；去重保序，不影响拒绝规则的优先级。
        return tuple(dict.fromkeys(form for path in paths for form in path_rule_forms(path)))

    def search_path_allowed(
        self,
        tool_name: str,
        path: Path,
        root: Path,
    ) -> bool:
        """检查已批准搜索中的候选路径，不再次发起起点审批。"""
        if tool_name not in {"Glob", "Grep"}:
            raise ValueError("候选路径检查仅支持 Glob 和 Grep")

        # 强制拒绝检查原始路径及实际目标，任何模式都不能覆盖。
        if self.denied(tool_name, {"path": str(path)}) is not None:
            return False

        # root 是工具已解析、且入口权限已批准的搜索起点。
        # 普通子文件沿用本次批准；../ 或链接不能扩张搜索范围。
        # 解析失败继续抛出，由 Session 转为工具错误。
        target = resolve_path(str(path), self.project)
        return is_within(target, root)



    def _read_target(
        self,
        tool_name: str,
        tool_input: dict[str, Any],
    ) -> Path | None:
        """取得权限检查使用的实际读取目标。"""
        if tool_name not in READ_PATH_KEYS:
            return None

        raw = str(tool_input.get(READ_PATH_KEYS[tool_name]) or "")
        if not raw:
            if tool_name in {"Glob", "Grep"}:
                # 搜索工具省略路径时实际使用 cwd。
                # 权限层采用同样的默认值，避免跳过目标检查。
                raw = "."
            else:
                # Read 必须提供文件路径，缺参仍由工具参数检查处理。
                return None

        # 与文件工具共用解析规则；解析失败继续向上传播。
        return resolve_path(raw, self.project)

    def _readable(self, target: Path) -> bool:
        # target 与 read_roots 都已解析，逐个判断目录归属。
        return any(is_within(target, root) for root in self.read_roots)

    def decide(
        self,
        tool_name: str,
        tool_input: dict[str, Any],
        read_only: bool,
    ) -> Decision:
        # 输入：最终工具名、Hook 重写后的参数、工具是否声明为只读。
        # 输出：allow / ask / deny 及原因。本方法不执行工具，也不弹出审批。

        # 第一步：强制拒绝优先；命中后不会继续考虑模式或已有授权。
        rule = self.denied(tool_name, tool_input)
        if rule:
            return Decision(
                "deny",
                f"操作被强制拒绝规则（{rule.id}）拦截：{rule.why}。",
            )

        # 第二步：只读操作还要判断是否跨出了允许读取的目录。
        if read_only or tool_name in READ_ONLY_TOOLS:
            target = self._read_target(tool_name, tool_input)
            if target is not None and not self._readable(target):
                if (
                    self.mode == "bypassPermissions"
                    or tool_name in self.session_allow
                ):
                    return Decision("allow")
                return Decision(
                    "ask",
                    f"{target} 位于项目目录及允许读取的目录之外",
                )
            return Decision("allow")

        # 第三步：检查显式允许的工具名模式。
        # 该判断在 plan 模式限制之前，顺序严格沿用原版。
        if any(
            fnmatchcase(tool_name, pattern)
            for pattern in self.allow_patterns
        ):
            return Decision("allow")

        # 第四步：规划模式拦截走到这里的非只读操作。
        if self.mode == "plan":
            return Decision(
                "deny",
                "规划模式仅允许读取工具。请先完成调研，再调用 "
                "ExitPlanMode 提交计划并等待用户确认。",
            )

        # 第五步：检查会话授权和直接放行模式。
        if tool_name in self.session_allow:
            return Decision("allow")

        if self.mode == "bypassPermissions":
            return Decision("allow")

        # 第六步：acceptEdits 只自动允许项目内的 Write/Edit。
        # Bash 不在 EDIT_TOOLS 中，因此不会由这个分支自动放行。
        if self.mode == "acceptEdits" and tool_name in EDIT_TOOLS:
            if self._inside_project(
                str(tool_input.get("file_path") or "")
            ):
                return Decision("allow")
            return Decision("ask", "文件位于项目目录之外")

        # 最后：没有其他依据时，交给 Session 发起人工审批。
        return Decision("ask", f"{tool_name} 会修改文件或其他状态")

    def _inside_project(self, file_path: str) -> bool:
        if not file_path:
            return False

        try:
            target = resolve_path(file_path, self.project)
        except ValueError:
            # 保留已有边界：无法形成有效路径时，不自动允许编辑。
            return False

        # OSError 等其他解析异常继续传播，不转换为放行。
        return is_within(target, self.project)
