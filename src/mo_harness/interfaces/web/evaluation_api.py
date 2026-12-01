"""工作台评测入口；启动单次 DEV-001 并读取其执行观测。"""

from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import sys
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import UUID4, Field

from mo_harness.config import ConfigError, api_key_for, load_models, load_secrets, load_settings
from mo_harness.evaluation import dev001_trial
from mo_harness.interfaces.web.task_api import Limits, authorize_local
from mo_harness.storage.database import Database, DatabaseError
from mo_harness.storage.task_store import TaskStoreError
from mo_harness.tasks.models import ContractError
from mo_harness.tasks.service import TaskService
from mo_harness.tasks.supervisor import _spawn


_RUN_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_LOCAL_PATH = re.compile(r"""(["'])(?:[A-Za-z]:[\\/]|\\\\|/)[^"'\r\n]*\1""")
_DEV_CASE = {
    "id": "DEV-001",
    "title": "后台任务状态查询",
    "description": "阅读冻结源码，解释查询结果、归属判断和执行边界。",
}
_DONE = {"paused", "succeeded", "failed", "cancelled", "needs_review"}


class EvaluationSubmission(Limits):
    # 浏览器把 UUID 按 JSON 字符串提交；其余字段继续按原契约严格校验。
    request_key: UUID4 = Field(strict=False)
    model: str = Field(min_length=1, max_length=200)


def _configured_models():
    # 从工作台同一套配置读取；接口只公开配置齐全的模型名。
    if os.name != "nt":
        return {}
    try:
        specs, secrets = load_models(), load_secrets()
    except (ConfigError, OSError, ValueError):
        return {}
    available = {}
    for name, spec in specs.items():
        try:
            api_key_for(spec, secrets)
        except ConfigError:
            continue
        available[name] = spec
    return available


def _artifact(path: Path, *, directory: bool = False) -> bool:
    # 固定路径上的链接或目录联接不能把只读入口转向其它项目或试验。
    try:
        present = path.is_dir() if directory else path.is_file()
        return present and path.resolve(strict=True) == path
    except (OSError, RuntimeError):
        return False


def _text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8") if _artifact(path) else None
    except (OSError, UnicodeError):
        return None


def _json(path: Path) -> dict | None:
    raw = _text(path)
    if raw is None:
        return None
    try:
        item = json.loads(raw)
    except ValueError:
        return None
    return item if isinstance(item, dict) else None


def _rows(value) -> list[dict]:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _scalars(value: dict, names: tuple[str, ...]) -> dict:
    # 协议和结论投影只公开已知标量，不带控制目录、模型网关或密钥配置。
    return {
        name: value[name] for name in names
        if name in value and type(value[name]) in (str, int, bool, type(None))
    }


def _children(root: Path) -> list[Path]:
    if not _artifact(root, directory=True):
        return []
    try:
        return [item for item in root.iterdir() if _artifact(item, directory=True)]
    except OSError:
        return []


def _run_id(value) -> bool:
    return isinstance(value, str) and _RUN_ID.fullmatch(value) is not None


def _fixture(model) -> bool:
    return isinstance(model, str) and "fixture" in model.casefold()


def _public_text(value) -> str | None:
    # 保留原始失败文字，只遮蔽报告中带引号的本地绝对路径。
    return _LOCAL_PATH.sub(r"\1<本地路径>\1", value) if isinstance(value, str) else None


def _catalog(cwd: Path, benchmark: Path) -> list[dict]:
    legacy = _text(cwd / "evals" / "cases.toml")
    try:
        cases = _rows(tomllib.loads(legacy).get("case")) if legacy else []
    except tomllib.TOMLDecodeError:
        cases = []
    benchmark_tasks = _rows((_json(benchmark / "tasks.json") or {}).get("tasks"))
    return [
        {"id": row["id"], "source": "legacy", "category": row.get("area"),
         "title": row["id"], "status": "unknown"}
        for row in cases if isinstance(row.get("id"), str)
    ] + [
        {"id": row["id"], "source": "benchmark", "category": row.get("category"),
         "title": row.get("description"), "status": row.get("status"), "track": row.get("track")}
        for row in benchmark_tasks if isinstance(row.get("id"), str)
    ] + [
        {"id": _DEV_CASE["id"], "source": "dev001", "category": "开发题",
         "title": _DEV_CASE["title"], "status": "unknown"},
    ]


