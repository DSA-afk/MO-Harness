"""Hook 引擎：运行 Claude-Code 风格设置文件中注册的 Hook 命令。

工作区已有其规则拦截门以 Hook 脚本编写。本引擎读取相同的 ``settings.json``
文件并保留 JSON 字段协议。V2 前置 Hook 按配置顺序接收上一项重写后的输入；
其他事件仍并行执行，后台 Hook 的返回值不参与当前判定。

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
import json
import logging
import os
import re
import signal
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mo_harness.security import processes
from mo_harness.security.offline import offline_command


# 任务完成事件由受管理 Worker 触发，和 Session 的轮次事件分别注册。
BEFORE_TASK_COMPLETE = "before_task_complete"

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
    BEFORE_TASK_COMPLETE,
)
CONTEXT_EVENTS = ("SessionStart", "UserPromptSubmit")
_logger = logging.getLogger(__name__)

# 单次 Hook 两路输出共用原始字节额度，不按流分别放大上限。
HOOK_OUTPUT_LIMIT_BYTES = 8 * 1024 * 1024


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
    # 记录前置 Hook 接受的各次输入重写，供 Session 关联调用写入系统转录。
    # 独立快照避免后续重写或后台任务改变已经记录的版本。
    input_updates: list[dict[str, Any]] = field(default_factory=list)
    # 任务完成 Hook 需要区分执行异常与正常放行。
    failed: bool = False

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
        *,
        secret_env: frozenset[str] = frozenset(),
    ) -> None:
        # 保存会话元数据与注册表；本类不决定最终是否执行业务工具。
        self.registrations = registrations
        self.session_id = session_id
        self.transcript_path = transcript_path
        self.cwd = cwd
        # Session 只传入模型凭证的变量名；不在引擎中读取或保存凭证值。
        # 默认空集合兼容独立调用，普通 Hook 服务变量继续继承。
        self.secret_env = secret_env
        self.offline = False
        self.permission_mode = "default"
        self._background: set[asyncio.Task[Any]] = set()
        self._running: set[asyncio.Task[Any]] = set()
        self._close_task: asyncio.Task[None] | None = None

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
        """前置 Hook 顺序变换输入；其他事件保持并行、按注册顺序合并。"""
        if self._close_task is not None:
            raise RuntimeError("Hook 引擎正在关闭或已经关闭")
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
            # 顺序 Hook 从上一次 await 恢复后，也不能越过已经建立的关闭门禁。
            if self._close_task is not None:
                raise RuntimeError("Hook 引擎在事件处理期间已关闭")
            # 前置 Hook 只拿到自己所处输入版本的副本，后台执行也不共享可变输入。
            hook_payload = deepcopy(payload) if event == "PreToolUse" else payload
            # 前台任务也登记，覆盖会话启动／握手期间关闭时尚未交付的 Hook。
            job = asyncio.create_task(self._run_one(registration, hook_payload))
            self._running.add(job)
            job.add_done_callback(self._running.discard)

            # 普通 async Hook 不参与结论。任务验收必须等待每一个完成 Hook。
            if registration.run_async and event != BEFORE_TASK_COMPLETE:
                self._background.add(job)
                job.add_done_callback(self._background_done)
            elif event == "PreToolUse":
                # 等待当前前台变换完成，再把最终输入传给下一项；异常／取消继续传播。
                result = await job
                _merge(outcome, event, *result, input_before=payload.get("tool_input"))
                if outcome.updated_input is not None:
                    payload["tool_input"] = deepcopy(outcome.updated_input)
            else:
                waiting.append(job)

        # 非 PreToolUse 前台 Hook 保持并行；gather 按注册顺序返回。
        for result in await asyncio.gather(*waiting):
            _merge(outcome, event, *result)

        return outcome

    async def drain(self, timeout: float = 5.0) -> None:
        """在进程退出前给即发即弃的 Hook 一点时间完成。"""
        # 仅在限定时间内等待，不主动取消剩余任务或合并后台结果。
        if self._background:
            await asyncio.wait(self._background, timeout=timeout)

    def _background_done(self, task: asyncio.Task[Any]) -> None:
        # 后台结果不参与 Hook 决策，但异常必须取走，避免退出时出现无主异常。
        self._background.discard(task)
        if not task.cancelled():
            error = task.exception()
            if error is not None:
                _logger.warning("后台 Hook 失败：%s %s", type(error).__name__, error)

    async def close(self) -> None:
        """停止接收事件，宽限后取消剩余后台 Hook，并等待其进程清理。"""
        if self._close_task is not None and self._close_task.done() and (
            self._close_task.cancelled() or self._close_task.exception() is not None
        ):
            self._close_task = None  # 失败后允许资源重试；不重新接收正常事件。
        if self._close_task is None:
            self._close_task = asyncio.create_task(self._close())
        await processes.wait_cleanup(self._close_task)

    async def _close(self) -> None:
        async def close_startups() -> None:
            failure = await processes.shutdown_startups(self)
            if failure:
                raise RuntimeError(failure)

        # 宽限或后台等待异常也不能跳过未交付启动的最终收尾。
        async with processes.cleanup_on_exit(close_startups):
            await self.drain()
            pending = tuple(self._running)
            for task in pending:
                if not task.done():
                    task.cancel("Hook 引擎关闭")
            # 取消的是 Hook 调用，其内部受保护清理继续执行；全部结果都取走。
            await asyncio.gather(*pending, return_exceptions=True)

    async def _run_one(
        self,
        registration: HookRegistration,
        payload: dict[str, Any],
    ) -> tuple[HookRegistration, int | None, str, str]:
        # 保留按平台比较模型名称、普通服务变量及兼容字段覆盖的原有策略。
        env = processes.build_env(
            os.environ,
            secret_env=self.secret_env,
            case_sensitive=os.name != "nt",
            overrides={
                "CLAUDE_PROJECT_DIR": str(self.cwd),
                "AGENTFORGE_HARNESS": "1",
            },
        )

        try:
            # 沿用系统默认 Shell。
            # Windows 不会因脚本有 shebang 就自动选择 Bash。
            startup = processes.ProcessStartup(self, "Hook", _cleanup)
            # 离线模式从空环境进入内核隔离，再交给 Shell 解释命令。
            spawn = processes.start_exec if self.offline else processes.start_shell
            argv = offline_command("/bin/sh", "-c", registration.command) if self.offline else [registration.command]
            process = await spawn(
                *argv,
                cwd=str(self.cwd),
                env={} if self.offline else env,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                startup=startup,
            )
        except OSError as exc:
            return registration, None, "", f"无法启动：{exc}"

        # 采集任务持有两路 reader；超时／取消由受保护的清理任务统一取消并等待。
        collecting = asyncio.create_task(processes.communicate_bounded(
            process, json.dumps(payload).encode(), limit=HOOK_OUTPUT_LIMIT_BYTES,
        ))
        try:
            # wait 不取消采集任务；超时／调用方取消仍交给下方受保护清理处理。
            done, _ = await asyncio.wait((collecting,), timeout=registration.timeout)
            if collecting not in done:
                raise TimeoutError()
            # 从实际任务取结果，保留采集任务自身 CancelledError 的原始消息。
            # shield 会为内部取消生成新的空消息，不能据此重建首次取消原因。
            stdout, stderr = collecting.result()
        except (
            TimeoutError,
            asyncio.CancelledError,
            processes.OutputLimitExceeded,
            processes.OutputDrainTimeout,
            OSError,
        ) as exc:
            # 超时、超限、读取错误或取消都先清理；重复取消不能打断回收。
            cancellation = exc if isinstance(exc, asyncio.CancelledError) else None

            async def cleanup_process() -> str:
                # 必须先停止原采集，避免 _cleanup 与原任务同时读取同一管道。
                collecting.cancel()
                await asyncio.gather(collecting, return_exceptions=True)
                return await _cleanup(process)

            cleanup = asyncio.create_task(cleanup_process())
            while True:
                try:
                    failure = await asyncio.shield(cleanup)
                    break
                except asyncio.CancelledError as repeated:
                    if cleanup.cancelled():
                        raise
                    if cancellation is None:
                        cancellation = repeated
            if failure:
                # 取消没有 HookOutcome，因此同时写日志，不能把清理失败静默吞掉。
                _logger.warning("Hook 进程 %s 清理未完成：%s", process.pid, failure)
            if cancellation is not None:
                raise cancellation
            if isinstance(exc, OSError) and not isinstance(exc, TimeoutError):
                # 普通系统错误在清理后保持原异常传播；不能把 TimeoutError 一并抛出。
                raise
            reason = (
                str(exc)
                if isinstance(exc, (processes.OutputLimitExceeded, processes.OutputDrainTimeout))
                else f"运行超时，已等待 {registration.timeout:.0f} 秒"
            )
            # 失败不返回 stdout，不解析本项的判定或 updatedInput；沿用非阻塞通知语义。
            return (
                registration,
                None,
                "",
                reason + (f"；进程清理未完成：{failure}" if failure else ""),
            )

        return (
            registration,
            process.returncode,
            stdout.decode("utf-8", errors="replace"),
            stderr.decode("utf-8", errors="replace"),
        )


def _kill(process: asyncio.subprocess.Process) -> None:
    # POSIX 保留原版 SIGKILL 进程组语义；由 _cleanup 在平台分支后调用。
    processes.signal_group(
        process, signal.SIGKILL, ignore_permission_error=True,
    )


async def _cleanup(process: asyncio.subprocess.Process) -> str:
    failures: list[str] = []
    if os.name == "nt":
        failure = await processes.taskkill_tree(
            process,
            exited_message="Shell 已退出，无法通过 taskkill 确认后代进程已退出",
        )
        if failure:
            failures.append(failure)
        # 主进程兜底不消除前面的树清理诊断，也不提前等待。
        failure = processes.kill_main(process)
        if failure:
            failures.append(failure)
    else:
        try:
            _kill(process)
        except OSError as error:
            failures.append(f"停止进程组失败：{error}")

    # 调用方已停止原采集；清理只丢弃排空，不能再次 communicate 积累无限正文。
    # 两步各有上限：管道被后代持有时也不能无限挂住超时／取消的调用方。
    try:
        await asyncio.wait_for(processes.drain_output(process), 2.0)
    except (TimeoutError, OSError) as error:
        failures.append(f"管道回收失败：{type(error).__name__} {error}")
    failure = processes.close_output_pipes(process)
    if failure:
        failures.append(failure)
    failure = await processes.wait_main(process, 2.0)
    if failure:
        failures.append(failure)
    return "；".join(failures)


def _merge(
    outcome: HookOutcome,
    event: str,
    registration: HookRegistration,
    code: int | None,
    stdout: str,
    stderr: str,
    *,
    input_before: dict[str, Any] | None = None,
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

    if event == BEFORE_TASK_COMPLETE:
        # 退出码 2 已在上面处理。其余异常都阻止完成，普通 Hook 仍走原分支。
        if code != 0:
            outcome.failed = True
            outcome.notices.append(
                f"任务完成 Hook 执行失败（退出码 {code}）：{stderr.strip()[:300]}"
            )
            return

        text = stdout.strip()
        if not text:
            return  # 退出码 0 且无输出表示通过。
        try:
            data = _parse_json(text)
        except RecursionError:
            data = None
        if (
            data is None
            or ("continue" in data and type(data["continue"]) is not bool)
            or ("decision" in data and data["decision"] != "block")
        ):
            outcome.failed = True
            outcome.notices.append("任务完成 Hook 输出不是有效的完成判定")
        elif data.get("decision") == "block" or data.get("continue") is False:
            outcome.blocked = True
            outcome.reasons.append(
                str(data.get("reason") or data.get("stopReason") or "任务完成 Hook 已拒绝")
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

    updated = specific.get("updatedInput")
    if isinstance(updated, dict):
        if event == "PreToolUse":
            # 之前的 allow 只批准之前的输入；变换后必须重新取得授权。
            # deny/ask 继续保留，后续变换不能解除拒绝或用户确认要求。
            # 按 JSON 值比较，避免 Python 将 true 和 1 判为相等而复用旧授权。
            changed = json.dumps(updated, sort_keys=True) != json.dumps(input_before, sort_keys=True)
            if changed and outcome.permission == "allow":
                outcome.permission = None
                outcome.permission_reason = ""
            outcome.input_updates.append({
                "source": registration.source,
                "command": registration.command,
                "tool_input": deepcopy(updated),
            })
        # updatedInput 是完整替换而非字段补丁，空字典也必须交给最终参数校验。
        outcome.updated_input = updated

    # 同一 Hook 的决策应用到它自己的输出；先处理变换，再合并本次决策。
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
