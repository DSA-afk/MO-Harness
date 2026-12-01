"""Windows 上的 DEV-001 单次开发试验；执行与预算复用现有 Supervisor。"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import platform
import re
import sqlite3
import subprocess
import tarfile
import uuid
from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path, PurePosixPath

from mo_harness.config import ConfigError, ModelSpec, api_key_for, config_dir, load_models, load_secrets
from mo_harness.evaluation.dev001_metrics import assess_dev001_tools
from mo_harness.evaluation.dev001_score import (
    ALLOWED_SKILL, ALLOWED_TOOLS, CASE_VERSION, judge_configuration, score_trial,
)
from mo_harness.extensions.skills import PLAYBOOKS, load_skills
from mo_harness.providers.client import OpenAICompatProvider
from mo_harness.runtime.background_config import capture_runtime
from mo_harness.storage.database import Database, DatabaseError
from mo_harness.storage.task_store import TaskStoreError
from mo_harness.storage.transcript import iter_message_records
from mo_harness.tasks import supervisor
from mo_harness.tasks.service import TaskService

REVISION = "f4b38f788691c06bb13b4d64462ec0e33ea8997c"

PROMPT = f"""一位操作者执行 python -m mo_harness.interfaces.tasks --db demo.db status T --session S。
假设数据库已初始化、版本匹配，后台会话 S 有效，任务 T 已存在，相关记录完好。
S 和 T 代表实际 ID。
1. T 属于 S 时，命令向哪里输出、返回什么信息、退出码是多少？
   请区分任务基本字段与工作状态，分别举例。
2. T 属于另一个会话时，哪里做归属判断？操作者看到什么，
   能否看到该任务的工作状态？
3. 这条查询会更新任务、启动 Worker 或请求模型吗？
   请沿 CLI、服务和存储的实际调用给出依据。
可用 Skill 加载 {ALLOWED_SKILL} 作为查阅方法。只阅读本工作区提供的冻结源码，
交付带文件和函数依据的简短说明。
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


def now():
    return datetime.now(UTC).isoformat()


