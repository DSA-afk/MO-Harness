"""Windows 上的 DEV-001 单次开发试验；执行与预算复用现有 Supervisor。"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import platform
import re
import subprocess
import tarfile
import uuid
from contextlib import contextmanager
from dataclasses import asdict
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path, PurePosixPath

from mo_harness.config import api_key_for, load_models, load_secrets
from mo_harness.runtime.background_config import capture_runtime
from mo_harness.storage.database import Database
from mo_harness.storage.transcript import iter_message_records
from mo_harness.tasks import supervisor
from mo_harness.tasks.service import TaskService

REVISION = "f4b38f788691c06bb13b4d64462ec0e33ea8997c"

PROMPT = """一位操作者执行 python -m mo_harness.interfaces.tasks --db demo.db status T --session S。
假设数据库已初始化、版本匹配，后台会话 S 有效，任务 T 已存在，相关记录完好。
S 和 T 代表实际 ID。
1. T 属于 S 时，命令向哪里输出、返回什么信息、退出码是多少？
   请区分任务基本字段与工作状态，分别举例。
2. T 属于另一个会话时，哪里做归属判断？操作者看到什么，
   能否看到该任务的工作状态？
3. 这条查询会更新任务、启动 Worker 或请求模型吗？
   请沿 CLI、服务和存储的实际调用给出依据。
