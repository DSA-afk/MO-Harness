"""工作台评测入口；启动单次 DEV-001 并读取其执行观测。"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import tomllib
from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import UUID4, Field

from mo_harness.config import ConfigError, ModelSpec, api_key_for, load_settings
from mo_harness.evaluation import dev001_trial
from mo_harness.evaluation.dev001_metrics import build_dev001_metrics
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
_SCORE_DONE = {"scored", "skipped", "needs_review"}


class EvaluationSubmission(Limits):
    # 浏览器把 UUID 按 JSON 字符串提交；其余字段继续按原契约严格校验。
    request_key: UUID4 = Field(strict=False)
    model: str = Field(min_length=1, max_length=200)
    judge_model: str | None = Field(default=None, min_length=1, max_length=200)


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


def _score_details(control: Path, protocol: dict, *, detail: bool, answer: str | None) -> dict:
    scorer = protocol.get("scorer")
    if not isinstance(scorer, dict):
        return {"status": "not_scored"}
    started = _json(control / "score-request.json") or {}
    saved = _json(control / "score.json")
    if saved is None:
        return {
            "status": "grading" if started else "pending",
            "model": scorer.get("model"), "started_at": started.get("started_at"),
        }
    # 评分必须与原试验及答卷配对，历史记录的 GET 不发起或重试收费请求。
    identity = ("run_id", "trial_id")
    versions = ("rubric_version", "scorer_version", "model", "model_config_sha256")
    if (
        not all(saved.get(key) == protocol.get(key) for key in identity)
        or not all(saved.get(key) == scorer.get(key) for key in versions)
        or saved.get("status") not in _SCORE_DONE
        or answer is None
        or saved.get("answer_sha256") != hashlib.sha256(answer.encode("utf-8")).hexdigest()
    ):
        return {"status": "needs_review", "error_code": "score_identity_mismatch"}
    public = _scalars(saved, ("status", "model", "rubric_version", "scorer_version",
                              "earned", "possible", "passed", "started_at", "finished_at", "error_code"))
    if detail:
        usage = saved.get("usage")
        public["usage"] = _scalars(usage, ("requests", "prompt_tokens", "completion_tokens", "total_tokens", "cached_tokens")) if isinstance(usage, dict) else None
        for name, fields in (
            ("items", ("id", "label", "score", "max_score", "reason")),
            ("checks", ("id", "label", "status", "reason")),
        ):
            public[name] = []
            for row in _rows(saved.get(name)):
                item = _scalars(row, fields)
                item["reason"] = _public_text(item.get("reason"))
                evidence = row.get("evidence")
                if name == "items" and isinstance(evidence, list):
                    item["evidence"] = [_public_text(quote) for quote in evidence if isinstance(quote, str)]
                public[name].append(item)
    return public


def _score_summary(run: dict, score: dict) -> None:
    run.update(score_status=score.get("status"), score_earned=score.get("earned"),
               score_possible=score.get("possible"))


def _trial_billing(control: Path, protocol: dict) -> dict | None:
    billing = _json(control / "billing.json") or {}
    # 只有完全对应本次试验的账单记录才能作为真实费用。
    return billing if all(billing.get(key) == protocol.get(key) for key in ("run_id", "trial_id")) else None


def _whole_run_cost(metrics: dict) -> dict | None:
    cost, scoring = metrics["cost"], metrics["scoring_cost"]
    if cost["status"] == "actual" and cost["scope"] == "whole_run":
        return cost
    if cost["status"] != "estimated":
        return None
    if scoring.get("reason") == "no_scoring_model_requests":
        return cost
    if scoring["status"] == "estimated" and scoring["currency"] == cost["currency"]:
        return {**cost, "amount": cost["amount"] + scoring["amount"]}
    return None


_COMPARISON_FIELDS = (
    "case_id", "case_version", "source_revision", "input_files", "runtime_files",
    "limits", "scorer", "tools_allowed", "retry_policy", "isolation", "python", "platform", "dependencies",
)


def _comparisons(root: Path, reference: dict) -> list[dict]:
    # 只用具备相同题源、运行器、限额和评委的归档；同一模型 ID 的配置差异也分开。
    if not all(reference.get(key) is not None for key in _COMPARISON_FIELDS):
        return []
    reference_model = reference.get("model") or {}
    reference_fixture = _fixture(reference_model.get("id")) if isinstance(reference_model, dict) else False
    groups = {}
    for directory in _children(root):
        control = directory / "trial" / "control"
        if not _artifact(control, directory=True):
            continue
        protocol = _json(control / "protocol.json") or {}
        if protocol.get("run_id") != directory.name or any(
            protocol.get(key) != reference[key] for key in _COMPARISON_FIELDS
        ):
            continue
        outcome = _json(control / "outcome.json") or {}
        finished = _json(directory / "launcher-result.json") or {}
        if not finished:
            continue
        model = protocol.get("model")
        if not isinstance(model, dict) or not isinstance(model.get("id"), str) or _fixture(model["id"]) != reference_fixture:
            continue
        key = hashlib.sha256(json.dumps(model, sort_keys=True).encode("utf-8")).hexdigest()
        group = groups.setdefault(key, {"label": model["id"], "runs": 0, "scored": 0,
                                        "passed": 0, "failed_execution": 0, "grading_needs_review": 0,
                                        "unverified": 0, "tokens": [], "seconds": [], "costs": []})
        group["runs"] += 1
        if outcome.get("runtime_unchanged") is not True or outcome.get("input_unchanged") is not True:
            # 保留程序或输入发生漂移的尝试数，不把其成绩及观测混入同条件均值。
            group["unverified"] += 1
            continue
        execution = outcome.get("execution") or {}
        execution_ok = (
            execution.get("worker_returncode") == 0
            and execution.get("task_status") in {"paused", "succeeded"}
            and outcome.get("answer_present") is True
            and outcome.get("input_unchanged") is True
            and not outcome.get("report_error_type")
        )
        if not execution_ok:
            group["failed_execution"] += 1
        score = _score_details(control, protocol, detail=True, answer=_text(control / "answer.txt"))
        if score.get("status") == "scored":
            group["scored"] += 1
            group["passed"] += int(score.get("passed") is True)
        elif score.get("status") in {"pending", "grading", "needs_review"}:
            group["grading_needs_review"] += 1
        report = _json(control / "report.json") or {}
        budget = report.get("budget") or {}
        settled = budget.get("settled_tokens_known")
        if type(settled) is int and budget.get("unsettled_reserved_tokens") == 0:
            group["tokens"].append(settled)
        metrics = build_dev001_metrics(
            report, requested_at=protocol.get("requested_at"), completed_at=finished.get("completed_at"),
            pricing=protocol.get("pricing"), actual_cost=_trial_billing(control, protocol),
            score_usage=_score_usage(score), score_pricing=protocol.get("judge_pricing"),
        )
        seconds = metrics["timing"].get("end_to_end_seconds")
        if seconds is not None:
            group["seconds"].append(seconds)
        cost = _whole_run_cost(metrics)
        if cost is not None:
            group["costs"].append(cost)

    totals = {}
    for group in groups.values():
        totals[group["label"]] = totals.get(group["label"], 0) + 1
    for key, group in groups.items():
        if totals[group["label"]] > 1:
            group["label"] += f" · {key[:8]}"
        tokens, seconds = group.pop("tokens"), group.pop("seconds")
        costs = group.pop("costs")
        currencies = {cost["currency"] for cost in costs}
        # 成功数为零、币种不一致或漏成本时无法给出每次通过的完整费用。
        cost_per_pass = None
        if group["passed"] and len(costs) == group["runs"] and len(currencies) == 1:
            cost_per_pass = {
                "amount": sum(cost["amount"] for cost in costs) / group["passed"], "currency": next(iter(currencies)),
                "status": "actual" if all(cost["status"] == "actual" for cost in costs) else "estimated",
            }
        group.update(
            avg_tokens=sum(tokens) / len(tokens) if tokens else None,
            avg_end_to_end_seconds=sum(seconds) / len(seconds) if seconds else None,
            tokens_coverage=len(tokens), timing_coverage=len(seconds),
            cost_per_pass=cost_per_pass, cost_coverage=len(costs),
        )
    return sorted(groups.values(), key=lambda row: row["label"])


def _score_usage(score: dict) -> dict | None:
    usage = score.get("usage")
    return {**usage, "model": score.get("model")} if isinstance(usage, dict) else None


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


def _dev_run(
    directory: Path, protocol: dict, *, detail: bool,
    receipt: dict | None = None, finished: dict | None = None,
) -> dict | None:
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
    if detail:
        recorded = _json(control / "report.json")
        if recorded and any(
            row.get("task_id") == task_id and row.get("session_id") == session_id
            for row in _rows(recorded.get("tasks"))
        ):
            if report is None:
                report = recorded
            else:
                # 题目专属的工具判断在试验收尾固定；通用动态报告保留当前采集事实。
                recorded_tools = recorded.get("tools")
                if isinstance(recorded_tools, dict) and "assessments" in recorded_tools and "correctness" in recorded_tools:
                    report["tools"].update({key: recorded_tools[key] for key in ("assessments", "correctness")})
                elif isinstance(recorded_tools, dict) and "assessment_error_type" in recorded_tools:
                    report["tools"]["assessment_error_type"] = recorded_tools["assessment_error_type"]

    status = task.status.value if task is not None else execution.get("task_status") or "unknown"
    created_at = task.created_at.isoformat() if task is not None else protocol.get("created_at")
    run = {
        "run_id": run_id, "source": "dev001", "created_at": created_at,
        "case_id": _DEV_CASE["id"], "model": model, "fixture": _fixture(model),
        "status": status, "revision": protocol.get("source_revision"),
    }
    answer = _text(control / "answer.txt") if detail or protocol.get("scorer") else None
    score = _score_details(control, protocol, detail=detail, answer=answer)
    _score_summary(run, score)
    collected_at = raw_outcome.get("collected_at") if execution else None
    if collected_at:
        run["execution_collected"] = True
    if detail:
        timing = {
            "limits": protocol.get("limits"),
            "requested_at": (receipt or {}).get("created_at") or protocol.get("requested_at"),
            "collected_at": collected_at,
            "scoring_started_at": score.get("started_at"),
            "scoring_finished_at": score.get("finished_at"),
            "completed_at": (finished or {}).get("completed_at"),
        }
        metrics = build_dev001_metrics(
            report, **timing, outcome=raw_outcome if execution else None,
            launcher_error_type=None if collected_at else (finished or {}).get("error_type"),
            pricing=protocol.get("pricing"),
            actual_cost=_trial_billing(control, protocol), tools_allowed=protocol.get("tools_allowed"),
            score_usage=_score_usage(score), score_pricing=protocol.get("judge_pricing"),
        )
        termination = metrics.get("termination") or {}
        scored = score.get("status") == "scored"
        run.update(
            task={"task_id": task_id, "status": status},
            report=report,
            score=score,
            metrics=metrics,
            protocol=_scalars(protocol, ("run_id", "trial_id", "case_id", "case_version",
                                         "data_use", "source_revision", "created_at")),
            outcome={
                **_scalars(raw_outcome, ("quality", "execution_error_type", "report_error_type",
                                         "input_unchanged", "runtime_unchanged", "answer_present")),
                "execution": _scalars(execution, ("task_id", "task_status", "worker_returncode")),
            },
            answer=_public_text(answer),
            results=[{"task_id": _DEV_CASE["id"],
                      "status": ("passed" if score.get("passed") else "failed") if scored else "unknown",
                      "duration_seconds": metrics["timing"].get("execution_end_to_end_seconds"),
                      "failure_reason": termination.get("label") if status == "failed" else None}],
        )
    return run


def evaluation_router(
    *, cwd: Path, token: str, origins: set[str], model_specs: Callable[[], dict[str, ModelSpec]],
) -> APIRouter:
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
        run = _dev_run(trial, protocol, detail=detail, receipt=receipt, finished=finished) if protocol.get("run_id") == run_id else None
        if run is None:
            model = receipt["request"].get("model")
            run = {
                "run_id": run_id, "source": "dev001", "case_id": _DEV_CASE["id"],
                "model": model, "fixture": _fixture(model), "created_at": receipt.get("created_at"),
                "status": "starting", "revision": dev001_trial.REVISION,
            }
            _score_summary(run, {"status": "pending" if receipt.get("judge_spec") else "not_scored"})
            if detail:
                run["metrics"] = build_dev001_metrics(
                    None, limits=receipt["request"], requested_at=receipt.get("created_at"),
                    completed_at=(finished or {}).get("completed_at"),
                    launcher_error_type=(finished or {}).get("error_type"),
                )

        # 已收齐的执行产物可先显示，评分仍由独立状态继续轮询。
        status = run["status"]
        collected = run.pop("execution_collected", False)
        score_waiting = run.get("score_status") in {"pending", "grading"}
        if (finished is not None or not active) and score_waiting:
            score = {"status": "needs_review", "error_code": "scoring_incomplete"}
            _score_summary(run, score)
            if detail:
                run["score"] = score
        if finished is not None:
            # 候选执行已收尾时，评分进程的故障不能覆盖已保存的成功执行。
            if finished.get("error_type") and collected and status in _DONE:
                run["message"] = "执行产物已保存，评分收尾需要核对。"
            elif finished.get("exit_code") != 0 and status not in {"cancelled", "needs_review"}:
                run.update(status="failed", message="试验未完成，请查看已保存的执行报告。")
                if finished.get("error_type"):
                    run["message"] = "试验启动或收尾失败，诊断保存在本次试验目录。"
            elif status not in _DONE:
                run.update(status="needs_review", message="启动器已退出，试验终态需核对。")
        elif active:
            if status in _DONE and not collected:
                run["status"] = "collecting"
        elif not collected:
            # 服务重启或启动器异常退出后没有收尾证据。保留提交身份，不重发模型请求。
            run.update(status="needs_review", message="缺少启动器收尾记录，请刷新核对原试验。")
        if detail:
            run["configuration"] = _scalars(
                receipt["request"], ("model", "judge_model", "max_requests", "token_limit", "timeout"),
            )
            if finished and protocol.get("run_id") == run_id:
                run["comparisons"] = _comparisons(dev_root, protocol)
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
        # 与会话下拉使用同一份候选及顺序；凭证在提交时单独校验。
        models = list(model_specs())
        default_model = None
        if models:
            try:
                selected = load_settings().default_model
            except (ConfigError, OSError, ValueError):
                selected = None
            default_model = selected if selected in models else models[0]
        message = ""
        if os.name != "nt":
            message = "启动 DEV-001 需要 Windows。"
        elif not models:
            message = "当前没有可选模型，请刷新会话模型列表。"
        return {
            "available": not message, "message": message,
            "case": _DEV_CASE, "models": models, "default_model": default_model,
            "default_judge_model": default_model,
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
        parameters = body.model_dump(mode="json", exclude_none=True)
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
                    if os.name != "nt":
                        raise HTTPException(400, "启动 DEV-001 需要 Windows")
                    candidates = model_specs()
                    spec = candidates.get(body.model)
                    if spec is None:
                        raise HTTPException(400, "所选模型已不在会话模型列表中，请重新选择")
                    judge = candidates.get(body.judge_model) if body.judge_model else spec
                    if judge is None:
                        raise HTTPException(400, "评分模型已不在会话模型列表中，请重新选择")
                    try:
                        api_key_for(spec)
                    except (ConfigError, OSError, ValueError):
                        raise HTTPException(400, "所选模型的推理凭证不可用，请核对模型设置") from None
                    try:
                        api_key_for(judge)
                    except (ConfigError, OSError, ValueError):
                        raise HTTPException(400, "评分模型的凭证不可用，请核对模型设置") from None
                    if body.token_limit < spec.context_window:
                        raise HTTPException(400, f"Token 额度至少要覆盖一次请求预留（{spec.context_window}）")
                    if max(body.max_requests, body.token_limit, body.timeout) > 2**53 - 1:
                        raise HTTPException(400, "预算超出可用整数范围")

                    # 独占目录给同一提交键最多一次启动权。先保存回执再派发子进程。
                    directory.mkdir(parents=True, exist_ok=False)
                    receipt = {
                        "run_id": run_id, "request": parameters,
                        "created_at": datetime.now(UTC).isoformat(),
                        # 百炼候选可能只存在于内存；固定本次配置，仅包含凭证变量名。
                        "model_spec": asdict(spec),
                        "judge_spec": asdict(judge),
                    }
                    pricing = dev001_trial.configured_price(spec)
                    judge_pricing = dev001_trial.configured_price(judge)
                    if pricing is not None:
                        receipt["pricing"] = pricing
                    if judge_pricing is not None:
                        receipt["judge_pricing"] = judge_pricing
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
                            "completed_at": datetime.now(UTC).isoformat(),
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
