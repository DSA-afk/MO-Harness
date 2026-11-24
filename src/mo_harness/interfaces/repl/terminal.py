"""纯终端前端：通过 SSH、在测试中及浏览器面板不可用时工作。

仅监听事件总线并调用 ``Session`` 方法；不持有代理逻辑。
轮次中 Ctrl-C 取消当前轮次；``/quit`` 或 Ctrl-D 退出。
"""

from __future__ import annotations

import asyncio
import json
import signal
import sys
from pathlib import Path
from typing import Any

from mo_harness.config import ModelSpec
from mo_harness.core import events as ev
from mo_harness.extensions.jev import format_report, report
from mo_harness.interfaces.preview import OutsideProject, preview_change, read_file
from mo_harness.interfaces.ui_text import display_label
from mo_harness.runtime.loop import Session
from mo_harness.security.permissions import MODES
from mo_harness.storage.transcript import list_sessions

# ANSI 控制序列：暗色、红色、黄色、青色，以及恢复默认样式。
DIM, RED, YELLOW, CYAN, RESET = "\033[2m", "\033[31m", "\033[33m", "\033[36m", "\033[0m"

HELP = """\
/help                 查看命令帮助
/model [id]           查看或切换模型
/models               列出已配置的模型
/context  /usage      查看上下文及本次会话的 Token 用量
/mode [name]          设置权限模式：default（确认）、acceptEdits（自动编辑）、bypassPermissions（跳过确认）、plan（规划）
/think [on|off]       显示或隐藏模型的思考过程
/plan [off]           进入规划模式（仅允许读取），或关闭规划模式；显示最近的计划
/permissions          查看权限模式、沙箱状态及强制拒绝规则
/tasks                查看当前任务列表
/hooks                查看各事件已注册的 Hook
/memory               查看系统提示词中的规则与记忆文件
/mcp [refresh]        查看 MCP 服务状态和工具数量；refresh 刷新工具列表
/skills               查看可加载的 Skill；/NAME [arguments] 调用指定 Skill
/commands             查看自定义命令；/NAME [arguments] 执行指定命令
/files                列出本次会话读取或写入的文件
/open PATH            查看项目文件及行号
/agents               查看 Task 工具可启动的子 Agent
/jev                  查看 Jev 决策记录、已知结果及各领域命中率
/compact [focus]      将对话历史压缩为模型生成的摘要
/init                 为当前目录生成项目规则 AGENTS.md
/resume               列出历史会话（使用 mo-harness --resume ID 恢复）
/clear                清空对话，保留会话记录文件
/quit                 退出"""


# /init 会把这段文字作为提示词交给模型，具体调用在后半部分实现。
INIT_PROMPT = """\
研究这个项目（README、构建和测试配置、源码布局、已有规则文件），\
并在项目根目录编写 AGENTS.md：说明项目是什么、如何构建、测试和执行 lint\
（给出确切命令）、源码中可观察到的代码约定，以及新人容易弄错的事项。\
少于 60 行，仅写事实，不写泛泛内容。如果 AGENTS.md 已存在，则改进它。"""


async def run_async_command(session: Session, text: str, out: Any) -> bool:
    """需要等待的斜杠命令。当 ``text`` 是斜杠命令时返回 True。"""
    # 只按第一个空格拆分，保留原版的命令解析方式。
    name, _, argument = text.partition(" ")

    if name == "/compact":
        # 在压缩前记录消息数；具体压缩和历史替换由 Session 完成。
        before = len(session.messages)
        summary = await session.compact("manual", argument.strip())
        if summary:
            out.line(f"已将 {before} 条消息压缩为 {len(summary):,} 字符的摘要")
        elif not before:
            out.line("暂无需要压缩的历史记录")

        # /compact 已在这里处理完，调用方不再进入同步命令分支。
        return True

    if name == "/mcp" and "refresh" in argument.split():
        # 刷新后仍返回 False，让后续同步 /mcp 分支显示服务状态。
        await session.connect_mcp(refresh=True)

    # 包括普通同步命令，以及已经完成刷新步骤的 /mcp。
    return False


