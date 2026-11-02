"""Hook 引擎：运行 Claude-Code 风格设置文件中注册的 Hook 命令。

工作区已有其规则拦截门以 Hook 脚本编写。本引擎读取相同的 ``settings.json``
文件，向每个脚本发送相同的 JSON 载荷并遵循相同的响应，因此脚本无需修改即可运行。

每个 Hook 进程的约定：
    exit 0   stdout 为 JSON（以下字段）或，对于 UserPromptSubmit 和
             SessionStart，纯文本作为模型上下文
    exit 2   拦截；stderr 为展示给模型的原因
    其他     非阻塞错误，以通知形式报告

遵循的 JSON 字段：``decision: "block"`` + ``reason``、``continue: false`` +
``stopReason``、``systemMessage``，以及 ``hookSpecificOutput`` 下的：
``additionalContext``、``permissionDecision``（allow | deny | ask）+
``permissionDecisionReason``、``updatedInput``、``decision.behavior``
（PermissionRequest 的回答）。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import signal
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# 事件名和 JSON 协议字段保持原值，由后续 Session 按生命周期触发。
EVENTS = (
    "SessionStart",
    "UserPromptSubmit",
    "PreToolUse",
    "PostToolUse",
    "PermissionRequest",
    "Stop",
    "PostCompact",
    "SessionEnd",
)
CONTEXT_EVENTS = ("SessionStart", "UserPromptSubmit")


@dataclass(frozen=True)
class HookRegistration:
    event: str
    matcher: str
    command: str
    timeout: float
    run_async: bool
    source: str

    def matches(self, tool_name: str | None) -> bool:
        # 无匹配条件、通配标记或本事件没有工具名时，直接匹配。
        if not self.matcher or self.matcher == "*" or tool_name is None:
            return True
        try:
            return re.fullmatch(self.matcher, tool_name) is not None
        except re.error:
            # 非法正则回退为完整字符串相等，不在这里忽略该注册。
            return self.matcher == tool_name


@dataclass
class HookOutcome:
    # 保存本次前台 Hook 的合并结果；独立列表避免不同调用共享状态。
    blocked: bool = False
    reasons: list[str] = field(default_factory=list)
    context: list[str] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)
    updated_input: dict[str, Any] | None = None
    permission: str | None = None  # allow | deny | ask，来自 PreToolUse
    permission_reason: str = ""
    request_allowed: bool = False  # PermissionRequest 回答 "allow"
    stop_session: bool = False

    @property
    def reason(self) -> str:
        return "\n\n".join(r for r in self.reasons if r)


def load_registrations(
    paths: list[Path],
    default_timeout: float = 60.0,
) -> list[HookRegistration]:
    registrations: list[HookRegistration] = []

    # 按传入路径和文件内顺序追加注册，不用后一个文件覆盖前一个文件。
    for path in paths:
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            # 损坏的设置文件不能等同于“无 Hook”，必须明确报错。
            raise ValueError(
                f"Hook 配置文件不是有效的 JSON：{path}"
            ) from None

        # 只接受当前事件集合中的 command Hook，其余类型保持原版忽略。
        for event, groups in (data.get("hooks") or {}).items():
            if event not in EVENTS:
                continue
            for group in groups or []:
                for hook in group.get("hooks") or []:
                    if (
                        hook.get("type", "command") != "command"
                        or not hook.get("command")
                    ):
                        continue

                    # timeout 缺省或为假值时回退到默认值。
                    # async 按原版转为 bool，不增加新的配置校验。
                    registrations.append(
                        HookRegistration(
                            event=event,
                            matcher=group.get("matcher") or "",
                            command=hook["command"],
                            timeout=float(
                                hook.get("timeout") or default_timeout
                            ),
                            run_async=bool(hook.get("async")),
                            source=str(path),
                        )
                    )
    return registrations


class HookEngine:
    def __init__(
        self,
        registrations: list[HookRegistration],
        session_id: str,
        transcript_path: Path,
        cwd: Path,
    ) -> None:
        # 保存会话元数据与注册表；本类不决定最终是否执行业务工具。
        self.registrations = registrations
        self.session_id = session_id
        self.transcript_path = transcript_path
        self.cwd = cwd
        self.permission_mode = "default"
        self._background: set[asyncio.Task[Any]] = set()

    def for_event(
        self,
        event: str,
        tool_name: str | None = None,
    ) -> list[HookRegistration]:
        return [
            r
            for r in self.registrations
            if r.event == event and r.matches(tool_name)
        ]

    async def run(self, event: str, **fields: Any) -> HookOutcome:
        """并行运行所有注册了 ``event`` 的 Hook 并合并结果。"""
        tool_name = fields.get("tool_name")

        # 将会话信息与事件参数组成 stdin JSON。
        # fields 最后展开，可覆盖前面的同名字段，沿用原版顺序。
        payload = {
            "session_id": self.session_id,
            "transcript_path": str(self.transcript_path),
            "cwd": str(self.cwd),
            "permission_mode": self.permission_mode,
            "hook_event_name": event,
            **fields,
        }
        outcome = HookOutcome()
        waiting = []

        for registration in self.for_event(event, tool_name):
            job = self._run_one(registration, payload)

            # async 注册只进入后台集合，其返回值不合入本次 HookOutcome。
            if registration.run_async:
                task = asyncio.create_task(job)
                self._background.add(task)
                task.add_done_callback(self._background.discard)
            else:
                waiting.append(job)

        # 前台 Hook 并行执行；gather 按注册顺序返回，再依次合并。
        for result in await asyncio.gather(*waiting):
            _merge(outcome, event, *result)

        return outcome

    async def drain(self, timeout: float = 5.0) -> None:
        """在进程退出前给即发即弃的 Hook 一点时间完成。"""
        # 仅在限定时间内等待，不主动取消剩余任务或合并后台结果。
        if self._background:
            await asyncio.wait(self._background, timeout=timeout)

    async def _run_one(
        self,
        registration: HookRegistration,
        payload: dict[str, Any],
    ) -> tuple[HookRegistration, int | None, str, str]:
        # Hook 继承当前环境并追加兼容变量。
        # 这里不经过 Sandbox 的环境过滤与隔离。
        env = {
            **os.environ,
            "CLAUDE_PROJECT_DIR": str(self.cwd),
            "AGENTFORGE_HARNESS": "1",
        }

        try:
            # 沿用系统默认 Shell。
            # Windows 不会因脚本有 shebang 就自动选择 Bash。
            process = await asyncio.create_subprocess_shell(
                registration.command,
                cwd=str(self.cwd),
                env=env,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
            )
        except OSError as exc:
            return registration, None, "", f"无法启动：{exc}"

        try:
            # 写入 JSON 载荷并同时收集 stdout/stderr。
            # 每项注册使用自己的 timeout。
            stdout, stderr = await asyncio.wait_for(
                process.communicate(json.dumps(payload).encode()),
                registration.timeout,
            )
        except TimeoutError:
            # 清理后将超时转换为失败结果，交给 _merge 生成通知。
            _kill(process)
            return (
                registration,
                None,
                "",
                f"运行超时，已等待 {registration.timeout:.0f} 秒",
            )
        except asyncio.CancelledError:
            # 清理后继续传播取消，不将取消当作普通 Hook 结果。
            _kill(process)
            raise

        return (
            registration,
            process.returncode,
            stdout.decode("utf-8", errors="replace"),
            stderr.decode("utf-8", errors="replace"),
        )


def _kill(process: asyncio.subprocess.Process) -> None:
    # 保留原版 POSIX 进程组清理方式。
    # Windows 兼容缺口单独验证，不替换为 sandbox 的清理实现。
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGKILL)


def _merge(
    outcome: HookOutcome,
    event: str,
    registration: HookRegistration,
    code: int | None,
    stdout: str,
    stderr: str,
) -> None:
    # 先按退出码分类，再解释 stdout。
    # 标签提取方式和截断长度均沿用原版。
    label = registration.command.split("/")[-1][:60]

    if code == 2:
        outcome.blocked = True
        outcome.reasons.append(
            stderr.strip() or f"{label} 已拦截，但未提供原因"
        )
        return

    if code != 0:
        # 其他失败转为可见通知，不自动等同于业务拦截。
        outcome.notices.append(
            f"Hook {label} 执行失败（退出码 {code}）："
            f"{stderr.strip()[:300]}"
        )
        return

    text = stdout.strip()
    if not text:
        return

    data = _parse_json(text)
    if data is None:
        # 上下文事件先接受纯文本。
        # 其他事件只有 JSON 才能产生结构化判定。
        if event in CONTEXT_EVENTS:
            outcome.context.append(text)
        elif text.startswith("{"):
            # 尝试输出 JSON 却解析失败时，必须留下通知。
            outcome.notices.append(
                f"Hook {label} 退出码为 0，但输出不是有效的 JSON，"
                f"未产生任何判定：{text[:200]!r}"
            )
        return

    if data.get("systemMessage"):
        outcome.notices.append(str(data["systemMessage"]))

    # 此处只记录停止标记与通知，实际停止取决于外部调用方。
    if data.get("continue") is False:
        outcome.stop_session = True
        outcome.notices.append(
            str(data.get("stopReason") or f"{label} 已停止会话")
        )

    if data.get("decision") == "block":
        outcome.blocked = True
        outcome.reasons.append(
            str(data.get("reason") or f"{label} 已拦截，但未提供原因")
        )

    specific = data.get("hookSpecificOutput") or {}
    if specific.get("additionalContext"):
        outcome.context.append(str(specific["additionalContext"]))

    decision = specific.get("permissionDecision")
    if decision in ("allow", "deny", "ask"):
        # 多个 Hook 回答时，deny 优先于 ask，ask 优先于 allow。
        rank = {"allow": 0, "ask": 1, "deny": 2}
        if (
            outcome.permission is None
            or rank[decision] > rank[outcome.permission]
        ):
            outcome.permission = decision
            outcome.permission_reason = str(
                specific.get("permissionDecisionReason") or ""
            )

    # 按合并顺序保留最后一个 dict，包括空字典。
    # 重写不会串行传给其他 Hook。
    if isinstance(specific.get("updatedInput"), dict):
        outcome.updated_input = specific["updatedInput"]

    # PermissionRequest 的回答单独保存，由 Session 消费。
    behavior = (specific.get("decision") or {}).get("behavior")
    if behavior == "allow":
        outcome.request_allowed = True
    elif behavior == "deny":
        outcome.blocked = True
        outcome.reasons.append(
            str(
                (specific.get("decision") or {}).get("message")
                or "已拒绝"
            )
        )


def _parse_json(text: str) -> dict[str, Any] | None:
    # 仅解析以左花括号开头的完整 JSON 对象。
    # 不提取夹杂文本中的 JSON，也不移除 Markdown 代码围栏。
    if not text.startswith("{"):
        return None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None