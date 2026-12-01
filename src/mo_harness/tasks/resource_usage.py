"""受管理 Worker 的进程树采样；仅提供观测，不参与授权和任务结论。"""

from __future__ import annotations

import logging
import os
import time
from datetime import UTC, datetime


class ResourceSampler:
    def __init__(self, owner):
        self.owner = owner
        self.started = time.monotonic()
        self.previous_at = None
        self.previous = {}
        self.index = 0
        self.dropped = 0
        self.rss_peak = None
        self.root = None
        self.unavailable = None
        try:
            # 延迟导入：未安装采样依赖时，Worker 主链路仍可运行。
            import psutil

            self.psutil = psutil
            self.root = psutil.Process(os.getpid())
        except Exception as error:
            self.unavailable = type(error).__name__

    def sample(self, phase):
        # 依赖不可用只在起止记录，不在每秒重复产生相同缺失事件。
        if self.root is None and phase == "periodic":
            return
        now = time.monotonic()
        interval = None if self.previous_at is None else now - self.previous_at
        self.index += 1
        errors = []
        current = {}
        if self.root is None:
            errors.append({"stage": "initialize", "error_type": self.unavailable})
        else:
            candidates = [self.root]
            try:
                candidates.extend(self.root.children(recursive=True))
            except Exception as error:
                errors.append({"stage": "children", "error_type": type(error).__name__})
            for process in candidates:
                try:
                    # CPU 只加本进程 user/system，不加 children_*，避免重复累计。
                    with process.oneshot():
                        identity = (process.pid, process.create_time())
                        cpu = process.cpu_times()
                        cpu_seconds = cpu.user + cpu.system
                        rss = process.memory_info().rss
                    # 同一 Process 对象复核身份，拒绝退出或 PID 已复用的读取。
                    if not process.is_running():
                        raise self.psutil.NoSuchProcess(process.pid)
                    previous = self.previous.get(identity)
                    delta = None
                    if previous is not None and interval is not None and interval > 0:
                        difference = cpu_seconds - previous["cpu_seconds"]
                        if difference >= 0:
                            delta = difference
                        else:
                            errors.append({"pid": process.pid, "stage": "counter",
                                           "error_type": "CounterDecreased"})
                    current[identity] = {
                        "pid": identity[0],
                        "create_time": identity[1],
                        "cpu_seconds": cpu_seconds,
                        "cpu_delta_seconds": delta,
                        "rss_bytes": rss,
                    }
                except Exception as error:
                    # 退出、无权读取等都作为缺失，不能据此填入零用量。
                    errors.append({"pid": process.pid, "stage": "process",
                                   "error_type": type(error).__name__})

        new_count = len(current.keys() - self.previous.keys())
        lost_count = len(self.previous.keys() - current.keys())
        deltas = [p["cpu_delta_seconds"] for p in current.values()
                  if p["cpu_delta_seconds"] is not None]
        known_cpu = sum(deltas) if deltas else None
        rss_sum = sum(p["rss_bytes"] for p in current.values()) if current else None
        if rss_sum is not None:
            self.rss_peak = max(self.rss_peak or 0, rss_sum)
        payload = {
            "schema_version": 1,
            "sample_index": self.index,
            "phase": phase,
            "sampled_at": datetime.now(UTC).isoformat(),
            "elapsed_seconds": now - self.started,
            "interval_seconds": interval,
            "target_interval_seconds": 1.0,
            "status": "sampled" if current else "unavailable",
            "interval_coverage": (
                "baseline" if self.previous_at is None else
                "partial" if errors or new_count or lost_count else
                "continuous_observed_identities"
            ),
            "processes": list(current.values()),
            "new_identity_count": new_count,
            "lost_identity_count": lost_count,
            "cpu_delta_seconds_known": known_cpu,
            "cpu_percent_known": (
                known_cpu / interval * 100
                if known_cpu is not None and interval is not None and interval > 0
                else None
            ),
            "rss_bytes_sum": rss_sum,
            "rss_bytes_sampled_peak": self.rss_peak,
            "errors": errors,
            "dropped_samples": self.dropped,
            "collection_seconds": time.monotonic() - now,
        }
        if phase == "initial":
            payload["scope"] = {
                "processes": "worker_and_visible_descendants",
                "cpu_percent": "known_cpu_delta/actual_interval*100",
                "rss": "sum_including_shared_pages",
                "limitations": [
                    "first_observation_is_cpu_baseline",
                    "short_lived_or_detached_processes_may_be_missed",
                    "remote_servers_and_other_workers_excluded",
                    "sampled_peak_is_not_absolute_peak",
                ],
            }
        # 每轮都推进基线；读取缺失后不能跨空洞拼接成连续区间。
        self.previous = current
        self.previous_at = now
        try:
            self.owner.record_resource_sample(payload)
        except Exception as error:
            # 非关键采集失败不改业务状态；下一帧保留累计丢失数。
            self.dropped += 1
            logging.getLogger(__name__).warning(
                "资源采样保存失败，异常类型=%s", type(error).__name__,
            )