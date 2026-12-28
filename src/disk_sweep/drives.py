"""Drive discovery, path filtering, Windows Known Folders, and per-drive Recycle Bin helpers."""

from __future__ import annotations

import ctypes
import os
import uuid
from ctypes import wintypes
from pathlib import Path
from typing import Iterable

import psutil

from .models import DriveInfo, DriveKind

_DRIVE_REMOVABLE = 2
_DRIVE_FIXED = 3
_DRIVE_REMOTE = 4
_DRIVE_CDROM = 5
_DRIVE_RAMDISK = 6

_SHERB_NOCONFIRMATION = 0x00000001
_SHERB_NOPROGRESSUI = 0x00000002
_SHERB_NOSOUND = 0x00000004
_SHERB_SILENT_FLAGS = _SHERB_NOCONFIRMATION | _SHERB_NOPROGRESSUI | _SHERB_NOSOUND

_KNOWN_FOLDER_IDS: dict[str, str] = {
    "Downloads": "{374DE290-123F-4565-9164-39C4925E467B}",
    "Documents": "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}",
    "Desktop": "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}",
    "Pictures": "{33E28130-4E1E-4676-835A-98395C3BC3BB}",
    "Videos": "{18989B1D-99B5-455B-841C-AB7C74E4DDFC}",
    "Music": "{4BD8D571-6D19-48D3-BE97-422220080E43}",
    "SavedGames": "{4C5C32FF-BB9D-43B0-B5B4-2D72E54EAAA4}",
}

_FALLBACK_SUBFOLDERS: dict[str, str] = {
    "Downloads": "Downloads",
    "Documents": "Documents",
    "Desktop": "Desktop",
    "Pictures": "Pictures",
    "Videos": "Videos",
    "Music": "Music",
    "SavedGames": "Saved Games",
}


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_uuid_str(cls, raw_uuid: str) -> _GUID:
        return cls.from_buffer_copy(uuid.UUID(raw_uuid).bytes_le)


class _SHQUERYRBINFO(ctypes.Structure):
    # On Win64 natural 8-byte alignment gives sizeof == 24 (required by SHQueryRecycleBinW).
    # On Win32 packing is 1 byte (sizeof == 20).
    if ctypes.sizeof(ctypes.c_void_p) == 4:
        _pack_ = 1
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("i64Size", ctypes.c_int64),
        ("i64NumItems", ctypes.c_int64),
    ]


def normalize_drive(raw: str) -> str:
    """Normalize drive spec ('c', 'C:', 'C:\\', 'C:/foo') to uppercase 'C:' or ''."""
    if not raw:
        return ""
    trimmed = str(raw).strip()
    if not trimmed:
        return ""
    if trimmed.lower().startswith("\\\\?\\unc\\"):
        return ""
    if trimmed.startswith("\\\\?\\") or trimmed.startswith("\\\\.\\"):
        trimmed = trimmed[4:]
    if len(trimmed) == 1 and trimmed.isalpha():
        return f"{trimmed.upper()}:"
    drive, _ = os.path.splitdrive(trimmed)
    drive = drive.rstrip("\\/").upper()
    if len(drive) == 2 and drive[0].isalpha() and drive[1] == ":":
        return drive
    return ""


def extract_drive_letter(raw_path: str) -> str:
    """Extract uppercase drive letter ('C:') from a path after expanding env vars."""
    if not raw_path:
        return ""
    expanded = os.path.expandvars(str(raw_path).strip())
    return normalize_drive(expanded)


def normalize_drive_set(drives: Iterable[str] | None) -> set[str] | None:
    """Return None if drives is None; otherwise normalized uppercase set (preserving empty set)."""
    if drives is None:
        return None
    out: set[str] = set()
    for d in drives:
        norm = normalize_drive(d)
        if norm:
            out.add(norm)
    return out


def is_path_on_allowed_drives(raw_path: str, allowed_drives: Iterable[str] | None) -> bool:
    """Check whether raw_path resides on one of allowed_drives (None allows all)."""
    norm_set = normalize_drive_set(allowed_drives)
    if norm_set is None:
        return True
    if not norm_set:
        return False
    return extract_drive_letter(raw_path) in norm_set


def get_system_drive() -> str:
    """Return uppercase system drive letter, e.g. 'C:'."""
    sys_root = os.environ.get("SystemRoot") or r"C:\Windows"
    return extract_drive_letter(sys_root) or "C:"


