"""显式单任务 Supervisor：独立启动、监护及异常退出核对。"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import signal
import subprocess
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path

from mo_harness.storage.database import Database
from mo_harness.storage.diagnostics import observe_process
from mo_harness.storage.workflow_store import pairing
from mo_harness.storage.jsonl_io import _locked
from mo_harness.storage.managed_child_store import mark_review_children_unknown
from contextlib import nullcontext
from mo_harness.storage.task_store import TaskStoreError
from mo_harness.security.windows_job import supervise_job
from mo_harness.storage.worker_store import (
    _move, check_start_limits, dispatch_links, request_cancel, review_links, review_parent_unknown, review_phase, review_slot,
)
from mo_harness.tasks.service import TaskService


def _lock_path(database: Database, name: str) -> Path:
    # 与 Worker.main 使用同一规范化数据库路径及 worker 锁名。
    return database.path.with_name(database.path.name + f".{name}")


def _log_path(database: Database, kind: str) -> Path:
    # 日志只用于诊断，任务状态与执行结果仍以数据库事实为准。
    directory = database.path.parent / f"{database.path.name}.logs"
    directory.mkdir(parents=True, exist_ok=True)
    return directory / f"{kind}-{uuid.uuid4().hex}.log"


def _command(
    module: str, database: Database, args, *, worker_id: str | None = None,
) -> list[str]:
    # 参数列表直接交给 Python，不通过 Shell 拼接命令。
    command = [
        sys.executable, "-B", "-m", module,
        "--db", str(database.path),
        "run", args.task_id,
        "--session", args.session,
        "--max-requests", str(args.max_requests),
        "--token-limit", str(args.token_limit),
        "--timeout", str(args.timeout),
    ]
    # 只有启动 Worker 时传入；start 启动 Supervisor 的命令保持原状。
    if worker_id is not None:
        command.extend(["--worker-id", worker_id])
        # 与同一个固定启动身份绑定，要求实际 Worker 先加入本次 Job。
        if os.name == "nt":
            command.append("--supervised")
        
    return command


def _spawn(command: list[str], log_path: Path, *, detached: bool):
    options = {}
    if os.name == "nt":
        # start 创建没有控制台的独立 Supervisor；
        # Worker 同样不依赖观察终端的控制台信号。
        options["creationflags"] = (
            subprocess.DETACHED_PROCESS
            | subprocess.CREATE_NEW_PROCESS_GROUP
            if detached
            else subprocess.CREATE_NO_WINDOW
        )
    else:
        options["start_new_session"] = True

    # 不使用 PIPE，避免观察方退出或无人读取导致输出阻塞。
    # 父进程关闭自己的文件句柄后，子进程仍持有继承的日志句柄。
    with log_path.open("xb") as output:
        return subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            close_fds=True,
            **options,
        )


def _review_unfinished(
    database: Database,
    *,
    expected_task: str | None = None,
    expected_worker_id: str | None = None,
    launcher_pid: int | None = None,
    returncode: int | None = None,
    slot: int = 0,
):
    """调用方必须持有 Supervisor 锁和 Worker 锁。"""
    # Worker 锁证明此刻没有遵循同一协议的 Worker 正在执行或收尾。
    # 它不证明外部副作用或逃逸子进程已经消失，因此只转核对。
    with database.transaction() as connection:
        row = connection.execute(
            "SELECT r.*, t.status AS task_status, "
            "t.version AS actual_version "
            "FROM background_runs r JOIN tasks t USING(task_id) "
            "WHERE r.finished_at IS NULL AND r.slot = ?", (slot,),
        ).fetchone()
        if row is None:
            return None
        if expected_task is not None and row["task_id"] != expected_task:
            return None
        # 固定本次启动身份；启动器与实际 Python 进程可以拥有不同 PID。
        # 身份不符仍然拒绝，不能靠读取数据库里的新身份接管执行。
        if expected_worker_id is not None and row["worker_id"] != expected_worker_id:
            raise TaskStoreError("退出启动身份与持久 Worker 身份不一致")

        status = row["task_status"]
        version = row["actual_version"]
        payload = {
            "token": row["token"],
            "worker_id": row["worker_id"],
            "pid": row["pid"],
            # pid 是 Worker 自报的运行 PID；下面记录的是持有的启动进程。
            "launcher_pid": launcher_pid,
            "returncode": returncode,
            "observed_by": getpass.getuser(),
            "source": (
                "supervised_launcher_exited"
                if expected_worker_id is not None
                else "worker_lock_free"
            ),
        }

        if status == "running":
            version = _move(
                connection, row["task_id"], version,
                "running", "recovering",
                "background_supervisor_recovery_required",
                payload, row["attempt_id"],
            )
            status = "recovering"

        if status == "recovering":
            _move(
                connection, row["task_id"], version,
                "recovering", "needs_review",
                "background_supervisor_needs_review",
                payload, row["attempt_id"],
            )
        elif status != "needs_review":
            raise TaskStoreError("未完成执行槽的任务状态不符，须人工核对")

        # Worker 退出后，在核对父执行槽的同一事务处理遗留子任务。
        mark_review_children_unknown(connection, row["task_id"], row["attempt_id"])
        review_parent_unknown(connection, row["task_id"], row["token"])
        # 不填 finished_at，不覆盖原结果，也不重置消耗账本。
        connection.execute(
            "UPDATE background_runs SET uncertain = 1 "
            "WHERE token = ? AND finished_at IS NULL",
            (row["token"],),
        )
        return {
            "task_id": row["task_id"],
            "token": row["token"],
            "status": "needs_review",
        }


def _queued_task(database: Database, args):
    task = TaskService(database).get_task(args.session, args.task_id)
    check_start_limits(task.budget.as_dict(), args.max_requests, args.token_limit, args.timeout)
    with database.read() as connection:
        links = review_links(connection, args.task_id)
    if task.status.value != "queued" and not (task.status.value == "waiting_children" and links):
        raise TaskStoreError("根任务没有可领取的后台执行或委派")
    return task


def start(database: Database, args):
    _queued_task(database, args)
    log_path = _log_path(database, "supervisor")
    process = _spawn(
        _command("mo_harness.tasks.supervisor", database, args),
        log_path,
        detached=True,
    )
    # 此处只确认操作系统接受启动请求；是否取得监督锁及领取成功，
    # 由独立进程日志与持久任务事件说明。
    return {
        "launch_requested": True,
        "supervisor_pid": process.pid,
        "task_id": args.task_id,
        "log": str(log_path),
    }


def run(database: Database, args):
    # 全库只允许一个 Supervisor 监护，锁覆盖启动、等待与退出核对。
    with _locked(_lock_path(database, "supervisor"), 0.1):
        TaskService(database).get_task(args.session, args.task_id)
        with _locked(_lock_path(database, "worker"), 0.1), _locked(_lock_path(database, "worker.1"), 0.1):
            # 两把锁都空闲才能按无人持有的旧槽核对；一条未知不能遮住另一条。
            old = [_review_unfinished(database, slot=slot) for slot in (0, 1)]
        if any(old):
            raise TaskStoreError("旧执行尚未收敛，已保持待核对")

        _queued_task(database, args)
        # 首次启动或从已提交的等待点重启。只有上段进程、Job、锁都收尾才再选段。
        while True:
            with database.read() as connection:
                links = dispatch_links(connection, args.task_id)
            ready = [link for link in links if review_phase(link) == "child"]
            if len(ready) == 2:
                # 每个启动器仍持有自己的 Job、进程句柄和槽锁。主线程处理终端取消。
                with ThreadPoolExecutor(max_workers=2) as pool:
                    futures = [pool.submit(_run_worker, database, args, "child", r["invocation_id"],
                                           review_slot(links, r["invocation_id"])) for r in ready]
                    try:
                        wait(futures)
                    except KeyboardInterrupt:
                        request_cancel(database, args.session, args.task_id, f"supervisor-{uuid.uuid4().hex}")
                    outcomes = [f.result() for f in futures]
                outcome = next((r for r in outcomes if r["worker_returncode"]), outcomes[-1])
                outcome["task_status"] = TaskService(database).get_task(args.session, args.task_id).status.value
            else:
                link = ready[0] if ready else (links[0] if links else None)
                phase = review_phase(link)
                if links and phase is None:
                    if link["parent_status"] == "cancelled":
                        return {"task_id": args.task_id, "task_status": "cancelled", "worker_returncode": 0}
                    raise TaskStoreError("等待批次缺少可领取的委派或完整的恢复依据")
                invocation_id = link["invocation_id"] if phase else None
                with database.read() as connection:
                    stage_pair = pairing(connection, args.task_id) if phase is None else None
                slot = review_slot(links, invocation_id) if phase == "child" else (stage_pair["slot"] if stage_pair else 0)
                outcome = _run_worker(database, args, phase, invocation_id, slot,
                                      resume_parent=link["parent_id"] if phase == "resume" else None)
            if outcome["worker_returncode"] != 0 or outcome["task_status"] not in {"waiting_children", "queued"}:
                return outcome


def _run_worker(database, args, phase, invocation_id, slot=0, *, resume_parent=None):
    worker_log = _log_path(database, "worker")
    # 启动前固定身份，保留到本次退出核对，不从后来读取的记录反推。
    worker_id = uuid.uuid4().hex

    child = None
    try:
        # Job 必须先创建，实际 Worker 加入成功后才允许领取任务。
        # 非 Windows 保留现有执行路径，不据此宣称其进程树已受保护。
        with supervise_job(worker_id) if os.name == "nt" else nullcontext():
            command = _command("mo_harness.tasks.worker", database, args, worker_id=worker_id)
            command.append("--dispatch-reviews")
            if phase is not None:
                command.extend(["--review-phase", phase, "--review-invocation", invocation_id])
            child = _spawn(command, worker_log, detached=False)
            cancel_key = f"supervisor-{uuid.uuid4().hex}"
            cancel_requested = False

            # 始终等待本次创建的 Process 对象，不重新按 PID 接管进程。
            while True:
                try:
                    returncode = child.wait(timeout=1.0)
                    break
                except subprocess.TimeoutExpired:
                    continue
                except KeyboardInterrupt:
                    # 首次中断转成持久取消；后续中断不反复打断同一收尾。
                    signal.signal(signal.SIGINT, signal.SIG_IGN)
                    if not cancel_requested:
                        task = TaskService(database).get_task(
                            args.session,
                            args.task_id,
                        )
                        if task.status.value in {"queued", "running", "waiting_children"}:
                            request_cancel(
                                database,
                                args.session,
                                args.task_id,
                                cancel_key,
                            )
                        cancel_requested = True
        # 离开 Job 范围时先终止剩余成员并确认归零，再核对持久旧槽。
    finally:
        if child is not None:
            # 启动器可能在 Job 外；它只负责等待实际 Python。
            # Job 收尾之后再有界回收原 Popen，异常时也不永久卡在 __exit__。
            try:
                child.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5.0)
    # 子进程已退出仍不等于副作用已确认。
    # 正常 Worker 已自行提交终态；未完成记录只进入核对。
    with _locked(_lock_path(database, "worker.1" if slot else "worker"), 0.1):
        _review_unfinished(
            database,
            expected_task=f"review-{invocation_id}" if phase == "child" else (resume_parent or args.task_id),
            # 仍先等待原 Popen 对象退出并取得 Worker 锁，再核对固定身份。
            expected_worker_id=worker_id,
            launcher_pid=child.pid,
            returncode=returncode,
            slot=slot,
        )

    task = TaskService(database).get_task(args.session, args.task_id)
    return {
        "task_id": args.task_id,
        "task_status": task.status.value,
        "worker_returncode": returncode,
        "worker_log": str(worker_log),
    }


def positive(value: str) -> int:
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("执行限额必须为正整数")
    return number


def main(argv=None):
    parser = argparse.ArgumentParser(description="MO-Harness 单任务 Supervisor")
    parser.add_argument("--db", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("start", "run"):
        command = commands.add_parser(name)
        command.add_argument("task_id")
        command.add_argument("--session", required=True)
        command.add_argument("--max-requests", type=positive, required=True)
        command.add_argument("--token-limit", type=positive, required=True)
        command.add_argument("--timeout", type=positive, required=True)
    args = parser.parse_args(argv)
    database = Database(args.db.expanduser().resolve())

    try:
        if args.command == "start":
            output = start(database, args)
            code = 0
        else:
            # 全部子进程及执行锁已经收尾。投递失败只留待补投，不改变任务退出结论。
            with observe_process(database.path, "supervisor") as observation:
                output = run(database, args)
                TaskService(database).sync_finished_log(args.session, args.task_id)
                ok = output["worker_returncode"] == 0 and output["task_status"] in {"paused", "succeeded", "cancelled"}
                code = 0 if ok else 1
                observation.finish("exited" if ok else "failed", code)
        print(json.dumps(output, ensure_ascii=False, indent=2))
        return code
    except KeyboardInterrupt:
        return 130
    except Exception as error:
        print(f"mo-harness supervisor: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
