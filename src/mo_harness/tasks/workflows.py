"""显式创建、运行或恢复声明式工作流，各阶段交给已有后台执行器。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import UTC, datetime
from graphlib import CycleError, TopologicalSorter
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

from mo_harness.config import ConfigError, load_settings
from mo_harness.runtime.background_config import capture_runtime
from mo_harness.runtime.loop import default_hook_settings
from mo_harness.security.hooks import load_registrations
from mo_harness.runtime.file_checkpoints import FileCheckpointError, _path, _read, verify_json_artifact
from mo_harness.security.permissions import Permissions, load_extra_deny
from mo_harness.storage import workflow_store as store
from mo_harness.storage.database import Database
from mo_harness.storage.jsonl_io import _locked
from mo_harness.storage.task_store import TaskStoreError
from mo_harness.tasks import supervisor
from mo_harness.tasks.models import ContractError, JsonObject
from mo_harness.tasks.service import TaskService


def _object(value):
    return JsonObject(json.dumps(value, ensure_ascii=False, allow_nan=False))


def _name(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", value):
        raise ContractError("运行、阶段和并发组 ID 只接受 1 至 80 位字母、数字、下划线或连字符")
    return value


def _relative(value):
    if not isinstance(value, str) or not value.strip():
        raise ContractError("工作流文件引用必须是非空的工作区相对路径")
    path = PurePosixPath(value.replace("\\", "/"))
    if (not path.parts or path.is_absolute() or ".." in path.parts or ":" in value
            or any(p.endswith((" ", ".")) or Path(p).is_reserved() for p in path.parts)
            or any(ord(char) < 32 for char in value)):
        raise ContractError("工作流文件引用不能越过工作区")
    return path.as_posix()


def _list(value, converter):
    if not isinstance(value, list):
        raise ContractError("工作流列表字段必须是数组")
    normalized = [converter(item) for item in value]
    if len(set(normalized)) != len(normalized):
        raise ContractError("工作流引用不能重复")
    return normalized


def parse_spec(spec):
    data = spec.as_dict()
    if (set(data) != {"version", "rules_version", "limits", "stages"}
            or data["version"] != 1 or type(data["version"]) is not int
            or not isinstance(data["rules_version"], str) or not data["rules_version"].strip()):
        raise ContractError("需要版本 1 的 WorkflowSpec、rules_version、limits 和 stages")
    limits = data["limits"]
    if (not isinstance(limits, dict) or set(limits) != {"max_requests", "token_limit", "timeout"}
            or any(type(v) is not int or v <= 0 for v in limits.values())):
        raise ContractError("每阶段的请求、Token 和总秒数限额必须是正整数")
    if not isinstance(data["stages"], list) or not data["stages"]:
        raise ContractError("工作流必须包含阶段")
    stages = {}
    artifacts = {}
    for stage in data["stages"]:
        if not isinstance(stage, dict) or set(stage) - {
            "id", "goal", "artifact", "depends_on", "input_files", "model", "group", "ttl_seconds",
        }:
            raise ContractError("不支持该阶段字段")
        name = _name(stage.get("id"))
        if name in stages or not isinstance(stage.get("goal"), str) or not stage["goal"].strip():
            raise ContractError("阶段需要唯一 ID 和非空目标")
        stage["artifact"] = _relative(stage.get("artifact"))
        output = os.path.normcase(stage["artifact"])
        if not output.lower().endswith(".json") or output in artifacts:
            raise ContractError("每个阶段需要独占一个相对 JSON 产物路径")
        artifacts[output] = name
        stage["depends_on"] = _list(stage.get("depends_on", []), _name)
        stage["input_files"] = _list(stage.get("input_files", []), _relative)
        if "group" in stage:
            _name(stage["group"])
        if "model" in stage and (not isinstance(stage["model"], str) or not stage["model"].strip()):
            raise ContractError("阶段模型必须是非空模型 ID")
        if "ttl_seconds" in stage and (type(stage["ttl_seconds"]) is not int or stage["ttl_seconds"] <= 0):
            raise ContractError("阶段有效期必须是正整数秒")
        stages[name] = stage
    for stage in stages.values():
        if set(stage["depends_on"]) - stages.keys():
            raise ContractError("工作流引用了不存在的依赖阶段")
        for filename in stage["input_files"]:
            owner = artifacts.get(os.path.normcase(filename))
            if owner is not None and owner not in stage["depends_on"]:
                raise ContractError("引用其他阶段产物必须显式声明依赖，阶段不能依赖自己的输出")
    try:
        order = list(TopologicalSorter({s: v["depends_on"] for s, v in stages.items()}).static_order())
    except CycleError as error:
        raise ContractError("阶段依赖存在循环") from error
    return data, [stages[s] for s in order]


def _inputs(stage, permissions):
    hashes = {}
    for ref in stage["input_files"]:
        path = _path(str(permissions.requested_project / ref), permissions)
        if permissions.decide("Read", {"file_path": str(path)}, True).verdict != "allow":
            raise TaskStoreError(f"当前权限不允许读取工作流输入 {ref}")
        data = _read(path, permissions)
        if data is None:
            raise TaskStoreError(f"缺少工作流输入 {ref}")
        hashes[ref] = hashlib.sha256(data).hexdigest()
    return hashes


def _output(db, row, stage, permissions):
    # 只有普通任务的程序验收成功才可能复用；同名旧文件或模型给出的引用不足为证。
    if row["output_json"] and "invalidated" in json.loads(row["output_json"]):
        return None
    with db.read() as connection:
        event = connection.execute(
            "SELECT attempt_id, occurred_at, payload_json FROM task_events WHERE task_id=? "
            "AND event_type='task_succeeded' ORDER BY seq DESC LIMIT 1", (row["task_id"],),
        ).fetchone()
        if event is None or row["task_status"] != "succeeded":
            return None
        if "ttl_seconds" in stage:
            age = (datetime.now(UTC) - datetime.fromisoformat(event["occurred_at"])).total_seconds()
            if age < 0 or age >= stage["ttl_seconds"]:
                return None
        evidence = json.loads(event["payload_json"])
        actual = verify_json_artifact(connection, row["task_id"], event["attempt_id"],
                                      stage["artifact"], permissions)
        if (not evidence.get("passed") or not actual["passed"]
                or any(evidence.get(k) != actual[k] for k in ("path", "sha256", "artifact_ref"))):
            return None
    return {k: actual[k] for k in ("path", "sha256", "artifact_ref")}


def _quiescent(db, run_id):
    # 活进程继续持锁，冲突恢复直接退出。无进程持锁也只把遗留执行转人工核对。
    with _locked(supervisor._lock_path(db, "supervisor"), 0.1):
        with _locked(supervisor._lock_path(db, "worker"), 0.1), _locked(supervisor._lock_path(db, "worker.1"), 0.1):
            with db.read() as connection:
                active = connection.execute(
                    "SELECT b.slot,b.task_id,w.run_id FROM background_runs b JOIN tasks t USING(task_id) "
                    "LEFT JOIN workflow_stages w ON w.task_id=t.root_task_id WHERE b.finished_at IS NULL",
                ).fetchall()
            for item in active:
                if item["run_id"] == run_id:
                    supervisor._review_unfinished(db, slot=item["slot"], expected_task=item["task_id"])
    if active:
        raise TaskStoreError("存在未确认的后台执行，须先核对执行槽")


def _permissions(profile):
    config = Path(profile["config_dir"])
    settings = load_settings(config / "settings.toml")
    # 这里只读取受控项目内的输入和验收文件，实际工具仍走 Worker 的完整权限与 Hook。
    return Permissions(settings.permission_mode, Path(profile["requested_cwd"]),
                       load_extra_deny(config / "deny.toml"), tuple(settings.mcp_allow))


def _can_replace(db, row):
    if row["task_status"] not in {"succeeded", "failed", "paused", "cancelled"}:
        return False
    with db.read() as connection:
        return not connection.execute(
            "WITH owned AS (SELECT task_id FROM tasks WHERE root_task_id=?) "
            "SELECT 1 FROM background_runs JOIN owned USING(task_id) "
            "WHERE finished_at IS NULL OR uncertain=1 OR pending_hooks<>0 "
            "UNION ALL SELECT 1 FROM tool_invocations JOIN owned USING(task_id) WHERE status IN ('running','unknown') LIMIT 1",
            (row["task_id"],),
        ).fetchone()


def _signature(data, stage, profile, files, deps):
    return _object({"stage": stage, "inputs": files, "dependencies": deps,
                    "profile": profile.sha256, "rules_version": data["rules_version"],
                    "workflow_schema": data["version"], "limits": data["limits"]}).sha256


def _stage_goal(stage, files, deps):
    goal = stage["goal"]
    if files or deps:
        goal += "\n\n工作流提交方指定的输入引用（路径及哈希）：" + _object({
            "files": files, "dependencies": deps,
        }).text
    return goal


def _inputs_intact(db, stage, cwd, profile, permissions, files, deps, current, by_name):
    # 单阶段与并发阶段共用同一份前后比对，单个输出不能替代输入与依赖凭证。
    try:
        if (files != _inputs(stage, permissions)
                or capture_runtime(cwd, profile.as_dict()["model_id"]) != profile):
            return False
        return all(
            _output(db, current[dep], by_name[dep], permissions) == {
                key: deps[dep][key] for key in ("path", "sha256", "artifact_ref")
            } for dep in stage["depends_on"]
        )
    except (ConfigError, OSError, FileCheckpointError, TaskStoreError):
        return False


def _run_pair(db, run_id, revision, pair, limits):
    # 同一个 Supervisor 锁直到两个 Worker 各自完成进程树及执行槽收尾才释放。
    with _locked(supervisor._lock_path(db, "supervisor"), 0.1):
        with _locked(supervisor._lock_path(db, "worker"), 0.1), _locked(supervisor._lock_path(db, "worker.1"), 0.1):
            rows = store.enqueue_pair(db, run_id, revision, pair)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = []
            for slot, row in enumerate(rows):
                args = SimpleNamespace(task_id=row["task_id"], session=row["session_id"], **limits)
                futures.append(pool.submit(supervisor._run_worker, db, args, None, None, slot))
            try:
                wait(futures)
            except KeyboardInterrupt:
                for row in rows:
                    supervisor.request_cancel(db, row["session_id"], row["task_id"], "workflow-interrupted")
                raise
            for future in futures:
                future.result()
        for row in rows:
            TaskService(db).sync_finished_log(row["session_id"], row["task_id"])


def _drive(db, run, spec, renew):
    data, stages = parse_spec(spec)
    root = TaskService(db).get_profile(run["session_id"])
    values = root.as_dict()
    cwd = Path(values["requested_cwd"])
    if capture_runtime(cwd, values["model_id"]) != root:
        raise TaskStoreError("登记的后台配置已变化，请重新核对工作区和权限")
    _quiescent(db, run["run_id"])
    revision = store.revise(db, run, spec)
    run_id = run["run_id"]
    permissions = _permissions(values)
    settings = load_settings(Path(values["config_dir"]) / "settings.toml")
    hooks = [Path(p).expanduser() for p in settings.hook_settings] or default_hook_settings(cwd)
    allow_pair = not settings.mcp_enabled and not load_registrations(hooks)
    current = store.stages(db, run_id)
    by_name = {s["id"]: s for s in stages}
    if renew - {r["task_id"] for r in current.values()}:
        raise TaskStoreError("重新执行授权必须绑定此运行当前的旧阶段任务 ID")
    results = {}
    outcomes = {}
    launched = set()
    review_required = False
    store.set_status(db, run_id, "running")
    for stage in stages:
        name = stage["id"]
        if any(dep not in results for dep in stage["depends_on"]):
            outcomes[name] = {"status": "blocked", "reason": "依赖阶段尚无有效验收结果"}
            continue
        deps = {dep: results[dep] for dep in stage["depends_on"]}
        profile = capture_runtime(cwd, stage.get("model", values["model_id"]))
        try:
            files = _inputs(stage, permissions)
        except (OSError, FileCheckpointError, TaskStoreError) as error:
            outcomes[name] = {"status": "blocked", "reason": str(error)}
            continue
        signature = _signature(data, stage, profile, files, deps)
        # 已就绪的新阶段可以结成同组双任务。配置含外部扩展或无伙伴时仍沿普通根任务调度。
        if allow_pair and stage.get("group") and name not in current:
            for other in stages:
                if (other["id"] == name or other["id"] in current or other.get("group") != stage["group"]
                        or not all(dep in results for dep in other["depends_on"])):
                    continue
                try:
                    other_files = _inputs(other, permissions)
                    if _path(stage["artifact"], permissions) == _path(other["artifact"], permissions):
                        raise ContractError("并发组两个输出指向同一个文件")
                except (FileCheckpointError, OSError, TaskStoreError):
                    continue
                other_deps = {dep: results[dep] for dep in other["depends_on"]}
                other_profile = capture_runtime(cwd, other.get("model", values["model_id"]))
                other_signature = _signature(data, other, other_profile, other_files, other_deps)
                pair = [(stage, profile, signature, deps, _stage_goal(stage, files, deps)),
                        (other, other_profile, other_signature, other_deps, _stage_goal(other, other_files, other_deps))]
                _run_pair(db, run_id, revision, pair, data["limits"])
                current = store.stages(db, run_id)
                # 一旦实际观察到输入漂移，先持久登记，再允许后续调用决定是否复用。
                # 之后输入即使恢复原字节，也不能令已经执行过的可疑产物重新有效。
                for item, before in zip(pair, (files, other_files), strict=True):
                    completed, bound, _, dependencies, _ = item
                    if not _inputs_intact(db, completed, cwd, bound, permissions, before, dependencies, current, by_name):
                        saved = current[completed["id"]]
                        saved["output_json"] = store.save_output(db, saved, {"invalidated": "inputs_changed_during_execution"})
                launched.update({name, other["id"]})
                break
        row = current.get(name)
        cached = None
        if row and row["signature"] == signature:
            cached = _output(db, row, stage, permissions)
        if cached:
            store.save_output(db, row, cached)
            outcomes[name] = {"status": "succeeded" if name in launched else "reused", "task_id": row["task_id"]}
        else:
            # 已有未启动/已让槽的同一任务可安全接续。其他失效结果没有隐式重做授权。
            continued = (row is not None and row["signature"] == signature
                         and row["task_status"] in {"queued", "waiting_children"})
            if row and not continued and (row["task_id"] not in renew or not _can_replace(db, row)):
                outcomes[name] = {"status": "needs_review", "task_id": row["task_id"],
                                  "reason": "阶段未通过、输入或产物已失效，须核对旧任务"}
                review_required = True
                continue
            if not continued:
                goal = _stage_goal(stage, files, deps)
                store.enqueue(db, run_id, revision, stage, profile, signature, deps, goal)
                row = store.stages(db, run_id)[name]
            outcome = supervisor.run(db, SimpleNamespace(task_id=row["task_id"], session=row["session_id"],
                                                         **data["limits"]))
            TaskService(db).sync_finished_log(row["session_id"], row["task_id"])
            row = store.stages(db, run_id)[name]
            cached = _output(db, row, stage, permissions)
            inputs_intact = _inputs_intact(db, stage, cwd, profile, permissions, files, deps, current, by_name)
            if not cached or not inputs_intact or outcome["worker_returncode"] != 0:
                if not inputs_intact:
                    # 此次处理期间输入已被替换，即使后来恢复原字节也不能证明结果有效。
                    store.save_output(db, row, {"invalidated": "inputs_changed_during_execution"})
                status = "needs_review" if row["task_status"] == "needs_review" or not inputs_intact else "blocked"
                review_required |= status == "needs_review"
                outcomes[name] = {"status": status, "task_id": row["task_id"], "task_status": row["task_status"]}
                continue
            store.save_output(db, row, cached)
            outcomes[name] = {"status": "succeeded", "task_id": row["task_id"]}
        current[name] = row
        # 来源签名向下传递：上游输入更换即使写出同样字节，下游仍能区分两次执行。
        results[name] = {**cached, "stage_signature": signature}
    # 后续阶段或外部编辑可能改变先前验收过的文件；整图成功前重读所有必需凭证。
    for name in list(results):
        stage = by_name[name]
        row = current[name]
        if any(dep not in results for dep in stage["depends_on"]):
            del results[name]
            outcomes[name] = {"status": "blocked", "reason": "依赖在工作流收尾时已失效"}
            continue
        deps = {dep: results[dep] for dep in stage["depends_on"]}
        model_id = stage.get("model", values["model_id"])
        try:
            actual = _signature(data, stage, capture_runtime(cwd, model_id), _inputs(stage, permissions), deps)
            valid = actual == row["signature"] and _output(db, row, stage, permissions) is not None
        except (OSError, FileCheckpointError, TaskStoreError):
            valid = False
        if not valid:
            del results[name]
            outcomes[name] = {"status": "needs_review", "task_id": row["task_id"],
                              "reason": "工作流收尾时输入、依赖或产物已失效"}
            review_required = True
    status = "succeeded" if len(results) == len(stages) else "needs_review" if review_required else "blocked"
    store.set_status(db, run_id, status)
    return {"run_id": run_id, "revision": revision, "status": status, "stages": outcomes}


def main(argv=None):
    parser = argparse.ArgumentParser(description="MO-Harness 持久工作流")
    parser.add_argument("--db", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    for operation in ("create", "resume", "status"):
        command = commands.add_parser(operation)
        command.add_argument("run_id", help="提交方生成的稳定运行 ID")
        command.add_argument("--session", required=True)
        if operation != "status":
            command.add_argument("--spec", type=Path, required=operation == "create")
        if operation == "resume":
            command.add_argument("--renew", action="append", default=[], metavar="OLD_TASK_ID",
                                 help="人工核对后，以新的阶段任务执行一次，允许重复指定")
    args = parser.parse_args(argv)
    try:
        db = Database(args.db.expanduser().resolve())
        run_id = _name(args.run_id)
        if args.command == "create":
            spec = JsonObject(args.spec.read_text(encoding="utf-8-sig"))
            parse_spec(spec)
            store.create(db, run_id, args.session, spec)
        run = store.definition(db, run_id, args.session)
        if args.command == "resume":
            with _locked(supervisor._lock_path(db, "workflow." + run_id), 0.1):
                run = store.definition(db, run_id, args.session)
                spec = JsonObject(args.spec.read_text(encoding="utf-8-sig") if args.spec else run["definition_json"])
                try:
                    output = _drive(db, run, spec, set(args.renew))
                except Exception:
                    # 已开始编排后中断，状态显示待核对；实际是否可接续仍由原任务凭证决定。
                    if store.definition(db, run_id, args.session)["status"] == "running":
                        store.set_status(db, run_id, "needs_review")
                    raise
        else:
            output = {"run_id": run_id, "revision": run["current_revision"], "status": run["status"],
                      "stages": {name: {"task_id": row["task_id"], "session_id": row["session_id"],
                                        "generation": row["generation"], "task_status": row["task_status"],
                                        "output": json.loads(row["output_json"]) if row["output_json"] else None}
                                 for name, row in store.stages(db, run_id).items()}}
        print(json.dumps(output, ensure_ascii=False, indent=2))
        return int(args.command == "resume" and output["status"] != "succeeded")
    except KeyboardInterrupt:
        return 130
    except Exception as error:
        print(f"mo-harness workflows: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
