"""将本机任务事实和有限的运行采样汇总给工作台。"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import threading
import time
from collections import Counter
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from mo_harness.storage.database import Database, DatabaseError
from mo_harness.storage.diagnostics import (
    RETENTION_SECONDS,
    SAMPLE_SECONDS,
    TREND_BUCKET_SECONDS,
    WRITE_WINDOW_SECONDS,
    observe_process,
    read_samples,
    save_sample,
)
from mo_harness.tasks.monitoring import read_scheduler_metrics

_LOGGER = logging.getLogger(__name__)
_QUEUE_WARN_SECONDS = 60
_PROJECTION_WARN_SECONDS = 30
_SOCKET_WARN_MESSAGES = 100


def _write_summary(samples):
    totals, errors = Counter(), Counter()
    for sample in samples:
        totals.update({key: sample[key] for key in ("attempts", "failed", "total_seconds", "begin_seconds", "commit_seconds")})
        errors.update(sample["errors"])
    attempts = totals["attempts"]
    return {
        "window_seconds": WRITE_WINDOW_SECONDS,
        "attempts": attempts, "failed": totals["failed"],
        "average_seconds": totals["total_seconds"] / attempts if attempts else None,
        "average_begin_seconds": totals["begin_seconds"] / attempts if attempts else None,
        "average_commit_seconds": totals["commit_seconds"] / attempts if attempts else None,
        "max_seconds": max((sample["max_seconds"] for sample in samples), default=None),
        "error_rate": totals["failed"] / attempts if attempts else None,
        "error_counts": dict(errors), "roles": sorted({sample["role"] for sample in samples}),
    }


def _visible_process(record):
    # 核对 PID 和创建时间，避免把复用同一 PID 的进程当成旧执行者。
    if record["status"] != "running":
        return record
    status = "unknown"
    if record["created_at"] is not None:
        try:
            import psutil
        except ImportError:
            pass
        else:
            try:
                process = psutil.Process(record["pid"])
                status = "running" if process.create_time() == record["created_at"] and process.is_running() else "lost"
            except psutil.NoSuchProcess:
                status = "lost"
            except psutil.Error:
                pass
    return {**record, "status": status}


class RuntimeMonitor:
    def __init__(self, database: Database):
        # 就绪探测采用短写锁等待，避免监控自身长时间阻塞后续采样。
        self.database = Database(database.path, timeout=0.1)
        self._snapshot = None
        self._observation = None
        self._lock = threading.Lock()
        self.is_enabled = database.path.is_file

    def invalidate(self) -> None:
        self._snapshot = None

    def current(self) -> dict:
        return self._snapshot or self.refresh()

    @asynccontextmanager
    async def run(self, transport_snapshot):
        with observe_process(self.database.path, "web", periodic=False) as observation:
            self._observation = observation
            stop = asyncio.Event()

            async def collect():
                while not stop.is_set():
                    try:
                        # 在 Web 线程读取连接队列，数据库和进程查询交给后台线程。
                        await asyncio.to_thread(self.refresh, transport_snapshot())
                    except Exception:
                        _LOGGER.exception("Harness 监控采样失败")
                        self.invalidate()
                    try:
                        await asyncio.wait_for(stop.wait(), SAMPLE_SECONDS)
                    except TimeoutError:
                        pass

            sampling = asyncio.create_task(collect())
            try:
                yield
            finally:
                stop.set()
                await sampling
                self._observation = None

    def refresh(self, transport=None) -> dict:
        with self._lock:
            return self._collect(transport)

    def _collect(self, transport):
        now = time.time()
        at = datetime.fromtimestamp(now, UTC).isoformat()
        web = self._observation.sample() if self._observation else None
        history = read_samples(self.database.path, now)
        writers = _write_summary(history["writes"])
        if not history["available"]:
            writers.update(attempts=None, failed=None)
        processes = [row if web and row["identity"] == web["identity"] else _visible_process(row)
                     for row in history["processes"]]
        supervisors = [row for row in processes if row["role"] == "supervisor"][:32]
        workers = [row for row in processes if row["role"] == "worker"][:32]
        process_failures = [row for row in processes if row["status"] in {"failed", "lost"}
                            and row["sampled_at"] >= now - 3600]

        queue, slots, recovery, projection = {}, {}, {}, {}
        readable = writable = None
        reason = "background_disabled"
        if self.database.path.is_file():
            try:
                scheduler = read_scheduler_metrics(self.database)
                queue, slots, recovery, projection = (scheduler[key] for key in ("queue", "slots", "recovery", "projection"))
                readable = True
            except (DatabaseError, sqlite3.Error, OSError) as error:
                if getattr(error, "sqlite_errorname", None) == "SQLITE_INTERRUPT":
                    reason = "monitor_incomplete"
                else:
                    readable, reason = False, "database_unreadable"
            if readable:
                try:
                    self.database.check_writable()
                    writable = True
                    if not self.is_enabled():
                        reason = "background_disabled"
                    elif queue.get("accepts_new") is None:
                        reason = "monitor_incomplete"
                    else:
                        reason = "ready" if queue["accepts_new"] else "queue_full"
                except (DatabaseError, sqlite3.Error, OSError):
                    writable, reason = False, "database_not_writable"

        alerts = []

        def alert(code, message, level="warning"):
            alerts.append({"code": code, "level": level, "message": message})

        if reason == "database_unreadable":
            alert(reason, "任务库无法读取，后台运行不可用。", "critical")
        elif reason == "database_not_writable":
            alert(reason, "任务库暂未取得写锁，请检查 SQLite 争用或存储故障。", "critical")
        elif reason == "queue_full":
            alert(reason, "任务队列已达到接单上限。")
        elif reason == "monitor_incomplete":
            alert(reason, "未能核实后台队列的接单容量。")
        if (queue.get("oldest_wait_seconds") or 0) >= _QUEUE_WARN_SECONDS:
            alert("queue_wait", f"最老排队任务已等待至少 {_QUEUE_WARN_SECONDS} 秒。")
        if slots.get("blocked"):
            alert("worker_lease", "有执行槽租约异常、超过截止时间或等待人工核对。", "critical")
        if (projection.get("oldest_pending_seconds") or 0) >= _PROJECTION_WARN_SECONDS or projection.get("failed_pending"):
            alert("projection_backlog", "存在超时或失败的事件投影。")
        if writers["failed"]:
            alert("sqlite_writes", "最近 5 分钟有 SQLite 事务失败。")
        if (transport or {}).get("max_pending_per_connection", 0) >= _SOCKET_WARN_MESSAGES:
            alert("web_event_backlog", f"有 Web 连接至少积压 {_SOCKET_WARN_MESSAGES} 条待发送事件。")
        if process_failures or recovery.get("abnormal_worker_exit_count"):
            alert("process_exit", "最近一小时检测到进程异常退出或失联。")
        if readable and not history["available"]:
            alert("monitor_incomplete", "本机诊断采样暂不可读取，部分趋势缺失。")

        active_supervisors = [row for row in supervisors if row["status"] == "running"]
        supervisor_rss = [row["rss_bytes"] for row in active_supervisors]
        supervisor_cpu = [row["cpu_percent"] for row in active_supervisors]
        supervisor_known = history["available"] and all(row["status"] != "unknown" for row in supervisors)
        point = {"sampled_at": at, "queue_depth": queue.get("depth"), "slots_occupied": slots.get("occupied"),
                 "expired_leases": slots.get("expired_leases"), "web_rss_bytes": web["rss_bytes"] if web else None,
                 "web_cpu_percent": web["cpu_percent"] if web else None,
                 "supervisor_rss_bytes": sum(supervisor_rss) if supervisor_known and None not in supervisor_rss else None,
                 "supervisor_cpu_percent": sum(supervisor_cpu) if supervisor_known and None not in supervisor_cpu else None,
                 "sqlite_error_rate": writers["error_rate"], "projection_pending": projection.get("pending"),
                 "sqlite_write_avg_seconds": writers["average_seconds"],
                 "recovery_required": recovery.get("required_count"), "abnormal_processes": len(process_failures)}
        trends = history["trends"]
        if save_sample(self.database.path, "trend", "global", point):
            latest = datetime.fromisoformat(trends[-1]["sampled_at"]).timestamp() if trends else 0
            # 同一个展示区间取最近观测；空区间保留缺失，前端不补零。
            if int(latest // TREND_BUCKET_SECONDS) == int(now // TREND_BUCKET_SECONDS):
                trends = trends[:-1]
            trends = [*trends, point]

        can_accept = None if reason == "monitor_incomplete" else reason == "ready"
        # 队列已满时仍可启动已排队任务；第二物理槽只允许相容的子执行。
        # 槽位是快照，真正的启动仍由 Supervisor 获取锁并核对任务。
        can_start = None if reason == "monitor_incomplete" else (
            writable is True and self.is_enabled() and slots.get("occupied") == 0 and not active_supervisors
        )
        self._snapshot = {
            "sampled_at": at, "sample_interval_seconds": SAMPLE_SECONDS,
            "health": {"state": ("ready" if not alerts else "degraded") if can_accept else
                       {"background_disabled": "disabled", "queue_full": "degraded",
                        "monitor_incomplete": "degraded"}.get(reason, "unavailable"),
                       "reason": "degraded" if can_accept and alerts else reason,
                       "accepting_tasks": can_accept,
                       "execution_available": can_start},
            "queue": queue, "slots": slots, "recovery": recovery, "projection": projection, "transport": transport,
            "storage": {"readable": readable, "writable": writable, "writes": writers},
            "processes": {"web": web, "supervisors": supervisors, "workers": workers, "abnormal": process_failures[:32]},
            "trends": trends, "trend_window_seconds": RETENTION_SECONDS, "trend_bucket_seconds": TREND_BUCKET_SECONDS,
            "alerts": alerts,
        }
        return self._snapshot