class Printer:
    """将总线事件转换为终端输出。"""

    def __init__(self, color: bool) -> None:
        self.color = color
        self.show_thinking = True

        # 记录流式输出的行状态，以及是否处于思考内容展示期间。
        self._mid_line = False
        self._thinking = False

    def paint(self, code: str, text: str) -> str:
        # 非彩色输出直接返回原文，不加入 ANSI 控制序列。
        return f"{code}{text}{RESET}" if self.color else text

    def line(self, text: str = "") -> None:
        # 普通整行消息先结束思考展示，并与未换行的流式内容分开。
        self._end_thinking()
        if self._mid_line:
            print()
            self._mid_line = False
        print(text)

    def _end_thinking(self) -> None:
        """关闭思考流：重置颜色并结束该行。"""
        if not self._thinking:
            return

        # 关闭状态后输出结束标记，随后恢复到完整行边界。
        self._thinking = False
        if self._mid_line:
            print()
        print(self.paint(DIM, "[思考结束]"))
        self._mid_line = False

    def __call__(self, event: ev.Event) -> None:
        # 实例本身可作为 EventBus 的同步监听器。
        if isinstance(event, ev.ReasoningDelta):
            # 只控制展示，不改变模型请求或 Session 中的数据。
            if not self.show_thinking:
                return

            if not self._thinking:
                if self._mid_line:
                    print()
                print(self.paint(DIM, "[思考中]"))
                self._thinking = True

            # 增量原样拼接，并立即刷新到终端。
            print(self.paint(DIM, event.text), end="", flush=True)
            self._mid_line = not event.text.endswith("\n")

        elif isinstance(event, ev.TextDelta):
            # 正文开始时先收尾思考展示。
            self._end_thinking()
            print(event.text, end="", flush=True)
            self._mid_line = not event.text.endswith("\n")

        elif isinstance(event, ev.ToolStarted):
            # 参数只截取用于展示的前 300 个字符。
            summary = json.dumps(event.input, ensure_ascii=False)
            self.line(self.paint(CYAN, f"> {event.name} {summary[:300]}"))

        elif isinstance(event, ev.ToolFinished):
            # 只展示结果的前 6 行，每行最多 200 个字符。
            first = event.content.strip().splitlines()[:6]
            code = RED if event.is_error else DIM
            for row in first:
                self.line(self.paint(code, f"  {row[:200]}"))

        elif isinstance(event, ev.HookBlocked):
            self.line(
                self.paint(YELLOW, f"[{event.event} Hook 已拦截] {event.reason[:600]}")
            )

        elif isinstance(event, ev.Notice):
            code = RED if event.level == "error" else YELLOW
            self.line(self.paint(code, f"[{display_label(event.level)}] {event.text}"))

        elif isinstance(event, ev.TodosUpdated):
            self.line(format_todos(event.todos))

        elif isinstance(event, ev.UsageUpdated):
            cached = "未知" if event.cached_tokens is None else f"{event.cached_tokens:,}"
            self.line(
                self.paint(
                    DIM,
                    f"[上下文 {event.context_fraction:.1%} | 输入 {event.prompt_tokens:,} "
                    f"输出 {event.completion_tokens:,} 缓存 {cached}]",
                )
            )

        elif isinstance(event, ev.TurnEnded) and event.reason != "done":
            # 正常结束不额外打印状态；其他原因使用中文显示标签。
            self.line(self.paint(YELLOW, f"[本轮结束：{display_label(event.reason)}]"))


def format_todos(todos: list[dict[str, Any]]) -> str:
    # 状态字段保持协议值，只把它们映射为终端中的任务标记。
    marks = {"pending": "[ ]", "in_progress": "[~]", "completed": "[x]"}
    rows = [
        f"  {marks.get(item.get('status', ''), '[?]')} {item.get('content', '')}"
        for item in todos
    ]

    # 未知状态显示 [?]；空列表返回明确的空状态文案。
    return "\n".join(rows) if rows else "  （暂无任务）"


class TerminalApprover:
    def __init__(self, session_getter: Any) -> None:
        # 保存获取 Session 的函数，真正审批时再取出会话。
        # CLI 可先创建审批器，再完成 Session 的构造。
        self._session = session_getter

    async def ask(
        self, tool_name: str, tool_input: dict[str, Any], reason: str
    ) -> bool:
        # Session 在需要人工审批时调用，返回值决定是否允许本次操作。
        print(f"\n{YELLOW}是否允许 {tool_name}？{RESET} ({reason})")

        change = preview_change(tool_name, tool_input, self._session().tool_ctx)
        if change is not None:
            # 有文件变更预览时，最多展示 6000 个字符。
            print(change.unified()[:6000] or "（无变更）")
        else:
            # 无法生成差异时，改为展示工具输入，最多 2000 个字符。
            print(json.dumps(tool_input, indent=2, ensure_ascii=False)[:2000])

        # input 是阻塞调用，放在线程中等待，避免阻塞事件循环。
        # 此处不额外捕获输入、预览或取消异常，保持原版传播边界。
        answer = await asyncio.to_thread(
            input, "[y] 允许一次  [a] 本次会话始终允许  [n] 拒绝 > "
        )
        answer = answer.strip().lower()

        if answer == "a":
            # 按工具名记录会话内允许，供后续权限判断使用。
            self._session().permissions.session_allow.add(tool_name)
            return True

        # y/yes 只允许当前请求；其他输入返回拒绝。
        return answer in ("y", "yes")