def _benchmark_run(directory: Path, *, detail: bool) -> dict | None:
    protocol = _json(directory / "manifest.json") or {}
    run_id = protocol.get("experiment_id")
    raw = _text(directory / "results.jsonl")
    if not _run_id(run_id) or run_id != directory.name or raw is None:
        return None
    try:
        rows = _rows([json.loads(line) for line in raw.splitlines() if line.strip()])
    except ValueError:
        return None
    rows = [row for row in rows if row.get("experiment_id") == run_id]
    if not rows:
        return None
    summary = _json(directory / "summary.json") or {}
    complete = summary.get("collection_complete_and_exit_zero")
    models = {row["model"] for row in rows if isinstance(row.get("model"), str)}
    run = {
        "run_id": run_id,
        "source": "benchmark",
        "created_at": protocol.get("started_utc"),
        "case_id": "受控基准",
        "model": next(iter(models)) if len(models) == 1 else None,
        "fixture": any(_fixture(model) for model in models),
        "status": "completed" if complete is True else "failed" if complete is False else "unknown",
        "revision": protocol.get("git_commit"),
        "dataset_version": protocol.get("dataset_version"),
    }
    if detail:
        results = []
        for row in rows:
            if not isinstance(row.get("task_id"), str):
                continue
            status, reason = row.get("status"), row.get("failure_reason")
            if status == "error" and isinstance(reason, str) and reason.startswith("failed on setup"):
                status = "setup_error"
            elif status in ("failed", "error"):
                status = "failed"
            elif status != "passed":
                status = "unknown"
            elapsed = row.get("harness_duration_seconds")
            results.append({
                "task_id": row["task_id"],
                "status": status,
                "duration_seconds": (
                    elapsed if type(elapsed) in (int, float) and elapsed >= 0 and math.isfinite(elapsed) else None
                ),
                "failure_reason": _public_text(reason),
            })
        run.update(
            report=None,
            protocol=_scalars(protocol, ("experiment_id", "dataset_version", "started_utc", "git_commit")),
            outcome=_scalars(summary, ("selected", "passed", "failed", "error", "skipped", "limitation")),
            results=results,
        )
    return run


def _dev_run(directory: Path, protocol: dict, *, detail: bool) -> dict | None:
    # 试验 ID 可以不同于目录名。只从指定根目录内发现协议，并用协议配对会话、任务。
    control = directory / "control"
    run_id, session_id, task_id = (protocol.get(key) for key in ("run_id", "session_id", "task_id"))
    if protocol.get("case_id") != _DEV_CASE["id"] or not all(map(_run_id, (run_id, session_id, task_id))):
        return None
    raw_outcome = _json(control / "outcome.json") or {}
    execution = raw_outcome.get("execution")
    execution = execution if isinstance(execution, dict) and execution.get("task_id") == task_id else {}
    model = protocol.get("model")
    model = model.get("id") if isinstance(model, dict) else model
    model = model if isinstance(model, str) else None
    task, report = None, None
    database = control / "tasks.sqlite3"
    if _artifact(database):
        try:
            service = TaskService(Database(database))
            task = service.get_task(session_id, task_id)
            if detail:
                report = service.read_report(session_id, task_id)
        except (ContractError, TaskStoreError):
            # 归属拒绝后隐藏整条运行；不降级读取可能属于其它任务的产物。
            return None
        except (DatabaseError, sqlite3.Error, OSError):
            # 数据库未保留或无法打开时，可读取同一会话任务的已保存报告。
            report = None
    if detail and report is None:
        recorded = _json(control / "report.json")
        if recorded and any(
            row.get("task_id") == task_id and row.get("session_id") == session_id
            for row in _rows(recorded.get("tasks"))
        ):
            report = recorded

    status = task.status.value if task is not None else execution.get("task_status") or "unknown"
    created_at = task.created_at.isoformat() if task is not None else protocol.get("created_at")
    run = {
        "run_id": run_id, "source": "dev001", "created_at": created_at,
        "case_id": _DEV_CASE["id"], "model": model, "fixture": _fixture(model),
        "status": status, "revision": protocol.get("source_revision"),
    }
    if detail:
        run.update(
            task={"task_id": task_id, "status": status},
            report=report,
            protocol=_scalars(protocol, ("run_id", "trial_id", "case_id", "case_version",
                                         "data_use", "source_revision", "created_at")),
            outcome={
                **_scalars(raw_outcome, ("quality", "execution_error_type", "report_error_type",
                                         "input_unchanged", "runtime_unchanged", "answer_present")),
                "execution": _scalars(execution, ("task_id", "task_status", "worker_returncode")),
            },
            answer=_public_text(_text(control / "answer.txt")),
            # 运行结论仅描述执行本身；尚未独立评分时，星图得分和总耗时保持未知。
            results=[{"task_id": _DEV_CASE["id"], "status": "unknown", "duration_seconds": None,
                      "failure_reason": None}],
        )
    return run


