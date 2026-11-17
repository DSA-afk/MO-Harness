"""``mo-harness`` 命令行入口。

mo-harness                        在当前目录启动交互式会话
mo-harness -p "问题"              执行一次无界面轮次；输出答案，成功时退出码 0
mo-harness --resume last          恢复当前目录最近的会话
mo-harness -p "任务" --agent NAME 以无界面模式运行指定子代理并输出报告（用于脚本和 Hook）
mo-harness --web                  在本地浏览器窗口中打开同一会话（仅 127.0.0.1）
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from mo_harness import __version__
from mo_harness.config import (
    ConfigError,
    ModelSpec,
    api_key_for,
    config_dir,
    load_models,
    load_secrets,
    load_settings,
)
from mo_harness.extensions.mcp_client import (
    McpError,
    McpManager,
    default_mcp_files,
    load_server_configs,
)
from mo_harness.interfaces.repl.terminal import (
    Printer,
    TerminalApprover,
    repl,
    resolve_session,
)
from mo_harness.providers.client import OpenAICompatProvider
from mo_harness.runtime.loop import Session
from mo_harness.security import processes
from mo_harness.security.permissions import MODES


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    # argv 为 None 时由 argparse 读取进程命令行。
    # 此函数只解析参数，不读取模型配置，也不启动 Session。
    parser = argparse.ArgumentParser(
        prog="mo-harness", description="AgentForge Harness"
    )
    parser.add_argument("-p", "--print", dest="prompt", help="执行一次任务后退出")
    parser.add_argument("--model", help="models.toml 中的模型 ID")
    parser.add_argument("--mode", choices=MODES, help="权限模式")
    parser.add_argument(
        "--resume", metavar="ID", help="会话 ID 前缀，或用 last 恢复最近会话"
    )
    parser.add_argument("--cwd", type=Path, default=Path.cwd(), help="项目目录")
    parser.add_argument("--no-hooks", action="store_true", help="禁用所有 Hook")
    parser.add_argument("--no-mcp", action="store_true", help="禁用 MCP 服务")
    parser.add_argument(
        "--agent", metavar="NAME", help="配合 -p 使用：运行指定子 Agent 并输出报告"
    )

    # 多次 --allow 按出现顺序收集到列表，稍后追加到配置中的允许规则。
    parser.add_argument(
        "--allow",
        action="append",
        default=[],
        metavar="PATTERN",
        help="无需确认的工具名称匹配规则（可重复指定）；强制拒绝规则仍然生效",
    )
    parser.add_argument("--web", action="store_true", help="启动本地 Web 界面")
    # 可覆盖后台任务库路径；不传时由工作台提供默认库及页面启用入口。
    parser.add_argument(
        "--task-db",
        type=Path,
        help="Web 后台任务库（可在页面点击启用；默认当前目录/.local/tasks.db）",
    )
    parser.add_argument(
        "--port", type=int, default=8765, help="Web 界面端口（默认 8765）"
    )
    parser.add_argument(
        "--open",
        action="store_true",
        help="启动 Web 界面并打开独立浏览器窗口（包含 --web）",
    )

    # 资源下载是独立命令分支，在 main() 中先于会话装配处理。
    parser.add_argument(
        "--vendor-monaco",
        action="store_true",
        help="下载代码查看器、3D 库及字体供离线使用（校验 SHA-512）",
    )
    parser.add_argument(
        "--version", action="version", version=f"mo-harness {__version__}"
    )
    return parser.parse_args(argv)


async def run(args: argparse.Namespace) -> int:
    # 先读取设置，再应用命令行覆盖；允许规则采用追加方式。
    settings = load_settings()
    if args.mode:
        settings.permission_mode = args.mode
    settings.mcp_allow = [*settings.mcp_allow, *args.allow]

    # -p - 从标准输入读取提示词，供脚本或 Hook 通过管道调用。
    # 保留读取后 strip 的行为，后续分支按提示词是否非空判断。
    if args.prompt == "-":
        args.prompt = sys.stdin.read().strip()
    if args.agent and not args.prompt:
        raise ConfigError("--agent 需要配合 -p 指定子 Agent 的任务")

    # 命令行模型优先于默认模型；密钥在 Session 构造前立即验证。
    models = load_models()
    model_id = args.model or settings.default_model
    if model_id not in models:
        raise ConfigError(f"未知模型 {model_id}；已配置：{', '.join(models)}")
    secrets = load_secrets()
    api_key_for(models[model_id], secrets)

    # 恢复参数转换为实际转录文件路径，找不到时按配置错误退出。
    resume_from = None
    if args.resume:
        resume_from = resolve_session(args.cwd, args.resume)
        if resume_from is None:
            raise ConfigError(f"目录 {args.cwd} 下未找到匹配 {args.resume!r} 的会话")

    # 仅在配置启用且命令行未禁用时装配 MCP 管理器。
    # 显式配置文件列表非空时使用该列表，否则使用默认查找位置。
    # 构造 McpManager 不等于连接服务器，连接发生在后续生命周期中。
    mcp = None
    if settings.mcp_enabled and not args.no_mcp:
        files = [Path(p).expanduser() for p in settings.mcp_files]
        try:
            configs = load_server_configs(
                files or default_mcp_files(args.cwd.resolve())
            )
        except McpError as exc:
            raise ConfigError(str(exc)) from exc
        if configs:
            mcp = McpManager(configs, log_dir=config_dir() / "logs")

    # TerminalApprover 需要访问 Session，但 Session 尚未构造完成。
    # 用列表和延迟调用的 lambda 解决这一装配顺序问题。
    holder: list[Session] = []
    session = Session(
        cwd=args.cwd,
        model=models[model_id],
        provider=OpenAICompatProvider(secrets),
        settings=settings,
        approver=None if args.prompt else TerminalApprover(lambda: holder[0]),
        hook_settings=[] if args.no_hooks else None,
        resume_from=resume_from,
        mcp=mcp,
        models=models,
    )
    holder.append(session)

    # 在 asyncio.run 的最终任务取消之前收尾；启动失败、REPL 和 Web 异常也覆盖。
    if args.agent:
        # --agent 可能由 Stop Hook 调用，只收尾资源，不能递归触发 SessionEnd。
        steps = [session.hooks.close, lambda: session._retry_startups(final=True)]
        if mcp is not None:
            steps.append(mcp.close)
    else:
        steps = [session.close]
    async with processes.cleanup_on_exit(*steps):
        return await _run_session(args, session, models)


async def _run_session(args: argparse.Namespace, session: Session, models: dict[str, ModelSpec]) -> int:
    """执行已经装配的界面／单轮分支；外层统一负责退出时的资源收尾。"""
    # Web 分支优先于终端和无界面分支。
    # 只在进入 Web 分支时导入其服务模块；此 try 仅覆盖导入动作。
    if args.web or args.open:
        try:
            from mo_harness.interfaces.web.server import serve
        except ImportError as exc:
            raise ConfigError(
                f"Web 界面需要额外依赖：pip install 'mo-harness[web]'（{exc}）"
            ) from exc

        # --web 启动服务；是否打开独立窗口由 --open 决定。
        # Session 的启动与关闭交给 Web 应用的生命周期。
        await serve(session, models, args.port,
            open_window=args.open, task_db=args.task_db,)
        return 0

    # 没有非空提示词时进入终端交互，由 repl 管理会话生命周期。
    if not args.prompt:
        await repl(session, models)
        return 0

    # 无界面模式只将 Notice 和 HookBlocked 交给 Printer。
    # 注意：冻结 Printer.line 使用 stdout，这些通知会与最终答案共用输出流；
    # 保留实际行为，不沿用原注释中“输出到 stderr”的错误说明。
    quiet = Printer(color=False)
    session.bus.subscribe(lambda event: quiet(event) if _is_problem(event) else None)

    if args.agent:
        # 此分支不调用父 Session 的 start/close。
        # Stop Hook 可能正是调用方，不能通过会话 Hook 再次启动自身。
        if args.agent not in session.agents:
            raise ConfigError(
                f"未知子 Agent {args.agent}；可用：{', '.join(session.agents)}"
            )

        # 连接失败也由外层资源关闭边界处理；这里不再另建关闭路径。
        await session.connect_mcp()
        report = await session.run_agent(args.agent, args.prompt)

        print(report.content)
        return 1 if report.is_error else 0

    # 外层退出边界保证 start／send 失败时仍执行 close。
    await session.start()
    ended = await session.send(args.prompt)
    # 正常答案仍在资源关闭成功后输出；外层重复 close 共享任务。
    await session.close()
    print(ended.text)
    return 0 if ended.reason == "done" else 1


def _is_problem(event: object) -> bool:
    # 延迟导入事件模块；这里按事件类型筛选，不按 Notice.level 筛选。
    from mo_harness.core import events as ev

    return isinstance(event, (ev.Notice, ev.HookBlocked))


def vendor_monaco_command() -> int:
    # 只有显式执行资源下载命令时，才导入并调用下载实现。
    from mo_harness.interfaces.web.vendor import (
        VendorError,
        vendor_design,
        vendor_monaco,
    )

    try:
        # 顺序保留：先下载 Monaco，再下载 three.js 与字体。
        root, count = vendor_monaco()
        design_root, design_count = vendor_design()
    except (VendorError, OSError) as exc:
        print(f"mo-harness: {exc}", file=sys.stderr)
        return 1

    print(f"代码查看器已就绪：{count} 个文件，目录 {root}")
    print(f"3D 视图与字体已就绪：{design_count} 个文件，目录 {design_root}")
    print("界面资源已备齐，可离线加载")
    return 0


def main(argv: list[str] | None = None) -> int:
    # 参数解析和资源下载分支均位于下方 try 之外，保持原版异常边界。
    args = parse_args(argv)
    if args.vendor_monaco:
        return vendor_monaco_command()

    try:
        # 将同步命令行入口接到异步会话执行流程，返回其整数退出码。
        return asyncio.run(run(args))
    except ConfigError as exc:
        print(f"mo-harness: {exc}", file=sys.stderr)
        return exc.code  # 2：缺少有效 API Key；3：其他配置错误。
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    # 以模块方式执行时，将 main() 的返回值交给进程退出机制。
    sys.exit(main())
