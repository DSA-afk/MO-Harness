"""本机诊断采样。独立于任务库，采集失败不能改变业务事务结果。"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
import uuid
from collections import Counter
from contextlib import closing, contextmanager
from pathlib import Path

RETENTION_SECONDS = 24 * 60 * 60
WRITE_WINDOW_SECONDS = 5 * 60
TREND_BUCKET_SECONDS = 5 * 60
SAMPLE_SECONDS = 10
_LOGGER = logging.getLogger(__name__)
_observations = {}
_registry_lock = threading.Lock()


def _sidecar(path: Path) -> Path:
    return path.with_name(path.name + ".monitor.sqlite3")


def save_sample(path: Path, kind: str, identity: str, payload: dict, *, timeout: float = 0.05) -> bool:
    # 未启用后台任务时只返回缺失状态，不能借诊断创建任务库或其目录。
    try:
        if not path.is_file():
            return False
        with closing(sqlite3.connect(_sidecar(path), timeout=timeout)) as connection, connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS samples (id INTEGER PRIMARY KEY, "
                "recorded REAL NOT NULL, kind TEXT NOT NULL, identity TEXT NOT NULL, payload TEXT NOT NULL)"
            )
            connection.execute("CREATE INDEX IF NOT EXISTS by_kind_time ON samples(kind,recorded)")
            connection.execute("CREATE INDEX IF NOT EXISTS by_recorded ON samples(recorded)")
            recorded = time.time()
            connection.execute(
                "INSERT INTO samples(recorded,kind,identity,payload) VALUES(?,?,?,?)",
                (recorded, kind, identity, json.dumps(payload, ensure_ascii=False, allow_nan=False)),
            )
            # 内容按 24 小时保留，并限制异常高频写入时的最大记录数。
            connection.execute("DELETE FROM samples WHERE recorded < ?", (recorded - RETENTION_SECONDS,))
            connection.execute("DELETE FROM samples WHERE id <= last_insert_rowid() - 50000")
        return True
    except (OSError, sqlite3.Error, ValueError) as error:
        _LOGGER.debug("保存本机诊断采样失败，异常类型=%s", type(error).__name__)
        return False


def read_samples(path: Path, now: float) -> dict:
    target = _sidecar(path)
    try:
        if not target.is_file():
            return {"available": False, "processes": [], "writes": [], "trends": []}
        connection = sqlite3.connect(target.as_uri() + "?mode=ro", uri=True, timeout=0.05)
        try:
            def rows(sql, args):
                return [json.loads(row[0]) for row in connection.execute(sql, args)]

            oldest = now - RETENTION_SECONDS
            processes = rows(
                "SELECT payload FROM samples WHERE id IN (SELECT MAX(id) FROM samples "
                "WHERE kind='process' AND recorded>=? GROUP BY identity) ORDER BY id DESC LIMIT 512",
                (oldest,),
            )
            writes = rows("SELECT payload FROM samples WHERE kind='writes' AND recorded>=? ORDER BY id",
                          (now - WRITE_WINDOW_SECONDS,))
            trends = rows(
                "SELECT payload FROM samples WHERE id IN (SELECT MAX(id) FROM samples WHERE kind='trend' "
                "AND recorded>=? GROUP BY CAST(recorded / ? AS INTEGER)) ORDER BY id",
                (oldest, TREND_BUCKET_SECONDS),
            )
        finally:
            connection.close()
    except (OSError, sqlite3.Error, ValueError) as error:
        _LOGGER.debug("读取本机诊断采样失败，异常类型=%s", type(error).__name__)
        return {"available": False, "processes": [], "writes": [], "trends": []}
    return {"available": True, "processes": processes, "writes": writes, "trends": trends}


class ProcessObservation:
    def __init__(self, path: Path, role: str):
        self.path = path
        self.role = role
        self.identity = uuid.uuid4().hex
        self.pid = os.getpid()
        self._stats_lock = threading.Lock()
        self._counts = Counter()
        self._errors = Counter()
        self._previous = None
        self.status, self.exit_code = "running", None
        self.created_at, self.process = None, None
        self._process_errors = (OSError,)
        try:
            import psutil
        except ImportError:
            pass
        else:
            self._process_errors = (psutil.Error, OSError)
            try:
                self.process = psutil.Process(self.pid)
                self.created_at = self.process.create_time()
            except self._process_errors as error:
                _LOGGER.debug("无法取得诊断进程身份，异常类型=%s", type(error).__name__)

    def record_write(self, total: float, wait: float, commit: float, error: str | None) -> None:
        with self._stats_lock:
            self._counts.update(attempts=1, failed=int(error is not None), total_seconds=total,
                                begin_seconds=wait, commit_seconds=commit)
            self._counts["max_seconds"] = max(self._counts["max_seconds"], total)
            if error is not None:
                self._errors[error] += 1

    def finish(self, status: str, exit_code: int | None = None) -> None:
        self.status, self.exit_code = status, exit_code

    def sample(self, *, final: bool = False) -> dict:
        clock, cpu = time.monotonic(), time.process_time()
        previous = self._previous
        cpu_percent = (cpu - previous[1]) / (clock - previous[0]) * 100 if previous and clock > previous[0] else None
        self._previous = clock, cpu
        rss = None
        if self.process is not None:
            try:
                rss = self.process.memory_info().rss
            except self._process_errors as error:
                _LOGGER.debug("无法读取进程内存，异常类型=%s", type(error).__name__)
        payload = {"identity": self.identity, "role": self.role, "pid": self.pid, "created_at": self.created_at,
                   "sampled_at": time.time(), "status": self.status, "exit_code": self.exit_code,
                   "cpu_seconds": cpu, "cpu_percent": cpu_percent, "rss_bytes": rss}
        # 退出时还有一次有限写锁等待，减少旁路短暂竞争造成的假失联。
        timeout = 0.25 if final else 0.05
        save_sample(self.path, "process", self.identity, payload, timeout=timeout)
        with self._stats_lock:
            counts, errors = self._counts, self._errors
            self._counts, self._errors = Counter(), Counter()
        if counts and not save_sample(self.path, "writes", self.identity, {
            **counts, "errors": dict(errors), "role": self.role,
        }, timeout=timeout):
            # 写入忙或不可用时保留本批计数，等下次观察一起补报。
            with self._stats_lock:
                self._counts["max_seconds"] = max(self._counts["max_seconds"], counts.pop("max_seconds"))
                self._counts.update(counts)
                self._errors.update(errors)
        return payload


@contextmanager
def observe_process(path: Path, role: str, *, periodic: bool = True):
    path = path.absolute()
    with _registry_lock:
        previous = _observations.get(path)
        observation = _observations[path] = ProcessObservation(path, role)

    stop = threading.Event()

    def collect():
        while not stop.is_set():
            observation.sample()
            stop.wait(SAMPLE_SECONDS)

    thread = threading.Thread(target=collect, name=f"mo-monitor-{role}", daemon=True) if periodic else None
    if thread is not None:
        try:
            thread.start()
        except RuntimeError:
            # 线程耗尽只影响采样覆盖，Worker / Supervisor 可以继续运行。
            thread = None
    try:
        yield observation
    except KeyboardInterrupt:
        observation.finish("interrupted", 130)
        raise
    except BaseException:
        observation.finish("failed")
        raise
    finally:
        stop.set()
        if thread is not None:
            thread.join(timeout=1.0)
        if observation.status == "running":
            observation.finish("exited", 0)
        try:
            if thread is None or not thread.is_alive():
                observation.sample(final=True)
        finally:
            with _registry_lock:
                if _observations.get(path) is observation:
                    if previous is None:
                        _observations.pop(path)
                    else:
                        _observations[path] = previous


def record_sqlite_write(path: Path, total: float, wait: float, commit: float, error: str | None) -> None:
    with _registry_lock:
        observation = _observations.get(path)
    if observation is not None:
        observation.record_write(total, wait, commit, error)