def evaluation_router(*, cwd: Path, token: str, origins: set[str]) -> APIRouter:
    cwd = cwd.resolve()
    benchmark = cwd / "docs" / "career-audit" / "2026-11-17" / "benchmark"
    dev_root = cwd / ".local" / "evaluations" / "runs"
    launch_lock = Lock()
    launchers = {}

    def authorize(request: Request, response: Response):
        authorize_local(request, response, token=token, origins=origins)

    router = APIRouter(prefix="/api/evaluations", dependencies=[Depends(authorize)])

    def web_run(directory: Path, receipt: dict, *, detail: bool):
        run_id = receipt.get("run_id")
        if run_id != directory.name or not isinstance(receipt.get("request"), dict):
            return None
        with launch_lock:
            process = launchers.get(run_id)
            active = process is not None and process.poll() is None
            if process is not None and not active:
                launchers.pop(run_id)
            finished = _json(directory / "launcher-result.json")

        # 先读收尾标记再读产物，避免同一次轮询把旧快照当成已收尾结果。
        trial = directory / "trial"
        protocol = _json(trial / "control" / "protocol.json") or {}
        run = _dev_run(trial, protocol, detail=detail) if protocol.get("run_id") == run_id else None
        if run is None:
            model = receipt["request"].get("model")
            run = {
                "run_id": run_id, "source": "dev001", "case_id": _DEV_CASE["id"],
                "model": model, "fixture": _fixture(model), "created_at": receipt.get("created_at"),
                "status": "starting", "revision": dev001_trial.REVISION,
            }

        # SQLite 任务可能先结束；等启动器确认答卷和报告的收尾再停止前端轮询。
        status = run["status"]
        if finished is not None:
            if finished.get("exit_code") != 0 and status not in {"cancelled", "needs_review"}:
                run.update(status="failed", message="试验未完成，请查看已保存的执行报告。")
                if finished.get("error_type"):
                    run["message"] = "试验启动或收尾失败，诊断保存在本次试验目录。"
            elif status not in _DONE:
                run.update(status="needs_review", message="启动器已退出，试验终态需核对。")
        elif active:
            if status in _DONE:
                run["status"] = "collecting"
        else:
            # 服务重启或启动器异常退出后没有收尾证据。保留提交身份，不重发模型请求。
            run.update(status="needs_review", message="缺少启动器收尾记录，请刷新核对原试验。")
        if detail:
            run["configuration"] = _scalars(
                receipt["request"], ("model", "max_requests", "token_limit", "timeout"),
            )
        return run

    def records(run_id: str | None = None):
        for directory in _children(benchmark / "runs"):
            if run_id is None or directory.name == run_id:
                record = _benchmark_run(directory, detail=run_id is not None)
                if record is not None:
                    yield record
        for directory in _children(dev_root):
            receipt = _json(directory / "request.json")
            if receipt is not None:
                if run_id is None or directory.name == run_id:
                    record = web_run(directory, receipt, detail=run_id is not None)
                    if record is not None:
                        yield record
                continue
            protocol = _json(directory / "control" / "protocol.json") or {}
            if run_id is None or protocol.get("run_id") == run_id:
                record = _dev_run(directory, protocol, detail=run_id is not None)
                if record is not None:
                    yield record

    @router.get("/context")
    def context():
        specs = _configured_models()
        default_model = None
        if specs:
            try:
                selected = load_settings().default_model
            except (ConfigError, OSError, ValueError):
                selected = None
            default_model = selected if selected in specs else next(iter(specs))
        return {
            "available": bool(specs), "message": "启动 DEV-001 需要 Windows 和已配置凭证的模型。",
            "case": _DEV_CASE, "models": list(specs), "default_model": default_model,
            "sources": [
                {"id": "benchmark", "label": "基准目录", "available": _artifact(benchmark / "tasks.json")},
                {"id": "legacy", "label": "旧题集", "available": _artifact(cwd / "evals" / "cases.toml")},
                {"id": "dev001", "label": "DEV-001 试验", "available": bool(_children(dev_root))},
            ],
        }

    @router.get("/catalog")
    def catalog():
        return {"tasks": _catalog(cwd, benchmark)}

    @router.get("/runs")
    def runs():
        return {"runs": sorted(records(), key=lambda run: str(run["created_at"] or ""), reverse=True)}

    @router.post("/runs", status_code=202)
    def submit(body: EvaluationSubmission):
        run_id = body.request_key.hex
        directory = dev_root / run_id
        parameters = body.model_dump(mode="json")
        with launch_lock:
            try:
                if dev_root.resolve() != dev_root or directory.resolve() != directory:
                    raise HTTPException(409, "评测运行目录身份冲突")
                receipt = _json(directory / "request.json")
                if receipt is not None:
                    if receipt.get("run_id") != run_id or receipt.get("request") != parameters:
                        raise HTTPException(409, "该提交键已经对应另一份试验配置")
                else:
                    if directory.exists():
                        raise HTTPException(503, "原提交的登记尚未确认，请保留提交键")
                    spec = _configured_models().get(body.model)
                    if spec is None:
                        raise HTTPException(400, "所选模型不可用，请核对模型配置与凭证")
                    if body.token_limit < spec.context_window:
                        raise HTTPException(400, f"Token 额度至少要覆盖一次请求预留（{spec.context_window}）")
                    if max(body.max_requests, body.token_limit, body.timeout) > 2**53 - 1:
                        raise HTTPException(400, "预算超出可用整数范围")

                    # 独占目录给同一提交键最多一次启动权。先保存回执再派发子进程。
                    directory.mkdir(parents=True, exist_ok=False)
                    receipt = {
                        "run_id": run_id, "request": parameters,
                        "created_at": datetime.now(UTC).isoformat(),
                    }
                    dev001_trial.save(directory / "request.json", receipt)
                    command = [
                        sys.executable, "-B", "-X", "utf8", "-m", "mo_harness.evaluation.dev001_trial",
                        "--directory", str(directory / "trial"), "--web-run-id", run_id,
                        f"--model={body.model}", "--max-requests", str(body.max_requests),
                        "--token-limit", str(body.token_limit), "--timeout", str(body.timeout),
                    ]
                    try:
                        launchers[run_id] = _spawn(command, directory / "launcher.log", detached=True)
                    except OSError as error:
                        dev001_trial.save(directory / "launcher-result.json", {
                            "exit_code": 1, "error_type": type(error).__name__,
                        })
            except (OSError, RuntimeError) as error:
                raise HTTPException(503, "无法确认试验启动，请保留提交键后重试") from error
        return web_run(directory, receipt, detail=True)

    @router.get("/runs/{run_id}")
    def detail(run_id: str):
        matches = list(records(run_id)) if _run_id(run_id) else []
        if len(matches) != 1:
            raise HTTPException(404, "未找到这次评测记录")
        return matches[0]

    return router