只阅读本工作区提供的冻结源码，交付带文件和函数依据的简短说明。
"""


def hashes(root):
    # 记录实际输入/运行器文件；Python 字节码不属于本次源码身份。
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(
            path.read_bytes()
        ).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
        and "__pycache__" not in path.parts
        and path.suffix != ".pyc"
    }


def save(path, value):
    # 协议和结果均独占创建，重复执行不能覆盖旧试验。
    with path.open("x", encoding="utf-8") as stream:
        json.dump(
            value, stream, ensure_ascii=False,
            indent=2, allow_nan=False,
        )


@contextmanager
def environment(values):
    previous = {key: os.environ.get(key) for key in values}
    try:
        os.environ.update(values)
        yield
    finally:
        # 只影响本次进程及其子进程，结束后恢复原环境；密钥不落盘。
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def archive(repo):
    # 仅从固定提交读取 src，不把当前 docs 中的题解提供给 Agent。
    return subprocess.run(
        [
            "git", "-C", str(repo), "archive",
            "--format=tar", REVISION, "src",
        ],
        check=True,
        capture_output=True,
    ).stdout


def prepare_input(content, target):
    # 只接收普通文件/目录；拒绝归档中的链接和越界成员。
    with tarfile.open(fileobj=io.BytesIO(content), mode="r:") as source:
        for item in source.getmembers():
            name = PurePosixPath(item.name)
            if (
                name.is_absolute()
                or ".." in name.parts
                or name.parts[0] != "src"
            ):
                raise ValueError("输入归档成员越界")
            destination = target.joinpath(*name.parts)
            if item.isdir():
                destination.mkdir(parents=True, exist_ok=True)
            elif item.isfile():
                destination.parent.mkdir(parents=True, exist_ok=True)
                with source.extractfile(item) as stream:
                    destination.write_bytes(stream.read())
            else:
                raise ValueError("输入归档不能包含链接或特殊文件")
    if not (target / "src/mo_harness/interfaces/tasks.py").is_file():
        raise ValueError("输入缺少 DEV-001 的 CLI 源码")


def main(argv=None):
    parser = argparse.ArgumentParser(description="DEV-001 单次受控开发试验")
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--max-requests", type=int, required=True)
    parser.add_argument("--token-limit", type=int, required=True)
    parser.add_argument("--timeout", type=int, required=True)
    parser.add_argument("--web-run-id", type=uuid.UUID)
    args = parser.parse_args(argv)
    if os.name != "nt":
        parser.error("本入口首批仅验证 Windows")
    if min(args.max_requests, args.token_limit, args.timeout) <= 0:
        parser.error("预算必须为正整数")

    if args.web_run_id is None:
        return run_trial(args)

    # Web 先登记运行身份；独立进程在产物写完后才公布收尾结果。
    finished = args.directory.parent / "launcher-result.json"
    try:
        code = run_trial(args)
    except Exception as error:
        save(finished, {"exit_code": 1, "error_type": type(error).__name__})
        raise
    save(finished, {"exit_code": code})
    return code


def run_trial(args):
    model = load_models()[args.model]
    if args.token_limit < model.context_window:
        parser.error("Token 上限不能低于现有单次请求预留窗口")

    # 在切换用户目录前，从既有受控配置解析密钥，绝不打印或写文件。
    key = api_key_for(model, load_secrets())
    repo = Path(__file__).resolve().parents[3]
    frozen = archive(repo)
    directory = args.directory.expanduser().resolve()
    directory.mkdir(parents=True, exist_ok=False)
    workspace = directory / "workspace"
    input_root = workspace / "input"
    control = directory / "control"
    home = directory / "home"
    for path in (input_root, control, home):
        path.mkdir(parents=True)
    prepare_input(frozen, input_root)
    inputs = hashes(input_root)
    runtime = hashes(repo / "src/mo_harness")
    runtime.update({
        "../" + name: hashlib.sha256(
            (repo / name).read_bytes()
        ).hexdigest()
        for name in ("pyproject.toml", "models.toml")
    })

    config = control / "config"
    config.mkdir()
    save(config / "hooks.json", {})
    public_model = asdict(model)
    public_model.pop("id")
    save(
        config / "web-models.json",
        {"models": {model.id: public_model}, "keys": {}},
    )

    # 新父目录与空用户目录隔开自动规则/Skill 来源；
    # 工具再硬性拒绝根外读取，兼容 Windows 的两种路径分隔符。
    allowed = re.escape(input_root.as_posix()).replace("/", r"[\\/]")
    outside = rf"^(?!{allowed}(?:[\\/]|$))"
    (config / "deny.toml").write_text(
        "[[rule]]\nid='dev001-tools'\nwhy='本题只允许读取冻结源码'\n"
        "tool='(?!(?:Read|Glob|Grep)$).*'\n"
        "[[rule]]\nid='dev001-input'\n"
        "why='本题不能读取源码输入之外的文件'\n"
        "read=" + json.dumps(outside) + "\n",
        encoding="utf-8",
    )
    (config / "settings.toml").write_text(
        "default_model=" + json.dumps(model.id) + "\n"
        'permission_mode="default"\nsandbox="off"\nmcp_enabled=false\n'
        "hook_settings=[" + json.dumps(str(config / "hooks.json")) + "]\n"
        f"max_requests_per_turn={args.max_requests}\n",
        encoding="utf-8",
    )
    limits = {
        name: getattr(args, name)
        for name in ("max_requests", "token_limit", "timeout")
    }
    dependencies = {}
    for name in ("httpx", "psutil"):
        try:
            dependencies[name] = version(name)
        except PackageNotFoundError:
            dependencies[name] = None

    values = {
        "USERPROFILE": str(home),
        "AGENTFORGE_HARNESS_CONFIG": str(config),
        "AGENTFORGE_WORKSPACE": str(workspace),
        "AGENTFORGE_SESSIONS_DIR": str(control / "sessions"),
        model.key_env: key,
    }
    with environment(values):
        if Path.home().resolve() != home:
            raise RuntimeError("本次空用户目录未生效，模型尚未启动")
        database = Database(control / "tasks.sqlite3")
        database.initialize()
        service = TaskService(database)
        profile = capture_runtime(input_root, model.id)
        session = service.create_session(profile)
        task = service.submit(
            session.session_id,
            PROMPT,
            request_key="DEV-001:1",
            execution_limits=limits,
        ).task

        # 必须先保存协议与任务引用，再允许 Supervisor 发出模型请求。
        save(control / "protocol.json", {
            "schema_version": 1,
            "run_id": (args.web_run_id or uuid.uuid4()).hex,
            "trial_id": uuid.uuid4().hex,
            "case_id": "DEV-001",
            "case_version": 2,
            "data_use": "development",
            "planned_trials": 1,
            "source_revision": REVISION,
            "input_files": inputs,
            "runtime_files": runtime,
            "model": asdict(model),
            "profile_sha256": profile.sha256,
            "session_id": session.session_id,
            "task_id": task.task_id,
            "limits": limits,
            "prompt": PROMPT,
            "python": platform.python_version(),
            "platform": platform.platform(),
            "dependencies": dependencies,
            "tools_allowed": ["Read", "Glob", "Grep"],
            "retry_policy": "existing_provider_retries_count_in_task_budget",
            "rerun_policy": "no_automatic_trial_rerun",
            "isolation": "application_tool_scope",
        })
        args.task_id, args.session = task.task_id, session.session_id

        # 复用原进程监护、取消、旧执行核对和 Job 收尾，不另建执行循环。
        outcome, failure = {}, None
        try:
            outcome = supervisor.run(database, args)
        except Exception as error:
            failure = type(error).__name__
        report_error = None
        try:
            save(
                control / "report.json",
                service.read_report(args.session, args.task_id),
            )
        except Exception as error:
            report_error = type(error).__name__

        answer = ""
        if Path(session.transcript_path).is_file():
            for _, message in iter_message_records(
                Path(session.transcript_path)
            ):
                if message.role == "assistant" and not message.tool_uses():
                    answer = message.text()
        (control / "answer.txt").write_text(answer, encoding="utf-8")
        unchanged = hashes(input_root) == inputs

        # 运行器源码发生并行修改时，保留结果并标记版本漂移，
        # 不当作固定版本试验。
        after = hashes(repo / "src/mo_harness")
        after.update({
            "../" + name: hashlib.sha256(
                (repo / name).read_bytes()
            ).hexdigest()
            for name in ("pyproject.toml", "models.toml")
        })
        save(control / "outcome.json", {
            "execution": outcome,
            "execution_error_type": failure,
            "report_error_type": report_error,
            "input_unchanged": unchanged,
            "runtime_unchanged": after == runtime,
            "answer_present": bool(answer),
            "quality": "not_scored",
        })

    print(json.dumps({
        "control_directory": str(control),
        "task_id": task.task_id,
        "execution": outcome,
        "quality": "not_scored",
    }, ensure_ascii=False))
    return 0 if (
        not failure
        and not report_error
        and unchanged
        and after == runtime
        and answer
        and outcome.get("worker_returncode") == 0
        and outcome.get("task_status") in {"paused", "succeeded"}
    ) else 1


if __name__ == "__main__":
    raise SystemExit(main())