def run_command(
    session: Session, models: dict[str, ModelSpec], text: str, out: Printer
) -> bool | str:
    """处理一个斜杠命令。

    返回 False 表示 REPL 应退出，True 表示命令已处理完毕；
    返回字符串表示该命令生成了需要发送给模型的提示词。
    """
    # 按第一个空格分开命令名和参数，再去掉参数两端的空白。
    name, _, argument = text.partition(" ")
    argument = argument.strip()

    if name in ("/quit", "/exit"):
        return False

    if name == "/help":
        out.line(HELP)

    elif name == "/models":
        # 按配置中的顺序列出模型，以星号标记当前模型。
        for model_id, spec in models.items():
            mark = "*" if model_id == session.model.id else " "
            out.line(
                f" {mark} {model_id}  ({spec.family}，上下文窗口 {spec.context_window:,})"
            )

    elif name == "/model":
        if not argument:
            out.line(session.model.id)
        elif argument in models:
            # 由 Session 同步计量配置、提示词缓存和模型变更事件。
            session.set_model(models[argument])
            out.line(f"已切换模型：{argument}")
        else:
            out.line(f"未知模型 {argument}；输入 /models 查看可用模型")

    elif name in ("/context", "/usage"):
        out.line(session.meter.line())

    elif name == "/mode":
        if argument in MODES:
            session.set_mode(argument)
        elif argument:
            out.line(f"未知权限模式；可选值：{', '.join(MODES)}")
        out.line(
            f"权限模式：{display_label(session.permissions.mode)}（{session.permissions.mode}）"
        )

    elif name == "/think":
        # 只修改输出对象的展示开关，不改变模型请求。
        if argument in ("on", "off"):
            out.show_thinking = argument == "on"
        elif argument:
            out.line("用法：/think [on|off]")
        out.line(f"思考过程显示：{'已开启' if out.show_thinking else '已关闭'}")

    elif name == "/plan":
        # 原版 /plan off 明确切回 default，不恢复进入规划前的模式。
        if argument == "off":
            session.set_mode("default")
        elif session.permissions.mode != "plan":
            session.set_mode("plan")
        out.line(
            f"权限模式：{display_label(session.permissions.mode)}（{session.permissions.mode}）"
        )
        if session.plan:
            out.line(session.plan)

    elif name == "/permissions":
        state = "已开启（bubblewrap）" if session.tool_ctx.sandbox.enabled else "未开启"
        out.line(
            f"权限模式：{display_label(session.permissions.mode)} | Shell 沙箱：{state}"
        )
        for rule in session.permissions.rules:
            out.line(f"  拒绝 {rule.id}：{rule.why}")

    elif name == "/tasks":
        out.line(format_todos(session.tool_ctx.todos))

    elif name == "/hooks":
        for registration in session.hooks.registrations:
            matcher = registration.matcher or "*"
            out.line(
                f"  {registration.event:<17} {matcher[:30]:<30} {registration.command[-70:]}"
            )
        out.line(f"已注册 {len(session.hooks.registrations)} 个 Hook")

    elif name == "/memory":
        out.line(f"系统提示词：{len(session.system_prompt):,} 字符")
        for row in session.system_prompt.splitlines():
            # 与 context.py 已中文化的标题生成逻辑对应。
            if row.startswith(("# 规则来源", "# 记忆索引")):
                out.line(f"  {row[2:]}")

    elif name == "/resume":
        # 此命令只列出历史记录；实际恢复由 CLI 构造 Session 时处理。
        for path in list_sessions(session.cwd)[:15]:
            out.line(f"  {path.stem}  ({path.stat().st_size:,} 字节)")

    elif name == "/agents":
        for agent in session.agents.values():
            tools = ", ".join(agent.tools) if agent.tools else "全部工具"
            out.line(
                f"  {agent.name:<32} 模型 {agent.model or '继承主会话':<8} {tools[:70]}"
            )
        out.line(f"已加载 {len(session.agents)} 个子 Agent")

    elif name == "/init":
        # 只生成提示词，随后由 REPL 交给 Session.send。
        return INIT_PROMPT + (f"\n\n额外指令：{argument}" if argument else "")

    elif name == "/jev":
        out.line(format_report(report()))

    elif name == "/files":
        for path in session.touched:
            out.line(f"  {path}")
        out.line(f"本次会话访问过 {len(session.touched)} 个文件")

    elif name == "/open":
        # 只在这里把项目越界异常转换为显示信息；其他异常保持原边界。
        try:
            shown = read_file(session.cwd, argument)
        except OutsideProject:
            shown = {"error": "路径位于项目目录之外"}

        if "error" in shown:
            out.line(f"无法打开 {argument or '（未指定路径）'}：{shown['error']}")
        else:
            # 文件读取有自身大小限制；终端另外只展示前 400 行。
            rows = shown["content"].splitlines()
            for number, row in enumerate(rows[:400], 1):
                out.line(f"{number:>5}  {row}")
            if len(rows) > 400:
                out.line(f"[另有 {len(rows) - 400} 行]")

    elif name == "/mcp":
        # /mcp refresh 的等待步骤已由 run_async_command 完成。
        if session.mcp is None:
            out.line(
                "MCP 未启用（mcp_enabled = false、使用了 --no-mcp 或未找到 .mcp.json）"
            )
        else:
            for row in session.mcp.status():
                out.line(row)

    elif name == "/skills":
        for skill in session.skills.values():
            out.line(f"  {skill.name:<28} {skill.description[:90]}")
        out.line(f"已加载 {len(session.skills)} 个 Skill")

    elif name == "/commands":
        for command in session.commands.values():
            out.line(f"  /{command.name:<27} {command.description[:90]}")
        out.line(f"共 {len(session.commands)} 个自定义命令")

    elif name[1:] in session.commands:
        # 自定义命令渲染用户自己的文件内容，保留其原始语言。
        return session.commands[name[1:]].render(argument)

    elif name[1:] in session.skills:
        # 生成要求模型调用 Skill 工具的提示词，不在这里直接加载正文。
        skill = session.skills[name[1:]]
        tail = f" 参数：{argument}" if argument else ""
        return f"使用 Skill 工具加载技能 {skill.name} 并遵循其指令。{tail}"

    elif name == "/clear":
        # 保留原分支顺序：自定义命令和 Skill 的匹配先于 /clear。
        # 只清空内存中的消息列表，保留日志并追加说明。
        session.messages.clear()
        session.transcript.note("cleared", "用户已清空对话")
        out.line("对话已清空")

    else:
        out.line(f"未知命令 {name}；输入 /help 查看帮助")

    return True