def get_logical_drives_bitmask() -> int:
    """Return Windows logical drive bitmask (0 on non-Windows)."""
    if os.name != "nt":
        return 0
    try:
        fn = ctypes.windll.kernel32.GetLogicalDrives
        fn.restype = wintypes.DWORD
        return int(fn())
    except Exception:
        return 0


def _get_win_drive_type(root_path: str) -> int:
    try:
        fn = ctypes.windll.kernel32.GetDriveTypeW
        fn.argtypes = [ctypes.c_wchar_p]
        fn.restype = wintypes.UINT
        return int(fn(root_path))
    except Exception:
        return 0


def _get_win_volume_info(root_path: str) -> tuple[str, str]:
    vol_name = ctypes.create_unicode_buffer(261)
    fs_name = ctypes.create_unicode_buffer(261)
    try:
        fn = ctypes.windll.kernel32.GetVolumeInformationW
        fn.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_wchar_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(wintypes.DWORD),
            ctypes.c_wchar_p,
            wintypes.DWORD,
        ]
        fn.restype = wintypes.BOOL
        ok = fn(root_path, vol_name, len(vol_name), None, None, None, fs_name, len(fs_name))
        if ok:
            return vol_name.value.strip(), fs_name.value.strip()
    except Exception:
        pass
    return "", ""


def _get_win_disk_free_space(root_path: str) -> tuple[int, int, int] | None:
    try:
        free_avail = ctypes.c_uint64(0)
        total = ctypes.c_uint64(0)
        total_free = ctypes.c_uint64(0)
        fn = ctypes.windll.kernel32.GetDiskFreeSpaceExW
        fn.argtypes = [
            ctypes.c_wchar_p,
            ctypes.POINTER(ctypes.c_uint64),
            ctypes.POINTER(ctypes.c_uint64),
            ctypes.POINTER(ctypes.c_uint64),
        ]
        fn.restype = wintypes.BOOL
        ok = fn(root_path, ctypes.byref(free_avail), ctypes.byref(total), ctypes.byref(total_free))
        if ok and total.value > 0:
            used = max(0, int(total.value) - int(total_free.value))
            return int(total.value), used, int(free_avail.value)
    except Exception:
        pass
    return None


def query_recycle_bin(root_path: str) -> tuple[int, int]:
    """Query Windows Recycle Bin size (bytes) and item count for a single drive root."""
    if os.name != "nt":
        return 0, 0
    letter = normalize_drive(root_path)
    if not letter:
        return 0, 0
    drive_root = f"{letter}\\"
    info = _SHQUERYRBINFO()
    info.cbSize = ctypes.sizeof(_SHQUERYRBINFO)
    try:
        fn = ctypes.windll.shell32.SHQueryRecycleBinW
        fn.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(_SHQUERYRBINFO)]
        fn.restype = ctypes.c_long
        hr = int(fn(drive_root, ctypes.byref(info)))
        if hr == 0:
            return max(0, int(info.i64Size)), max(0, int(info.i64NumItems))
    except Exception:
        pass
    return 0, 0


def empty_recycle_bin_for_drives(drives: Iterable[str]) -> tuple[int, int, list[str]]:
    """Empty Windows Recycle Bin strictly for the specified drives.

    Returns (total_freed_bytes, emptied_drives_count, errors).
    """
    if os.name != "nt":
        return 0, 0, []

    total_freed = 0
    emptied_count = 0
    errors: list[str] = []
    seen: set[str] = set()

    try:
        empty_fn = ctypes.windll.shell32.SHEmptyRecycleBinW
        empty_fn.argtypes = [wintypes.HWND, ctypes.c_wchar_p, wintypes.DWORD]
        empty_fn.restype = ctypes.c_long
    except Exception as exc:
        return 0, 0, [f"SHEmptyRecycleBinW недоступен: {exc}"]

    for raw in drives:
        letter = normalize_drive(raw)
        if not letter or letter in seen:
            continue
        seen.add(letter)
        root = f"{letter}\\"
        size_b, count = query_recycle_bin(root)
        # Skip already-empty drives: SHEmptyRecycleBinW returns E_UNEXPECTED on empty bins.
        if size_b == 0 and count == 0:
            continue
        try:
            hr = int(empty_fn(None, root, _SHERB_SILENT_FLAGS))
            if hr == 0:
                total_freed += size_b
                emptied_count += 1
            else:
                errors.append(f"{letter}: код ошибки 0x{hr & 0xFFFFFFFF:08X}")
        except Exception as exc:
            errors.append(f"{letter}: {exc}")

    return total_freed, emptied_count, errors


