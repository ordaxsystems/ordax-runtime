"""Typed Windows desktop observation and input for ORDAX Dev.

These actions are intentionally separate from browser control. They operate on
the interactive Windows desktop and therefore must be gated by the Chat App's
project capability policy before being exposed to a model.
"""
from __future__ import annotations

import ctypes
import os
import json
import shutil
import subprocess
import time
import uuid
from ctypes import wintypes
from pathlib import Path
from typing import Any

from .models import ActionResult


_MOUSE = {
    "left": (0x0002, 0x0004),
    "right": (0x0008, 0x0010),
    "middle": (0x0020, 0x0040),
}
_WHEEL = 0x0800
_HWHEEL = 0x01000

_VK = {
    "backspace": 0x08,
    "tab": 0x09,
    "enter": 0x0D,
    "shift": 0x10,
    "ctrl": 0x11,
    "alt": 0x12,
    "pause": 0x13,
    "capslock": 0x14,
    "escape": 0x1B,
    "space": 0x20,
    "pageup": 0x21,
    "pagedown": 0x22,
    "end": 0x23,
    "home": 0x24,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "insert": 0x2D,
    "delete": 0x2E,
    "win": 0x5B,
}
for _i in range(1, 25):
    _VK[f"f{_i}"] = 0x6F + _i
for _ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789":
    _VK[_ch.lower()] = ord(_ch)

_KEYEVENTF_KEYUP = 0x0002
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_APPWINDOW = 0x00040000
_GWL_EXSTYLE = -20
# PrintWindow flag: ask the window to paint its full content into our DC,
# instead of copying the already-composited screen (which would show whatever
# window happens to be on top). GPU-accelerated content (Electron/Chromium)
# may still come back black; that is a platform limit, not a silent failure
# of this path — see _capture_window_image.
_PW_RENDERFULLCONTENT = 0x00000002
_SRCCOPY = 0x00CC0020
_BI_RGB = 0
_DIB_RGB_COLORS = 0

_ULONG_PTR = ctypes.c_size_t

_TH32CS_SNAPPROCESS = 0x00000002
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", _ULONG_PTR),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    # Public PSAPI memory counters: working set measures resident process RAM.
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
    ]


class _POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class _MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", wintypes.WPARAM),
        ("lParam", wintypes.LPARAM),
        ("time", wintypes.DWORD),
        ("pt", _POINT),
        ("lPrivate", wintypes.DWORD),
    ]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 1)]


class _MEMORYSTATUSEX(ctypes.Structure):
    # GlobalMemoryStatusEx physical-memory counters. Only total/available
    # physical RAM is read; pagefile and virtual counters are not used.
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


_DRIVE_FIXED = 3
_SYSTEM_METRICS_CPU_WINDOW_SECONDS = 0.2
_SYSTEM_METRICS_MAX_VOLUMES = 32

# Real (non-pseudo) filesystems reported as disk volumes on POSIX.
_POSIX_DISK_FSTYPES = frozenset({
    "ext4", "xfs", "btrfs", "zfs", "apfs", "ntfs", "ntfs3", "vfat", "exfat",
})


_CRITICAL_PROCESS_NAMES = frozenset({
    "system",
    "registry",
    "memory compression",
    "smss.exe",
    "csrss.exe",
    "wininit.exe",
    "winlogon.exe",
    "services.exe",
    "lsass.exe",
    "fontdrvhost.exe",
})