async def repl(session: Session, models: dict[str, ModelSpec]) -> None:
    # 根据输出是否连接终端决定是否启用颜色。
    out = Printer(color=sys.stdout.isatty())

    # 先订阅事件，再启动 Session，以便接收启动期间的通知。
    session.bus.subscribe(out)
    await session.start()

    sandbox = "已开启" if session.tool_ctx.sandbox.enabled else "未开启"
    out.line(
        f"AgentForge Harness | {session.model.id} | 模式 {display_label(session.permissions.mode)} | "
        f"沙箱 {sandbox} | {len(session.hooks.registrations)} 个 Hook | "
        f"{sum(1 for name in session.tools if name.startswith('mcp__'))} 个 MCP 工具 | "
        f"已加载 {len(session.skills)} 个 Skill | /help"
    )
    loop = asyncio.get_running_loop()

    def on_interrupt() -> None:
        # Ctrl-C 请求取消当前轮次；无运行中轮次时只显示提示。
        # cancel 返回 True 表示已发出请求，不表示清理已经结束。
        if not session.cancel():
            out.line("（当前无任务执行；使用 /quit 或 Ctrl-D 退出）")

    # 保留原版位置：信号注册发生在输入循环的 try/finally 之前。
    loop.add_signal_handler(signal.SIGINT, on_interrupt)
    try:
        while True:
            try:
                # 在线程中等待阻塞输入，让事件循环继续处理其他任务。
                text = (await asyncio.to_thread(input, "\n> ")).strip()
            except EOFError:
                break

            if not text:
                continue

            if text.startswith("/"):
                # 先处理需要 await 的命令，再进入同步命令分发。
                if await run_async_command(session, text, out):
                    continue

                outcome = run_command(session, models, text, out)

                # 必须精确区分布尔值和字符串，不能仅判断真假。
                if outcome is False:
                    break
                if outcome is True:
                    continue

                # /init、自定义命令或 Skill 命令产生的模型提示词。
                text = outcome

            # 普通输入和命令生成的提示词都进入相同的 Session 调用链。
            # 等待当前轮次结束后，才读取下一条输入。
            await session.send(text)
            out.line()

    finally:
        # 输入循环退出或异常时，先移除信号处理器，再关闭 Session。
        # 不扩大异常捕获范围，也不改变原版关闭顺序。
        loop.remove_signal_handler(signal.SIGINT)
        await session.close()


def resolve_session(cwd: Path, token: str) -> Path | None:
    """按 ID 前缀查找历史会话记录；``last`` 表示最新一份。"""
    # list_sessions 已按文件修改时间从新到旧排序。
    sessions = list_sessions(cwd)

    if token == "last":
        return sessions[0] if sessions else None

    # 多个前缀匹配时取排序后的第一项；没有匹配则返回 None。
    return next((p for p in sessions if p.stem.startswith(token)), None)
