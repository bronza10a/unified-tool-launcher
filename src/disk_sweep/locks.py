"""File lock detector using fast Win32 exclusive open + Restart Manager API."""

from __future__ import annotations

import ctypes
import os
import uuid
from dataclasses import dataclass, field

from .models import FileLockInfo

_ERROR_SHARING_VIOLATION = 32
_ERROR_LOCK_VIOLATION = 33
_ERROR_ACCESS_DENIED = 5
_ERROR_MORE_DATA = 234
_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_OPEN_EXISTING = 3
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


@dataclass
class LockCheckResult:
    is_locked: bool = False
    access_denied: bool = False
    processes: list[FileLockInfo] = field(default_factory=list)
    summary: str = ""


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]


class _RM_UNIQUE_PROCESS(ctypes.Structure):
    _fields_ = [("dwProcessId", ctypes.c_int32), ("ProcessStartTime", _FILETIME)]


class _RM_PROCESS_INFO(ctypes.Structure):
    _fields_ = [
        ("Process", _RM_UNIQUE_PROCESS),
        ("strAppName", ctypes.c_wchar * 256),
        ("strServiceShortName", ctypes.c_wchar * 64),
        ("ApplicationType", ctypes.c_int32),
        ("AppStatus", ctypes.c_uint32),
        ("TSSessionId", ctypes.c_uint32),
        ("bRestartable", ctypes.c_int32),
    ]


def get_locking_processes_restart_manager(file_path: str) -> list[FileLockInfo]:
    if os.name != "nt":
        return []
    results: list[FileLockInfo] = []
    session = ctypes.c_uint32(0)
    try:
        rm = ctypes.WinDLL("rstrtmgr", use_last_error=True)
        key = uuid.uuid4().hex
        if rm.RmStartSession(ctypes.byref(session), 0, ctypes.c_wchar_p(key)) != 0:
            return results

        resources = (ctypes.c_wchar_p * 1)(file_path)
        if rm.RmRegisterResources(session, 1, resources, 0, None, 0, None) != 0:
            return results

        needed = ctypes.c_uint32(0)
        count = ctypes.c_uint32(0)
        reasons = ctypes.c_uint32(0)
        rc = rm.RmGetList(session, ctypes.byref(needed), ctypes.byref(count), None, ctypes.byref(reasons))
        if rc == _ERROR_MORE_DATA and needed.value > 0:
            buf = (_RM_PROCESS_INFO * needed.value)()
            count.value = needed.value
            rc = rm.RmGetList(session, ctypes.byref(needed), ctypes.byref(count), buf, ctypes.byref(reasons))
            if rc == 0:
                for i in range(count.value):
                    info = buf[i]
                    pid = int(info.Process.dwProcessId)
                    name = (info.strAppName or "").strip() or f"PID {pid}"
                    results.append(FileLockInfo(process_id=pid, process_name=name, app_type=str(info.ApplicationType)))
    except Exception:
        return results
    finally:
        if session.value:
            try:
                ctypes.WinDLL("rstrtmgr").RmEndSession(session)
            except Exception:
                pass
    return results


class LocksInspector:
    """Checks if a file is locked by another process or inaccessible."""

    def inspect_file(self, file_path: str) -> LockCheckResult:
        if not file_path or not os.path.isfile(file_path):
            return LockCheckResult()

        if os.name == "nt":
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateFileW.restype = ctypes.c_void_p
            k32.CreateFileW.argtypes = [
                ctypes.c_wchar_p,
                ctypes.c_uint32,
                ctypes.c_uint32,
                ctypes.c_void_p,
                ctypes.c_uint32,
                ctypes.c_uint32,
                ctypes.c_void_p,
            ]
            handle = k32.CreateFileW(
                file_path,
                _GENERIC_READ | _GENERIC_WRITE,
                0,  # FILE_SHARE_NONE
                None,
                _OPEN_EXISTING,
                0,
                None,
            )
            if handle != _INVALID_HANDLE_VALUE and handle is not None:
                k32.CloseHandle(ctypes.c_void_p(handle))
                return LockCheckResult()

            err = ctypes.get_last_error()
            if err == _ERROR_ACCESS_DENIED:
                return LockCheckResult(is_locked=True, access_denied=True, summary="Нет прав доступа (Access Denied).")
            if err in (_ERROR_SHARING_VIOLATION, _ERROR_LOCK_VIOLATION):
                procs = get_locking_processes_restart_manager(file_path)
                if procs:
                    summary = "Занят процессами: " + ", ".join(str(p) for p in procs)
                else:
                    summary = "Файл используется другим процессом."
                return LockCheckResult(is_locked=True, processes=procs, summary=summary)
            return LockCheckResult(is_locked=True, summary=f"Ошибка доступа (код {err}).")

        # Fallback non-Windows
        try:
            with open(file_path, "r+b"):
                return LockCheckResult()
        except PermissionError:
            return LockCheckResult(is_locked=True, access_denied=True, summary="Нет прав доступа.")
        except OSError as exc:
            return LockCheckResult(is_locked=True, summary=str(exc))