class ComputerControlActions:
    @staticmethod
    def _normalize_process_item(item: dict[str, Any]) -> dict[str, Any]:
        def bounded(value: Any, limit: int = 2000) -> str:
            return str(value or "").replace("\x00", "").strip()[:limit]

        pid = int(item.get("pid") or item.get("ProcessId") or 0)
        ppid = int(item.get("parent_pid") or item.get("ParentProcessId") or 0)
        result: dict[str, Any] = {
            "pid": pid,
            "parent_pid": ppid,
            "name": bounded(item.get("name") or item.get("Name"), 260),
            "executable": bounded(item.get("executable") or item.get("ExecutablePath"), 2000),
        }
        working_set = item.get("working_set_bytes")
        if type(working_set) is int and working_set >= 0:
            result["working_set_bytes"] = working_set
        cpu_seconds = item.get("cpu_time_seconds")
        if type(cpu_seconds) in (int, float) and 0 <= cpu_seconds < 1e15:
            result["cpu_time_seconds"] = round(float(cpu_seconds), 3)
        return result

    @staticmethod
    def _windows_process_metrics(process: int, *, kernel32: Any, psapi: Any) -> dict[str, Any]:
        # Only called on explicit include_metrics=true; no CIM, PowerShell,
        # background polling or extra process handle is required.
        result: dict[str, Any] = {}
        counters = _PROCESS_MEMORY_COUNTERS()
        counters.cb = ctypes.sizeof(counters)
        if psapi.GetProcessMemoryInfo(process, ctypes.byref(counters), counters.cb):
            result["working_set_bytes"] = int(counters.WorkingSetSize)
        created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
        if kernel32.GetProcessTimes(
            process, ctypes.byref(created), ctypes.byref(exited),
            ctypes.byref(kernel), ctypes.byref(user),
        ):
            ticks = (
                (int(kernel.dwHighDateTime) << 32) + int(kernel.dwLowDateTime)
                + (int(user.dwHighDateTime) << 32) + int(user.dwLowDateTime)
            )
            result["cpu_time_seconds"] = round(ticks / 10_000_000, 3)
        return result

    @staticmethod
    def _ps_cpu_seconds(value: str) -> int | None:
        # ps(1) time can be MM:SS, HH:MM:SS or D-HH:MM:SS.
        try:
            day, sep, clock = value.partition("-")
            days = int(day) if sep else 0
            parts = [int(x) for x in (clock if sep else value).split(":")]
            if not 2 <= len(parts) <= 3 or any(x < 0 for x in parts):
                return None
            if parts[-1] >= 60 or parts[-2] >= 60:
                return None
            return days * 86400 + (parts[0] * 3600 + parts[1] * 60 + parts[2]
                                   if len(parts) == 3 else parts[0] * 60 + parts[1])
        except (TypeError, ValueError):
            return None

    @classmethod
    def _system_process_snapshot(cls, include_metrics: bool = False) -> list[dict[str, Any]]:
        if os.name == "nt":
            kernel32 = ctypes.windll.kernel32
            kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
            kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
            kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
            kernel32.Process32FirstW.restype = wintypes.BOOL
            kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
            kernel32.Process32NextW.restype = wintypes.BOOL
            kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.QueryFullProcessImageNameW.argtypes = [
                wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                ctypes.POINTER(wintypes.DWORD),
            ]
            kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
            psapi = None
            if include_metrics:
                psapi = ctypes.windll.psapi
                psapi.GetProcessMemoryInfo.argtypes = [
                    wintypes.HANDLE, ctypes.POINTER(_PROCESS_MEMORY_COUNTERS), wintypes.DWORD,
                ]
                psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
                kernel32.GetProcessTimes.argtypes = [
                    wintypes.HANDLE, *([ctypes.POINTER(wintypes.FILETIME)] * 4),
                ]
                kernel32.GetProcessTimes.restype = wintypes.BOOL

            snapshot = kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
            if not snapshot or snapshot == _INVALID_HANDLE_VALUE:
                raise OSError(f"CreateToolhelp32Snapshot failed: {ctypes.get_last_error()}")

            items: list[dict[str, Any]] = []
            entry = _PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
            try:
                has_entry = bool(kernel32.Process32FirstW(snapshot, ctypes.byref(entry)))
                while has_entry:
                    pid = int(entry.th32ProcessID)
                    if pid > 0:
                        details: dict[str, Any] = {
                            "pid": pid,
                            "parent_pid": int(entry.th32ParentProcessID),
                            "name": entry.szExeFile,
                        }
                        process = kernel32.OpenProcess(
                            _PROCESS_QUERY_LIMITED_INFORMATION, False, pid,
                        )
                        if process:
                            try:
                                capacity = 32768
                                buffer = ctypes.create_unicode_buffer(capacity)
                                size = wintypes.DWORD(capacity)
                                if kernel32.QueryFullProcessImageNameW(
                                    process, 0, buffer, ctypes.byref(size),
                                ):
                                    details["executable"] = buffer.value
                                if include_metrics and psapi is not None:
                                    details.update(cls._windows_process_metrics(
                                        process, kernel32=kernel32, psapi=psapi,
                                    ))
                            finally:
                                kernel32.CloseHandle(process)
                        items.append(cls._normalize_process_item(details))
                    has_entry = bool(kernel32.Process32NextW(snapshot, ctypes.byref(entry)))
            finally:
                kernel32.CloseHandle(snapshot)
            return items

        ps_columns = "pid=,ppid=,rss=,time=,comm=" if include_metrics else "pid=,ppid=,comm="
        completed = subprocess.run(
            ["ps", "-eo", ps_columns],
            capture_output=True, text=True, timeout=15, shell=False,
        )
        if completed.returncode != 0:
            raise OSError((completed.stderr or "process enumeration failed").strip()[:2000])
        items: list[dict[str, Any]] = []
        for line in (completed.stdout or "").splitlines():
            parts = line.strip().split(None, 4 if include_metrics else 2)
            if len(parts) < (5 if include_metrics else 3):
                continue
            try:
                pid = int(parts[0])
                ppid = int(parts[1])
            except ValueError:
                continue
            details: dict[str, Any] = {
                "pid": pid,
                "parent_pid": ppid,
                "name": parts[4] if include_metrics else parts[2],
            }
            if include_metrics:
                try:
                    rss_kb = int(parts[2])
                    if rss_kb >= 0:
                        details["working_set_bytes"] = rss_kb * 1024
                except ValueError:
                    pass
                cpu_seconds = cls._ps_cpu_seconds(parts[3])
                if cpu_seconds is not None:
                    details["cpu_time_seconds"] = cpu_seconds
            items.append(cls._normalize_process_item(details))
        return items

    @classmethod
    def _system_process_by_pid(cls, pid: int) -> dict[str, Any] | None:
        return next((item for item in cls._system_process_snapshot() if item["pid"] == pid), None)

    def computer_processes(self, payload: dict[str, Any]) -> ActionResult:
        allowed = {"query", "max_items", "include_metrics"}
        unsupported = sorted(set(payload) - allowed)
        if unsupported:
            return ActionResult(False, "unsupported field(s): " + ", ".join(unsupported))
        query = str(payload.get("query") or "").strip().casefold()
        try:
            max_items = int(payload.get("max_items", 200))
        except (TypeError, ValueError):
            return ActionResult(False, "max_items must be an integer")
        if not 1 <= max_items <= 1000:
            return ActionResult(False, "max_items must be between 1 and 1000")

        include_metrics = payload.get("include_metrics", False)
        if not isinstance(include_metrics, bool):
            return ActionResult(False, "include_metrics must be a boolean")
        try:
            items = (
                self._system_process_snapshot(include_metrics=True)
                if include_metrics else self._system_process_snapshot()
            )
        except (OSError, ValueError, json.JSONDecodeError, subprocess.TimeoutExpired) as error:
            return ActionResult(False, f"process enumeration failed: {type(error).__name__}: {error}")

        if query:
            items = [
                item for item in items
                if query in str(item.get("name") or "").casefold()
                or query in str(item.get("executable") or "").casefold()
            ]
        items.sort(key=lambda item: (str(item.get("name") or "").casefold(), int(item["pid"])))
        total = len(items)
        return ActionResult(
            True,
            "system processes ready",
            {"processes": items[:max_items], "total_matches": total, "truncated": total > max_items},
        )

    @staticmethod
    def _filetime_ticks(value: wintypes.FILETIME) -> int:
        return (int(value.dwHighDateTime) << 32) + int(value.dwLowDateTime)

    @staticmethod
    def _cpu_percent_from_samples(before: tuple[int, int], after: tuple[int, int]) -> float | None:
        """CPU busy percent between two (idle_ticks, total_ticks) samples.

        Windows kernel time already includes idle time, so total is
        kernel + user and busy is total - idle. The same formula applies
        to /proc/stat ticks. Returns None when no ticks elapsed.
        """
        idle_delta = after[0] - before[0]
        total_delta = after[1] - before[1]
        if total_delta <= 0 or idle_delta < 0:
            return None
        busy = total_delta - idle_delta
        if busy < 0:
            busy = 0
        return round(100.0 * busy / total_delta, 1)

    @staticmethod
    def _windows_cpu_sample(kernel32: Any) -> tuple[int, int]:
        idle, kernel, user = (wintypes.FILETIME() for _ in range(3))
        if not kernel32.GetSystemTimes(
            ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user),
        ):
            raise OSError(f"GetSystemTimes failed: {ctypes.get_last_error()}")
        total = (
            ComputerControlActions._filetime_ticks(kernel)
            + ComputerControlActions._filetime_ticks(user)
        )
        return ComputerControlActions._filetime_ticks(idle), total

    @staticmethod
    def _windows_memory_bytes(kernel32: Any) -> dict[str, int]:
        status = _MEMORYSTATUSEX()
        status.dwLength = ctypes.sizeof(status)
        if not kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            raise OSError(f"GlobalMemoryStatusEx failed: {ctypes.get_last_error()}")
        total = int(status.ullTotalPhys)
        available = int(status.ullAvailPhys)
        if total <= 0:
            raise OSError("GlobalMemoryStatusEx returned no physical memory")
        return {"total_bytes": total, "available_bytes": available}

    @staticmethod
    def _windows_volumes(kernel32: Any) -> list[str]:
        drives = kernel32.GetLogicalDrives()
        if not drives:
            raise OSError(f"GetLogicalDrives failed: {ctypes.get_last_error()}")
        volumes: list[str] = []
        for index in range(26):
            if not drives & (1 << index):
                continue
            root = f"{chr(ord('A') + index)}:\\"
            if kernel32.GetDriveTypeW(root) == _DRIVE_FIXED:
                volumes.append(root)
        return volumes[:_SYSTEM_METRICS_MAX_VOLUMES]

    @staticmethod
    def _parse_meminfo(text: str) -> dict[str, int]:
        values: dict[str, int] = {}
        for line in text.splitlines():
            key, sep, rest = line.partition(":")
            if not sep:
                continue
            parts = rest.strip().split()
            if len(parts) < 2 or parts[1] != "kB":
                continue
            try:
                values[key.strip()] = int(parts[0]) * 1024
            except ValueError:
                continue
        total = values.get("MemTotal", 0)
        available = values.get("MemAvailable", values.get("MemFree", 0))
        if total <= 0:
            raise OSError("/proc/meminfo has no MemTotal")
        return {"total_bytes": total, "available_bytes": available}

    @staticmethod
    def _parse_proc_stat_cpu(text: str) -> tuple[int, int]:
        for line in text.splitlines():
            if line.startswith("cpu "):
                fields = line.split()[1:]
                try:
                    ticks = [int(field) for field in fields]
                except ValueError:
                    raise OSError("/proc/stat cpu line is not numeric")
                if len(ticks) < 4:
                    raise OSError("/proc/stat cpu line is too short")
                idle = ticks[3] + (ticks[4] if len(ticks) > 4 else 0)
                return idle, sum(ticks)
        raise OSError("/proc/stat has no aggregate cpu line")

    @staticmethod
    def _parse_proc_mounts(text: str) -> list[str]:
        volumes: list[str] = []
        for line in text.splitlines():
            parts = line.split()
            if len(parts) < 3:
                continue
            mountpoint, fstype = parts[1], parts[2]
            if fstype not in _POSIX_DISK_FSTYPES:
                continue
            if mountpoint not in volumes:
                volumes.append(mountpoint)
        if "/" not in volumes:
            volumes.insert(0, "/")
        return volumes[:_SYSTEM_METRICS_MAX_VOLUMES]

    @staticmethod
    def _disk_item(volume: str) -> dict[str, Any]:
        usage = shutil.disk_usage(volume)
        total = int(usage.total)
        free = int(usage.free)
        if total <= 0:
            raise OSError(f"disk {volume} reports no capacity")
        used = total - free
        return {
            "volume": volume,
            "total_bytes": total,
            "free_bytes": free,
            "used_bytes": used,
            "used_percent": round(100.0 * used / total, 1),
        }

    @classmethod
    def _system_metrics(cls, *, window_seconds: float = _SYSTEM_METRICS_CPU_WINDOW_SECONDS) -> dict[str, Any]:
        """Bounded CPU/memory/disk snapshot without PowerShell, WMI or polling.

        CPU percent is the average busy percent over one short sampling
        window (two system-time samples `window_seconds` apart), not an
        instantaneous or since-boot value. Memory is physical RAM; disks
        are fixed volumes only (Windows) or real filesystems (POSIX).
        """
        if os.name == "nt":
            kernel32 = ctypes.windll.kernel32
            kernel32.GetSystemTimes.argtypes = [ctypes.POINTER(wintypes.FILETIME)] * 3
            kernel32.GetSystemTimes.restype = wintypes.BOOL
            kernel32.GlobalMemoryStatusEx.argtypes = [ctypes.POINTER(_MEMORYSTATUSEX)]
            kernel32.GlobalMemoryStatusEx.restype = wintypes.BOOL
            kernel32.GetLogicalDrives.argtypes = []
            kernel32.GetLogicalDrives.restype = wintypes.DWORD
            kernel32.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
            kernel32.GetDriveTypeW.restype = wintypes.UINT
            memory = cls._windows_memory_bytes(kernel32)
            before = cls._windows_cpu_sample(kernel32)
            time.sleep(window_seconds)
            after = cls._windows_cpu_sample(kernel32)
            volumes = cls._windows_volumes(kernel32)
        else:
            with open("/proc/meminfo", encoding="utf-8") as handle:
                memory = cls._parse_meminfo(handle.read())
            with open("/proc/stat", encoding="utf-8") as handle:
                before = cls._parse_proc_stat_cpu(handle.read())
            time.sleep(window_seconds)
            with open("/proc/stat", encoding="utf-8") as handle:
                after = cls._parse_proc_stat_cpu(handle.read())
            with open("/proc/mounts", encoding="utf-8") as handle:
                volumes = cls._parse_proc_mounts(handle.read())
        cpu_percent = cls._cpu_percent_from_samples(before, after)
        if cpu_percent is None:
            raise OSError("CPU sampling produced no elapsed ticks")
        total = memory["total_bytes"]
        available = memory["available_bytes"]
        used = total - available
        return {
            "cpu_percent": cpu_percent,
            "cpu_percent_window_seconds": window_seconds,
            "cpu_count": os.cpu_count(),
            "memory_total_bytes": total,
            "memory_available_bytes": available,
            "memory_used_bytes": used,
            "memory_used_percent": round(100.0 * used / total, 1),
            "disks": [cls._disk_item(volume) for volume in volumes],
            "sampled_at_unix": int(time.time()),
        }

    def computer_system_metrics(self, payload: dict[str, Any]) -> ActionResult:
        unsupported = sorted(set(payload))
        if unsupported:
            return ActionResult(False, "unsupported field(s): " + ", ".join(unsupported))
        try:
            data = self._system_metrics()
        except (OSError, ValueError) as error:
            return ActionResult(False, f"system metrics unavailable: {type(error).__name__}: {error}")
        return ActionResult(True, "system metrics ready", data)

    def computer_terminate_process(self, payload: dict[str, Any]) -> ActionResult:
        allowed = {"pid", "expected_name", "force", "tree"}
        unsupported = sorted(set(payload) - allowed)
        if unsupported:
            return ActionResult(False, "unsupported field(s): " + ", ".join(unsupported))
        try:
            pid = int(payload.get("pid"))
        except (TypeError, ValueError):
            return ActionResult(False, "pid must be an integer")
        if pid <= 0:
            return ActionResult(False, "pid must be positive")

        expected_name = str(payload.get("expected_name") or "").strip()
        if not expected_name or len(expected_name) > 260:
            return ActionResult(False, "expected_name is required and must be at most 260 characters")
        force = payload.get("force", False)
        tree = payload.get("tree", True)
        if not isinstance(force, bool) or not isinstance(tree, bool):
            return ActionResult(False, "force and tree must be boolean")

        current_pid = os.getpid()
        parent_pid = os.getppid()
        if pid in {current_pid, parent_pid}:
            return ActionResult(False, "refusing to terminate the active ORDAX process")

        try:
            item = self._system_process_by_pid(pid)
        except (OSError, ValueError, json.JSONDecodeError, subprocess.TimeoutExpired) as error:
            return ActionResult(False, f"process inspection failed: {type(error).__name__}: {error}")
        if item is None:
            return ActionResult(False, "process no longer exists")

        actual_name = str(item.get("name") or "")
        if actual_name.casefold() != expected_name.casefold():
            return ActionResult(False, "process identity changed; expected_name does not match current PID", {
                "pid": pid,
                "expected_name": expected_name,
                "actual_name": actual_name,
            })

        normalized_name = actual_name.casefold()
        if normalized_name in _CRITICAL_PROCESS_NAMES or normalized_name.startswith("ordax"):
            return ActionResult(False, f"refusing to terminate protected process: {actual_name}")

        try:
            if os.name == "nt":
                command = ["taskkill", "/PID", str(pid)]
                if tree:
                    command.append("/T")
                if force:
                    command.append("/F")
                completed = subprocess.run(
                    command,
                    capture_output=True,
                    text=True,
                    timeout=15,
                    shell=False,
                )
                if completed.returncode != 0:
                    return ActionResult(False, "process termination failed", {
                        "pid": pid,
                        "name": actual_name,
                        "stderr": (completed.stderr or "")[-2000:],
                    })
            else:
                import signal
                os.kill(pid, signal.SIGKILL if force else signal.SIGTERM)
        except (OSError, subprocess.TimeoutExpired) as error:
            return ActionResult(False, f"process termination failed: {type(error).__name__}: {error}")

        return ActionResult(True, "process termination requested", {
            "pid": pid,
            "name": actual_name,
            "force": force,
            "tree": tree if os.name == "nt" else False,
        })

    @staticmethod
    def _windows_only() -> None:
        if os.name != "nt":
            raise ValueError("computer control is currently available only on Windows")

    @staticmethod
    def _user32():
        ComputerControlActions._windows_only()
        return ctypes.windll.user32

    @staticmethod
    def _gdi32():
        ComputerControlActions._windows_only()
        return ctypes.windll.gdi32

    @staticmethod
    def _window_pid(user32: Any, hwnd: int) -> int:
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value)

    def _capture_window_image(self, hwnd: int) -> tuple[Any, str]:
        """Capture one window by handle, even when another window covers it.

        Primary path is PrintWindow(PW_RENDERFULLCONTENT): the target window
        paints itself into our memory DC, so pixels on top of it on the
        composited screen never leak in. If the window refuses to paint
        (PrintWindow returns FALSE), fall back to a plain GDI copy of the
        window's own DC (GetDC/BitBlt) — documented, and still never a
        composited-screen grab. Both paths failing is an explicit error, never
        a black image passed off as a capture.

        Known platform limits (not retried, not hidden): a minimized window
        has no DWM composition surface and is rejected by the caller before
        this runs; GPU-accelerated content (Electron/Chromium) may render
        black via PrintWindow and must be validated live on the device.

        Returns (PIL image, capture_method), capture_method in
        {"printwindow", "gdi_bitblt"}. Windows only; raises ValueError off
        Windows and RuntimeError on any capture failure.
        """
        from PIL import Image

        user32 = self._user32()
        gdi32 = self._gdi32()
        rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            raise RuntimeError("window rect unavailable")
        width = int(rect.right - rect.left)
        height = int(rect.bottom - rect.top)
        if width <= 0 or height <= 0:
            raise RuntimeError("window has no visible area")
        hdc_screen = None
        hdc_mem = None
        hbitmap = None
        hdc_window = None
        old_bitmap = None
        try:
            hdc_screen = user32.GetDC(None)
            if not hdc_screen:
                raise RuntimeError("screen device context unavailable")
            hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
            hbitmap = gdi32.CreateCompatibleBitmap(hdc_screen, width, height)
            if not hdc_mem or not hbitmap:
                raise RuntimeError("compatible device context unavailable")
            old_bitmap = gdi32.SelectObject(hdc_mem, hbitmap)
            if bool(user32.PrintWindow(hwnd, hdc_mem, _PW_RENDERFULLCONTENT)):
                method = "printwindow"
            else:
                # Documented fallback: copy the window's own DC. This still
                # reads the target window, never the composited screen.
                hdc_window = user32.GetDC(hwnd)
                if not hdc_window or not gdi32.BitBlt(
                    hdc_mem, 0, 0, width, height, hdc_window, 0, 0, _SRCCOPY
                ):
                    raise RuntimeError(
                        "window capture failed: PrintWindow and GDI fallback both failed"
                    )
                method = "gdi_bitblt"
            header = _BITMAPINFOHEADER()
            header.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            header.biWidth = width
            header.biHeight = -height  # top-down DIB, no vertical flip
            header.biPlanes = 1
            header.biBitCount = 32
            header.biCompression = _BI_RGB
            info = _BITMAPINFO()
            info.bmiHeader = header
            pixels = ctypes.create_string_buffer(width * height * 4)
            lines = int(gdi32.GetDIBits(
                hdc_mem, hbitmap, 0, height, pixels, ctypes.byref(info), _DIB_RGB_COLORS
            ))
            if lines != height:
                raise RuntimeError("window pixel read failed")
            return (
                Image.frombytes("RGB", (width, height), bytes(pixels), "raw", "BGRX"),
                method,
            )
        finally:
            if old_bitmap is not None and hdc_mem:
                gdi32.SelectObject(hdc_mem, old_bitmap)
            if hbitmap:
                gdi32.DeleteObject(hbitmap)
            if hdc_mem:
                gdi32.DeleteDC(hdc_mem)
            if hdc_window:
                user32.ReleaseDC(hwnd, hdc_window)
            if hdc_screen:
                user32.ReleaseDC(None, hdc_screen)

    def _computer_artifact_path(self) -> Path:
        root = (self.config.state_dir / "artifacts" / "computer").resolve()
        root.mkdir(parents=True, exist_ok=True)
        return root / f"computer-{uuid.uuid4().hex}.png"

    @staticmethod
    def _window_info(hwnd: int) -> dict[str, Any] | None:
        user32 = ctypes.windll.user32
        if not hwnd or not user32.IsWindowVisible(hwnd):
            return None
        length = int(user32.GetWindowTextLengthW(hwnd))
        if length <= 0:
            return None
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, length + 1)
        title = buffer.value.strip()
        if not title:
            return None
        rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return {
            "handle": f"0x{int(hwnd):X}",
            "title": title[:1000],
            "pid": int(pid.value),
            "rect": {
                "left": int(rect.left),
                "top": int(rect.top),
                "right": int(rect.right),
                "bottom": int(rect.bottom),
                "width": max(0, int(rect.right - rect.left)),
                "height": max(0, int(rect.bottom - rect.top)),
            },
            "foreground": int(hwnd) == int(user32.GetForegroundWindow()),
        }

    @staticmethod
    def _window_style_is_user_selectable(ex_style: int) -> bool:
        """Match the shell's app-window semantics for enumeration targets.

        Tool windows are normally auxiliary surfaces and should not compete with
        their owning application in the model-facing window list. APPWINDOW is
        the explicit Win32 opt-in that makes a tool-style surface user-facing.
        """
        style = int(ex_style) & 0xFFFFFFFF
        return not bool(style & _WS_EX_TOOLWINDOW) or bool(style & _WS_EX_APPWINDOW)

    @classmethod
    def _window_is_user_selectable(cls, hwnd: int) -> bool:
        user32 = ctypes.windll.user32
        ex_style = int(user32.GetWindowLongW(hwnd, _GWL_EXSTYLE))
        return cls._window_style_is_user_selectable(ex_style)

    @staticmethod
    def _parse_handle(raw: Any) -> int:
        if isinstance(raw, int):
            value = raw
        else:
            text = str(raw or "").strip().lower()
            try:
                value = int(text, 16) if text.startswith("0x") else int(text)
            except ValueError as error:
                raise ValueError("window handle must be an integer or 0x-prefixed value") from error
        if value <= 0:
            raise ValueError("window handle must be positive")
        return value

    def computer_windows(self, payload: dict[str, Any]) -> ActionResult:
        try:
            self._windows_only()
        except ValueError as error:
            return ActionResult(False, str(error))
        max_items = max(1, min(int(payload.get("max_items", 100)), 500))
        items: list[dict[str, Any]] = []
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def callback(hwnd, _lparam):
            handle = int(hwnd)
            if not self._window_is_user_selectable(handle):
                return True
            info = self._window_info(handle)
            if info is not None:
                items.append(info)
            return len(items) < max_items

        callback_ref = callback_type(callback)
        ctypes.windll.user32.EnumWindows(callback_ref, 0)
        items.sort(key=lambda item: (not item["foreground"], item["title"].casefold()))
        return ActionResult(
            True,
            "desktop windows ready",
            {"windows": items[:max_items], "truncated": len(items) >= max_items},
        )

    def computer_active_window(self, payload: dict[str, Any]) -> ActionResult:
        try:
            hwnd = int(self._user32().GetForegroundWindow())
        except ValueError as error:
            return ActionResult(False, str(error))
        info = self._window_info(hwnd)
        if info is None:
            return ActionResult(False, "foreground window is unavailable")
        return ActionResult(True, "foreground window ready", info)

    def computer_screenshot(self, payload: dict[str, Any]) -> ActionResult:
        """Capture the desktop, the foreground window, or one window by handle.

        mode="window" never photographs the composited screen: it captures
        the target HWND via PrintWindow (GDI fallback documented in
        _capture_window_image), so a window covered by another app is still
        captured. A minimized window has no DWM composition surface and is
        rejected with window_minimized_not_capturable — never a silent black
        image. desktop/active_window behaviour is unchanged.
        """
        try:
            self._windows_only()
        except ValueError as error:
            return ActionResult(False, str(error))
        mode = str(payload.get("mode") or "desktop").strip().lower()
        if mode not in {"desktop", "active_window", "window"}:
            return ActionResult(False, "mode must be desktop, active_window or window")
        include_preview = payload.get("include_preview", False)
        if type(include_preview) is not bool:
            return ActionResult(False, "include_preview must be boolean")
        target = self._computer_artifact_path()
        window_handle: str | None = None
        window_pid: int | None = None
        capture_method: str | None = None
        try:
            # Windows-only capture dependency. The OrdaX OS Native Product
            # Runtime must import the canonical action registry without PIL.
            from PIL import ImageGrab

            if mode == "window":
                raw_handle = payload.get("handle")
                if raw_handle is None or (
                    isinstance(raw_handle, str) and not raw_handle.strip()
                ):
                    return ActionResult(
                        False,
                        'mode "window" requires a window handle',
                        {"error_code": "window_handle_required", "mode": "window"},
                    )
                try:
                    hwnd = self._parse_handle(raw_handle)
                except ValueError as error:
                    return ActionResult(False, str(error), {
                        "error_code": "window_handle_invalid", "mode": "window",
                    })
                user32 = self._user32()
                if not user32.IsWindow(hwnd):
                    return ActionResult(False, "window handle does not exist", {
                        "error_code": "window_not_found",
                        "mode": "window",
                        "handle": f"0x{hwnd:X}",
                    })
                if user32.IsIconic(hwnd):
                    return ActionResult(
                        False,
                        "window is minimized and cannot be captured: a minimized "
                        "window has no composition surface; restore it first "
                        "(computer.focus_window) or leave the app open in the "
                        "background without minimizing",
                        {
                            "error_code": "window_minimized_not_capturable",
                            "mode": "window",
                            "handle": f"0x{hwnd:X}",
                        },
                    )
                expected_pid = payload.get("expected_pid")
                if expected_pid is not None and (
                    type(expected_pid) is not int or expected_pid <= 0
                ):
                    return ActionResult(False, "expected_pid must be a positive integer", {
                        "error_code": "window_pid_invalid",
                        "mode": "window",
                        "handle": f"0x{hwnd:X}",
                    })
                window_pid = self._window_pid(user32, hwnd)
                if expected_pid is not None and window_pid != expected_pid:
                    return ActionResult(
                        False,
                        "window handle does not belong to expected_pid",
                        {
                            "error_code": "window_pid_mismatch",
                            "mode": "window",
                            "handle": f"0x{hwnd:X}",
                            "pid": window_pid,
                            "expected_pid": expected_pid,
                        },
                    )
                window_handle = f"0x{hwnd:X}"
                image, capture_method = self._capture_window_image(hwnd)
            elif mode == "active_window":
                hwnd = int(self._user32().GetForegroundWindow())
                info = self._window_info(hwnd)
                if info is None:
                    return ActionResult(False, "foreground window is unavailable")
                rect = info["rect"]
                bbox = (rect["left"], rect["top"], rect["right"], rect["bottom"])
                image = ImageGrab.grab(bbox=bbox, all_screens=True)
            else:
                image = ImageGrab.grab(all_screens=True)
            image.save(target, "PNG")
            width, height = image.size
            original_size = int(target.stat().st_size)
            result = {
                "scope": "device",
                "mode": mode,
                "coordinate_space": "physical_pixels",
                "artifact_name": target.name,
                "image_path": str(target),
                "width": int(width),
                "height": int(height),
                "size_bytes": original_size,
            }
            if mode == "window":
                result.update({
                    "handle": window_handle,
                    "pid": window_pid,
                    "capture_method": capture_method,
                })
            if include_preview:
                # Reuse the same captured pixels as Chromium; no extra grab.
                from .image_preview import bounded_jpeg_preview

                try:
                    result.update({"source_size_bytes": original_size,
                                   **bounded_jpeg_preview(image)})
                except ValueError:
                    return ActionResult(False, "screenshot preview byte budget exceeded",
                                        {"error_code": "screenshot_preview_too_large"})
        except Exception as error:
            return ActionResult(False, f"desktop screenshot failed: {type(error).__name__}: {error}")
        return ActionResult(True, "desktop screenshot captured", result)

    @staticmethod
    def _current_thread_id() -> int:
        return int(ctypes.windll.kernel32.GetCurrentThreadId())

    @staticmethod
    def _ensure_current_thread_message_queue(user32: Any) -> None:
        # AttachThreadInput requires both threads to own a message queue.
        # Background worker threads may not have one yet. Microsoft documents
        # PeekMessage(..., PM_NOREMOVE) as the supported way to force creation.
        message = _MSG()
        user32.PeekMessageW(
            ctypes.byref(message),
            None,
            0x0400,  # WM_USER
            0x0400,
            0x0000,  # PM_NOREMOVE
        )

    def computer_focus_window(self, payload: dict[str, Any]) -> ActionResult:
        try:
            user32 = self._user32()
            hwnd = self._parse_handle(payload.get("handle"))
        except ValueError as error:
            return ActionResult(False, str(error))
        if not user32.IsWindow(hwnd):
            return ActionResult(False, "window handle does not exist")

        # Windows may reject SetForegroundWindow when the caller doesn't own the
        # current foreground input queue. Temporarily join the caller, foreground
        # and target input queues, focus the requested visible window, then always
        # detach. This avoids click/ALT-key workarounds and never changes app data.
        attached: list[tuple[int, int]] = []

        def attach(first: int, second: int) -> None:
            if not first or not second or first == second:
                return
            pair = (first, second)
            if pair in attached:
                return
            if bool(user32.AttachThreadInput(first, second, True)):
                attached.append(pair)

        try:
            foreground_hwnd = int(user32.GetForegroundWindow() or 0)
            self._ensure_current_thread_message_queue(user32)
            caller_thread = self._current_thread_id()
            foreground_thread = int(
                user32.GetWindowThreadProcessId(foreground_hwnd, None) or 0
            ) if foreground_hwnd else 0
            target_thread = int(user32.GetWindowThreadProcessId(hwnd, None) or 0)

            attach(caller_thread, foreground_thread)
            attach(caller_thread, target_thread)
            attach(target_thread, foreground_thread)

            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            user32.BringWindowToTop(hwnd)
            ok = bool(user32.SetForegroundWindow(hwnd))
            user32.SetActiveWindow(hwnd)
            user32.SetFocus(hwnd)
            # Keep the input queues joined until Windows has committed the
            # foreground transition; detaching earlier can revert the focus.
            time.sleep(0.08)
            info = self._window_info(hwnd)
        finally:
            for first, second in reversed(attached):
                user32.AttachThreadInput(first, second, False)

        focused = bool(ok or (info and info.get("foreground")))
        data = dict(info or {"handle": f"0x{hwnd:X}"})
        data["focus_diagnostics"] = {
            "requested_handle": f"0x{hwnd:X}",
            "initial_foreground_handle": (
                f"0x{foreground_hwnd:X}" if foreground_hwnd else None
            ),
            "caller_thread_id": caller_thread,
            "foreground_thread_id": foreground_thread or None,
            "target_thread_id": target_thread or None,
            "attached_thread_pairs": [
                {"first": first, "second": second}
                for first, second in attached
            ],
            "set_foreground_window_returned": bool(ok),
            "observed_foreground": bool(info and info.get("foreground")),
            "reason": None if focused else "windows_foreground_activation_rejected",
        }
        return ActionResult(
            focused,
            (
                "window focused"
                if focused
                else "window focus was rejected by Windows foreground activation policy"
            ),
            data,
        )

    def computer_click(self, payload: dict[str, Any]) -> ActionResult:
        if payload.get("mode") == "background":
            from .computer_background_input import UnsupportedBackgroundTarget
            if payload.get("control_text") is not None and (
                payload.get("control_name") is not None
                or payload.get("x") is not None
                or payload.get("y") is not None
            ):
                return ActionResult(False, "background_click_target_ambiguous", {
                    "error_code": "background_click_target_ambiguous",
                    "mode": "background",
                    "action_dispatched": False,
                })
            if payload.get("control_text") is not None:
                from .computer_background_button import click_background_button
                try:
                    data = click_background_button(payload)
                except UnsupportedBackgroundTarget as error:
                    return ActionResult(False, str(error), {
                        "error_code": str(error), "mode": "background",
                        "action_dispatched": False,
                    })
                return ActionResult(True, "native background button message dispatched", data)
            from .computer_background_click import click_background_uia
            try:
                data = click_background_uia(payload)
            except UnsupportedBackgroundTarget as error:
                return ActionResult(False, str(error), {
                    "error_code": str(error), "mode": "background",
                    "action_dispatched": False,
                })
            return ActionResult(True, "background UI Automation activation dispatched", data)
        if payload.get("mode", "foreground") != "foreground":
            return ActionResult(False, "unsupported click mode", {"action_dispatched": False})
        if set(payload) - {"x", "y", "button", "clicks", "mode"}:
            return ActionResult(False, "global click rejects targeted arguments", {
                "action_dispatched": False,
            })
        try:
            user32 = self._user32()
        except ValueError as error:
            return ActionResult(False, str(error))
        try:
            x = int(payload.get("x"))
            y = int(payload.get("y"))
            clicks = int(payload.get("clicks", 1))
        except (TypeError, ValueError):
            return ActionResult(False, "x, y and clicks must be integers")
        button = str(payload.get("button") or "left").lower()
        if button not in _MOUSE:
            return ActionResult(False, "button must be left, right or middle")
        if not 1 <= clicks <= 3:
            return ActionResult(False, "clicks must be between 1 and 3")
        if not user32.SetCursorPos(x, y):
            return ActionResult(False, "Windows rejected cursor positioning")
        down, up = _MOUSE[button]
        for _ in range(clicks):
            user32.mouse_event(down, 0, 0, 0, 0)
            user32.mouse_event(up, 0, 0, 0, 0)
            if clicks > 1:
                time.sleep(0.05)
        return ActionResult(True, "desktop click sent", {"x": x, "y": y, "button": button, "clicks": clicks})

    def computer_scroll(self, payload: dict[str, Any]) -> ActionResult:
        try:
            user32 = self._user32()
            amount = int(payload.get("amount"))
        except ValueError as error:
            return ActionResult(False, str(error))
        except (TypeError, ValueError):
            return ActionResult(False, "amount must be an integer")
        horizontal = bool(payload.get("horizontal", False))
        if amount == 0 or abs(amount) > 100:
            return ActionResult(False, "amount must be between -100 and 100 and non-zero")
        flag = _HWHEEL if horizontal else _WHEEL
        user32.mouse_event(flag, 0, 0, int(amount * 120), 0)
        return ActionResult(True, "desktop scroll sent", {"amount": amount, "horizontal": horizontal})

    def computer_type(self, payload: dict[str, Any]) -> ActionResult:
        """Targeted background text only; never route a missing target to user input.

        The legacy global SendInput path is intentionally not an implicit
        fallback: if the Owner switches to a browser, typing must not follow.
        """
        from .computer_background_input import (
            UnsupportedBackgroundTarget,
            type_to_background_edit,
        )

        try:
            data = type_to_background_edit(payload)
        except UnsupportedBackgroundTarget as error:
            return ActionResult(False, str(error), {
                "error_code": str(error),
                "mode": "background",
                "action_dispatched": False,
            })
        return ActionResult(True, "background target text verified", data)

    def computer_hotkey(self, payload: dict[str, Any]) -> ActionResult:
        try:
            user32 = self._user32()
        except ValueError as error:
            return ActionResult(False, str(error))
        keys = payload.get("keys")
        if not isinstance(keys, list) or not 1 <= len(keys) <= 6:
            return ActionResult(False, "keys must contain 1..6 key names")
        normalized = [str(item or "").strip().lower() for item in keys]
        if any(key not in _VK for key in normalized):
            invalid = [key for key in normalized if key not in _VK]
            return ActionResult(False, "unsupported hotkey key(s): " + ", ".join(invalid))
        values = [_VK[key] for key in normalized]
        for vk in values:
            user32.keybd_event(vk, 0, 0, 0)
        for vk in reversed(values):
            user32.keybd_event(vk, 0, _KEYEVENTF_KEYUP, 0)
        return ActionResult(True, "desktop hotkey sent", {"keys": normalized})
