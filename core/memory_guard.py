from __future__ import annotations

import os
import sys


def _rss_psutil():
    try:
        import psutil  # type: ignore
        proc = psutil.Process(os.getpid())
        info = proc.memory_info()
        rss = int(info.rss)
        vm = psutil.virtual_memory()
        return {
            "rss_bytes": rss,
            "private_bytes": int(getattr(info, "private", 0) or 0),
            "available_bytes": int(getattr(vm, "available", 0) or 0),
            "total_bytes": int(getattr(vm, "total", 0) or 0),
            "memory_load_percent": float(getattr(vm, "percent", 0.0) or 0.0),
        }
    except Exception:
        return None


def _rss_windows_ctypes():
    if not sys.platform.startswith("win"):
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
                ("PrivateUsage", ctypes.c_size_t),
            ]

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", wintypes.DWORD),
                ("dwMemoryLoad", wintypes.DWORD),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        counters = PROCESS_MEMORY_COUNTERS_EX()
        counters.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS_EX)
        get_current_process = ctypes.windll.kernel32.GetCurrentProcess
        get_current_process.restype = wintypes.HANDLE
        get_memory_info = ctypes.windll.psapi.GetProcessMemoryInfo
        get_memory_info.argtypes = (wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD)
        handle = get_current_process()
        ok = get_memory_info(
            handle,
            ctypes.byref(counters),
            ctypes.sizeof(PROCESS_MEMORY_COUNTERS_EX),
        )
        if not ok:
            return None
        mem = MEMORYSTATUSEX()
        mem.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem))
        return {
            "rss_bytes": int(counters.WorkingSetSize or counters.PrivateUsage or 0),
            # (v5.44.204) what the program holds, paged out or not (core/memory_watch)
            "private_bytes": int(counters.PrivateUsage or 0),
            "available_bytes": int(mem.ullAvailPhys or 0),
            "total_bytes": int(mem.ullTotalPhys or 0),
            "memory_load_percent": float(mem.dwMemoryLoad or 0),
        }
    except Exception:
        return None


def process_memory_snapshot():
    """Return process/system RAM snapshot.  All fields are best-effort bytes."""
    return _rss_psutil() or _rss_windows_ctypes() or {
        "rss_bytes": 0,
        "available_bytes": 0,
        "total_bytes": 0,
        "memory_load_percent": 0.0,
    }


def mb(value: int | float) -> float:
    return float(value or 0) / (1024.0 * 1024.0)