def configured_price(model: ModelSpec) -> dict | None:
    # 仅使用本机管理员提供的、能按网关和模型精确匹配的计价口径。
    try:
        data = json.loads((config_dir() / "evaluation-prices.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return None
    rates = data.get("rates") if isinstance(data, dict) else None
    if not isinstance(rates, list):
        return None
    matches = [row for row in rates if isinstance(row, dict) and row.get("model") == model.id
               and isinstance(row.get("base_url"), str) and row["base_url"].rstrip("/") == model.base_url.rstrip("/")]
    if len(matches) != 1:
        return None
    price = {key: value for key, value in matches[0].items() if key in {
        "model", "revision", "source", "currency", "input_per_million", "cached_input_per_million",
        "output_per_million", "min_prompt_tokens", "max_prompt_tokens",
    }}
    try:
        json.dumps(price, allow_nan=False)
    except (ValueError, TypeError):
        return None
    return price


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
    parser.add_argument("--judge-model")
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
        models = load_models()
        try:
            model = models[args.model]
            judge = models[args.judge_model] if args.judge_model else model
        except KeyError as error:
            parser.error(f"未配置的模型：{error.args[0]}")
        if args.token_limit < model.context_window:
            parser.error("Token 上限不能低于现有单次请求预留窗口")
        return run_trial(args, model=model, judge=judge, requested_at=now(),
                         pricing=configured_price(model), judge_pricing=configured_price(judge))

    # Web 先登记运行身份；独立进程在产物写完后才公布收尾结果。
    finished = args.directory.parent / "launcher-result.json"
    try:
        receipt = json.loads((finished.parent / "request.json").read_text(encoding="utf-8"))
        if receipt["run_id"] != args.web_run_id.hex or receipt["request"]["model"] != args.model:
            raise ConfigError("评测回执与启动参数不匹配")
        # 从本次回执恢复候选；旧回执和独立 CLI 仍可按模型名加载本地配置。
        spec = ModelSpec(**receipt["model_spec"]) if "model_spec" in receipt else load_models()[args.model]
        if spec is not None and spec.id != args.model:
            raise ConfigError("评测模型配置与启动参数不匹配")
        # 旧回执可能已经发起过执行，其配置没有额外评分请求。
        judge = ModelSpec(**receipt["judge_spec"]) if "judge_spec" in receipt else None
        judge_id = receipt["request"].get("judge_model") or args.model
        if judge is not None and judge.id != judge_id:
            raise ConfigError("评分模型配置与回执不匹配")
        code = run_trial(args, model=spec, judge=judge, requested_at=receipt.get("created_at"),
                         pricing=receipt.get("pricing"), judge_pricing=receipt.get("judge_pricing"))
    except Exception as error:
        save(finished, {"exit_code": 1, "error_type": type(error).__name__, "completed_at": now()})
        raise
    save(finished, {"exit_code": code, "completed_at": now()})
    return code


def run_trial(args, *, model: ModelSpec | None = None, judge: ModelSpec | None = None,
              requested_at=None, pricing=None, judge_pricing=None):
    if model is None:
        model = load_models()[args.model]
    if args.token_limit < model.context_window:
        raise ConfigError("Token 上限不能低于现有单次请求预留窗口")

    # 新工作区和空用户目录隔离外部技能，内置技能只保留本题许可的一项。
    builtin_skills = load_skills([("", PLAYBOOKS)])
    if ALLOWED_SKILL not in builtin_skills:
        raise ConfigError(f"DEV-001 缺少内置技能 {ALLOWED_SKILL}")
    excluded_skills = sorted(set(builtin_skills) - {ALLOWED_SKILL})

    # 在切换用户目录前，从既有受控配置解析密钥，绝不打印或写文件。
    secrets = load_secrets()
    key = api_key_for(model, secrets)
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

    # 执行和评分共用工具清单；根外读取继续由独立规则硬性拒绝。
    tool_names = "|".join(map(re.escape, ALLOWED_TOOLS))
    deny_tool = rf"(?!(?:{tool_names})$).*"
    allowed = re.escape(input_root.as_posix()).replace("/", r"[\\/]")
    outside = rf"^(?!{allowed}(?:[\\/]|$))"
    (config / "deny.toml").write_text(
        "[[rule]]\nid='dev001-tools'\nwhy='本题只允许使用固定的工具'\n"
        "tool=" + json.dumps(deny_tool) + "\n"
        "[[rule]]\nid='dev001-input'\n"
        "why='本题不能读取源码输入之外的文件'\n"
        "read=" + json.dumps(outside) + "\n",
        encoding="utf-8",
    )
    (config / "settings.toml").write_text(
        "default_model=" + json.dumps(model.id) + "\n"
        'permission_mode="default"\nsandbox="off"\nmcp_enabled=false\n'
        "hook_settings=[" + json.dumps(str(config / "hooks.json")) + "]\n"
        "skill_exclude=" + json.dumps(excluded_skills, ensure_ascii=False) + "\n"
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
        protocol = {
            "schema_version": 1,
            "run_id": (args.web_run_id or uuid.uuid4()).hex,
            "trial_id": uuid.uuid4().hex,
            "case_id": "DEV-001",
            "case_version": CASE_VERSION,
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
            "requested_at": requested_at,
            "prompt": PROMPT,
            "python": platform.python_version(),
            "platform": platform.platform(),
            "dependencies": dependencies,
            "tools_allowed": list(ALLOWED_TOOLS),
            "skills_allowed": [ALLOWED_SKILL],
            "retry_policy": "existing_provider_retries_count_in_task_budget",
            "rerun_policy": "no_automatic_trial_rerun",
            "isolation": "application_tool_scope",
        }
        if judge is not None:
            protocol["scorer"] = judge_configuration(judge)
        if pricing is not None:
            protocol["pricing"] = pricing
        if judge_pricing is not None:
            protocol["judge_pricing"] = judge_pricing
        save(control / "protocol.json", protocol)
        args.task_id, args.session = task.task_id, session.session_id

        # 复用原进程监护、取消、旧执行核对和 Job 收尾，不另建执行循环。
        outcome, failure = {}, None
        try:
            outcome = supervisor.run(database, args)
        except Exception as error:
            failure = type(error).__name__
        report, report_error = None, None
        try:
            report = service.read_report(args.session, args.task_id)
            try:
                with service.task_view(args.session, args.task_id) as (connection, _):
                    assess_dev001_tools(connection, args.task_id, input_root, report, protocol["tools_allowed"])
            except (DatabaseError, TaskStoreError, sqlite3.Error, OSError) as error:
                report["tools"]["assessment_error_type"] = type(error).__name__
            save(control / "report.json", report)
        except Exception as error:
            report_error = type(error).__name__

        answer = ""
        if Path(session.transcript_path).is_file():
            for _, message in iter_message_records(
                Path(session.transcript_path)
            ):
                if message.role == "assistant" and not message.tool_uses():
                    answer = message.text()
        answer_path = control / "answer.txt"
        answer_path.write_text(answer, encoding="utf-8")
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
        execution = {
            "execution": outcome,
            "execution_error_type": failure,
            "report_error_type": report_error,
            "input_unchanged": unchanged,
            "runtime_unchanged": after == runtime,
            "answer_present": bool(answer.strip()),
            "quality": "pending" if judge is not None else "not_scored",
            "collected_at": now(),
        }
        save(control / "outcome.json", execution)

    # 候选进程与临时目录配置已退出，裁判只接收落盘答卷，另用原环境解析密钥。
    score = None
    if judge is not None:
        answer = answer_path.read_text(encoding="utf-8")
        scoring = {
            "run_id": protocol["run_id"],
            "trial_id": protocol["trial_id"],
            "answer_sha256": hashlib.sha256(answer.encode("utf-8")).hexdigest(),
            **protocol["scorer"],
            "started_at": now(),
        }
        save(control / "score-request.json", scoring)
        try:
            score = score_trial(
                answer=answer,
                protocol=protocol,
                report=report,
                outcome=execution,
                judge=judge,
                provider=OpenAICompatProvider(secrets=secrets, timeout=scoring["timeout"]),
            )
        except Exception as error:
            # 评分故障单独留痕，保留答卷、账本以及候选执行结论。
            score = {
                "status": "needs_review",
                "error_code": "scorer_error",
                "error_type": type(error).__name__,
                "earned": None,
                "possible": 4,
                "passed": None,
            }
        save(control / "score.json", {**scoring, **score, "finished_at": now()})

    print(json.dumps({
        "control_directory": str(control),
        "task_id": task.task_id,
        "execution": outcome,
        "quality": score["status"] if score else "not_scored",
    }, ensure_ascii=False))
    return 0 if (
        not failure
        and not report_error
        and unchanged
        and after == runtime
        and execution["answer_present"]
        and outcome.get("worker_returncode") == 0
        and outcome.get("task_status") in {"paused", "succeeded"}
    ) else 1


if __name__ == "__main__":
    raise SystemExit(main())