def get_known_user_folders() -> dict[str, str]:
    """Resolve actual Windows Known Folders (handles relocated Downloads, Documents, etc.)."""
    result: dict[str, str] = {}
    home = Path(os.environ.get("USERPROFILE") or str(Path.home()))

    if os.name == "nt":
        try:
            shell32 = ctypes.windll.shell32
            ole32 = ctypes.windll.ole32
            shell32.SHGetKnownFolderPath.argtypes = [
                ctypes.POINTER(_GUID),
                wintypes.DWORD,
                wintypes.HANDLE,
                ctypes.POINTER(ctypes.c_void_p),
            ]
            shell32.SHGetKnownFolderPath.restype = ctypes.c_long
            ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
            ole32.CoTaskMemFree.restype = None

            for key, guid_str in _KNOWN_FOLDER_IDS.items():
                fid = _GUID.from_uuid_str(guid_str)
                ptr = ctypes.c_void_p()
                hr = int(shell32.SHGetKnownFolderPath(ctypes.byref(fid), 0, None, ctypes.byref(ptr)))
                try:
                    if hr == 0 and ptr.value:
                        folder_path = ctypes.wstring_at(ptr.value)
                        if folder_path:
                            result[key] = os.path.normpath(folder_path)
                finally:
                    if ptr.value:
                        ole32.CoTaskMemFree(ptr)
        except Exception:
            pass

    for key, sub in _FALLBACK_SUBFOLDERS.items():
        if key not in result:
            candidate = home / sub
            result[key] = os.path.normpath(str(candidate))
    return result


def list_drives(include_recycle_bin: bool = False) -> list[DriveInfo]:
    """Discover available drives (skips CD-ROM and inaccessible/empty card readers)."""
    drives: list[DriveInfo] = []
    sys_drive = get_system_drive()

    if os.name == "nt":
        mask = get_logical_drives_bitmask()
        for bit in range(26):
            if not (mask & (1 << bit)):
                continue
            letter = f"{chr(ord('A') + bit)}:"
            root = f"{letter}\\"
            dtype = _get_win_drive_type(root)
            if dtype in (0, 1, _DRIVE_CDROM):
                continue

            if dtype == _DRIVE_FIXED:
                kind = DriveKind.FIXED
            elif dtype == _DRIVE_REMOVABLE:
                kind = DriveKind.REMOVABLE
            elif dtype == _DRIVE_REMOTE:
                kind = DriveKind.REMOTE
            elif dtype == _DRIVE_RAMDISK:
                kind = DriveKind.RAMDISK
            else:
                kind = DriveKind.UNKNOWN

            total = used = free = 0
            label = ""
            fstype = ""

            if kind == DriveKind.REMOTE:
                space = _get_win_disk_free_space(root)
                if space is None:
                    continue
                total, used, free = space
                fstype = "SMB/Network"
            else:
                try:
                    usage = psutil.disk_usage(root)
                    total = int(usage.total)
                    used = int(usage.used)
                    free = int(usage.free)
                except OSError:
                    continue
                if total <= 0:
                    continue
                label, fstype = _get_win_volume_info(root)

            rb_bytes = 0
            rb_items = 0
            if include_recycle_bin and kind in (DriveKind.FIXED, DriveKind.REMOVABLE):
                rb_bytes, rb_items = query_recycle_bin(root)

            drives.append(
                DriveInfo(
                    letter=letter,
                    root_path=root,
                    label=label,
                    fstype=fstype,
                    kind=kind,
                    is_system=(letter == sys_drive),
                    total_bytes=total,
                    used_bytes=used,
                    free_bytes=free,
                    recycle_bin_bytes=rb_bytes,
                    recycle_bin_items=rb_items,
                )
            )
    else:
        for p in psutil.disk_partitions(all=False):
            if "cdrom" in p.opts.lower() or not p.fstype:
                continue
            try:
                usage = psutil.disk_usage(p.mountpoint)
            except OSError:
                continue
            letter = normalize_drive(p.device) or p.mountpoint
            drives.append(
                DriveInfo(
                    letter=letter,
                    root_path=p.mountpoint,
                    label="",
                    fstype=p.fstype,
                    kind=DriveKind.FIXED,
                    is_system=(p.mountpoint == "/" or letter == sys_drive),
                    total_bytes=int(usage.total),
                    used_bytes=int(usage.used),
                    free_bytes=int(usage.free),
                )
            )

    drives.sort(key=lambda d: (0 if d.is_system else 1, d.letter))
    return drives
