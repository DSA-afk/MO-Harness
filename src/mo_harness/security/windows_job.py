"""本机 Windows Supervisor 持有的单次 Worker Job Object。"""

from __future__ import annotations

import ctypes
import os
import time
from contextlib import contextmanager
from ctypes import wintypes as wt


# 字段顺序和原生宽度对应 Win32 ABI；不使用固定字节偏移。
class _BasicLimit(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong),
        ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", wt.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wt.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wt.DWORD),
        ("SchedulingClass", wt.DWORD),
    ]


class _IoCounters(ctypes.Structure):
    _fields_ = [(name, ctypes.c_ulonglong) for name in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
    )]


class _ExtendedLimit(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimit),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class _Accounting(ctypes.Structure):
    _fields_ = [
        ("TotalUserTime", ctypes.c_longlong),
        ("TotalKernelTime", ctypes.c_longlong),
        ("ThisPeriodTotalUserTime", ctypes.c_longlong),
        ("ThisPeriodTotalKernelTime", ctypes.c_longlong),
        ("TotalPageFaultCount", wt.DWORD),
        ("TotalProcesses", wt.DWORD),
        ("ActiveProcesses", wt.DWORD),
        ("TotalTerminatedProcesses", wt.DWORD),
    ]


def _kernel32():
    if os.name != "nt":
        raise RuntimeError("Windows Job Object 只能在 Windows 使用")
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    # 显式声明 HANDLE 返回类型，避免 64 位句柄被默认 int 截断。
    for name, arguments, result in (
        ("CreateJobObjectW", [wt.LPVOID, wt.LPCWSTR], wt.HANDLE),
        ("OpenJobObjectW", [wt.DWORD, wt.BOOL, wt.LPCWSTR], wt.HANDLE),
        ("SetInformationJobObject",
         [wt.HANDLE, ctypes.c_int, wt.LPVOID, wt.DWORD], wt.BOOL),
        ("QueryInformationJobObject",
         [wt.HANDLE, ctypes.c_int, wt.LPVOID, wt.DWORD,
          ctypes.POINTER(wt.DWORD)], wt.BOOL),
        ("AssignProcessToJobObject", [wt.HANDLE, wt.HANDLE], wt.BOOL),
        ("GetCurrentProcess", [], wt.HANDLE),
        ("TerminateJobObject", [wt.HANDLE, wt.UINT], wt.BOOL),
        ("CloseHandle", [wt.HANDLE], wt.BOOL),
    ):
        function = getattr(api, name)
        function.argtypes = arguments
        function.restype = result
    return api


def _checked(value):
    if not value:
        raise ctypes.WinError(ctypes.get_last_error())
    return value


def _job_name(worker_id):
    if not isinstance(worker_id, str) or not worker_id.strip():
        raise ValueError("监督启动必须提供固定 worker_id")
    return "Local\\MOHarness-" + worker_id


def _active_count(api, handle):
    information = _Accounting()
    _checked(api.QueryInformationJobObject(
        handle, 1, ctypes.byref(information), ctypes.sizeof(information), None,
    ))
    return information.ActiveProcesses


@contextmanager
def supervise_job(worker_id):
    """Supervisor 独占持有 Job；正常离开确认清空，强杀由内核关闭句柄兜底。"""
    api = _kernel32()
    ctypes.set_last_error(0)
    handle = _checked(api.CreateJobObjectW(None, _job_name(worker_id)))
    already_exists = ctypes.get_last_error() == 183
    try:
        # 不接管已有同名对象，也不对它执行终止操作。
        if already_exists:
            raise RuntimeError("本次 Worker Job 已存在，拒绝接管")
        limits = _ExtendedLimit()
        limits.BasicLimitInformation.LimitFlags = 0x00002000
        _checked(api.SetInformationJobObject(
            handle, 9, ctypes.byref(limits), ctypes.sizeof(limits),
        ))
        try:
            yield
        finally:
            # Worker 已退出也按原 Job 句柄收尾，不通过旧 PID 寻找后代。
            _checked(api.TerminateJobObject(handle, 1))
            deadline = time.monotonic() + 5.0
            while _active_count(api, handle):
                if time.monotonic() >= deadline:
                    raise TimeoutError("无法确认 Worker Job 内进程全部退出")
                time.sleep(0.05)
    finally:
        # 句柄不继承给子进程；最后关闭仍保留 KILL_ON_JOB_CLOSE 保障。
        _checked(api.CloseHandle(handle))


def join_supervisor_job(worker_id):
    """实际 Worker 在领取任务或启动扩展前加入，不按启动器 PID 绑定。"""
    api = _kernel32()
    handle = _checked(api.OpenJobObjectW(0x0001, False, _job_name(worker_id)))
    try:
        _checked(api.AssignProcessToJobObject(handle, api.GetCurrentProcess()))
    finally:
        # Worker 不能长期保留 Job 句柄，否则 Supervisor 退出不再是最后关闭。
        _checked(api.CloseHandle(handle))


def supervisor_job_is_alone(worker_id):
    """收尾后应只剩当前 Worker；仍有后代时不能释放持久执行槽。"""
    api = _kernel32()
    handle = _checked(api.OpenJobObjectW(0x0004, False, _job_name(worker_id)))
    try:
        return _active_count(api, handle) == 1
    finally:
        _checked(api.CloseHandle(handle))