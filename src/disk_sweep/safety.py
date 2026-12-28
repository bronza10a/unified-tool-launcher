"""Central security boundary for DiskSweep.

Evaluation order (non-overridable):
Hard Blocklist -> Whitelist -> Reparse Point Guard -> Allowed / RequiresElevation.
"""

from __future__ import annotations

import ctypes
import fnmatch
import os
import re
from pathlib import Path
from typing import Iterable

from .drives import get_known_user_folders
from .models import RiskLevel, SafetyCheckResult, SafetyVerdict, WhitelistConfig

_FILE_ATTRIBUTE_REPARSE_POINT = 0x0400
_INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF

_PROTECTED_DRIVE_ROOT_DIRS = {
    "$recycle.bin",
    "recycler",
    "recycled",
    "system volume information",
    "recovery",
    "windowsapps",
    "wpsystem",
    "wudownloadcache",
    "config.msi",
    "$windows.~bt",
    "$windows.~ws",
    "$sysreset",
    "$winreagent",
    "boot",
    "efi",
    "msocache",
    ".disksweep_quarantine",
}
_FOUND_DIR_RE = re.compile(r"^found\.\d{3,}$", re.IGNORECASE)

_BLOCKED_ROOT_FILES = {
    "pagefile.sys",
    "hiberfil.sys",
    "swapfile.sys",
    "bootmgr",
    "bootnxt",
    "ntldr",
}
_BLOCKED_SYSTEM_FILES = {
    "ntuser.dat",
    "usrclass.dat",
    "desktop.ini",
    "bootmgr",
    "bootnxt",
    "ntldr",
    "sam",
    "security",
    "software",
    "system",
}
_BLOCKED_SYSTEM_PREFIXES = ("ntuser.dat.log", "usrclass.dat.log")
_BLOCKED_SYSTEM_EXTENSIONS = {".sys", ".efi", ".bcd"}


def normalize_path(raw_path: str) -> str:
    if not raw_path or not str(raw_path).strip():
        raise ValueError("Path cannot be empty.")
    if "\0" in raw_path:
        raise ValueError("Path contains null character.")

    trimmed = str(raw_path).strip()
    if trimmed.lower().startswith("\\\\?\\unc\\"):
        trimmed = "\\\\" + trimmed[8:]
    elif trimmed.startswith("\\\\?\\"):
        trimmed = trimmed[4:]
    elif trimmed.startswith("\\\\.\\"):
        trimmed = trimmed[4:]

    expanded = os.path.expandvars(trimmed)
    full = os.path.abspath(expanded)
    drive, tail = os.path.splitdrive(full)
    if tail in ("\\", "/"):
        return f"{drive}\\" if drive else full
    return full.rstrip("\\/")


def _normalize_safe(raw_path: str | None) -> str:
    if not raw_path:
        return ""
    try:
        return normalize_path(raw_path)
    except Exception:
        return ""


def is_drive_root(normalized_path: str) -> bool:
    drive, tail = os.path.splitdrive(normalized_path)
    return bool(drive) and tail in ("", "\\", "/")


def is_same_or_subpath(path: str, prefix: str) -> bool:
    if not path or not prefix:
        return False
    p = path.replace("/", "\\").lower().rstrip("\\")
    pref = prefix.replace("/", "\\").lower().rstrip("\\")
    if p == pref:
        return True
    return p.startswith(pref + "\\")


def _get_win_file_attributes(path: str) -> int:
    if os.name != "nt":
        return 0
    try:
        fn = ctypes.windll.kernel32.GetFileAttributesW
        fn.argtypes = [ctypes.c_wchar_p]
        fn.restype = ctypes.c_uint32
        return int(fn(str(path)))
    except Exception:
        return _INVALID_FILE_ATTRIBUTES


def is_reparse_point(path: str) -> bool:
    if os.name != "nt":
        return os.path.islink(path)
    attrs = _get_win_file_attributes(path)
    if attrs == _INVALID_FILE_ATTRIBUTES:
        return False
    return bool(attrs & _FILE_ATTRIBUTE_REPARSE_POINT)


def _compile_glob(pattern: str) -> re.Pattern[str]:
    regex = fnmatch.translate(os.path.expandvars(pattern.strip()))
    return re.compile(regex, re.IGNORECASE)


class SafetyGuard:
    def __init__(
        self,
        data_root_path: str | Path,
        whitelist: WhitelistConfig | None = None,
        additional_blocked_prefixes: Iterable[str] | None = None,
    ) -> None:
        win_root = _normalize_safe(os.environ.get("SystemRoot") or r"C:\Windows") or r"C:\Windows"
        self._windows_root = win_root
        self._elevated_subpaths: list[str] = [
            _normalize_safe(os.path.join(win_root, "Temp")),
            _normalize_safe(os.path.join(win_root, "SoftwareDistribution", "Download")),
        ]
        self._blocked_prefixes: list[str] = []
        self._blocked_exact: list[str] = []
        self._exact_whitelist: set[str] = set()
        self._prefix_whitelist: list[str] = []
        self._glob_whitelist: list[re.Pattern[str]] = []

        self._init_default_blocklist(str(data_root_path))
        if additional_blocked_prefixes:
            for item in additional_blocked_prefixes:
                norm = _normalize_safe(item)
                if norm and norm not in self._blocked_prefixes:
                    self._blocked_prefixes.append(norm)

        if whitelist is not None:
            self.update_whitelist(whitelist)

    def _init_default_blocklist(self, data_root_path: str) -> None:
        norm_data = _normalize_safe(data_root_path)
        if norm_data:
            self._blocked_prefixes.append(norm_data)

        win_critical = (
            "System32",
            "SysWOW64",
            "WinSxS",
            "Boot",
            "Fonts",
            "servicing",
            "Installer",
            "SystemApps",
            "SystemResources",
        )
        for sub in win_critical:
            norm = _normalize_safe(os.path.join(self._windows_root, sub))
            if norm:
                self._blocked_prefixes.append(norm)

        sys_drive = os.path.splitdrive(self._windows_root)[0] or "C:"
        sys_root = sys_drive + "\\"
        for raw in (
            os.environ.get("ProgramFiles"),
            os.environ.get("ProgramFiles(x86)"),
            os.path.join(sys_root, "Program Files"),
            os.path.join(sys_root, "Program Files (x86)"),
            os.path.join(os.environ.get("ProgramData") or os.path.join(sys_root, "ProgramData"), "Microsoft", "Windows"),
            os.path.join(sys_root, "System Volume Information"),
            os.path.join(sys_root, "$Recycle.Bin"),
            os.path.join(sys_root, "Recovery"),
            os.path.join(sys_root, "Boot"),
            os.path.join(sys_root, "PerfLogs"),
        ):
            norm = _normalize_safe(raw)
            if norm:
                self._blocked_prefixes.append(norm)

        users_root = _normalize_safe(os.path.join(sys_root, "Users"))
        if users_root:
            self._blocked_exact.append(users_root)

        profile = _normalize_safe(os.environ.get("USERPROFILE") or str(Path.home()))
        if profile:
            self._blocked_exact.append(profile)
            for sub in (
                "Desktop",
                "Documents",
                "Pictures",
                "Videos",
                "Music",
                "Favorites",
                "Contacts",
                "Saved Games",
                "Downloads",
                "AppData",
                os.path.join("AppData", "Local"),
                os.path.join("AppData", "Roaming"),
                os.path.join("AppData", "LocalLow"),
            ):
                norm = _normalize_safe(os.path.join(profile, sub))
                if norm:
                    self._blocked_exact.append(norm)

        # Also protect relocated Windows Known Folders (e.g. D:\Downloads, D:\Documents)
        for kf_path in get_known_user_folders().values():
            norm = _normalize_safe(kf_path)
            if norm:
                self._blocked_exact.append(norm)

        # Deduplicate while keeping order
        self._blocked_prefixes = list(dict.fromkeys(self._blocked_prefixes))
        self._blocked_exact = list(dict.fromkeys(self._blocked_exact))

    def register_quarantine_root(self, path: str) -> None:
        norm = _normalize_safe(path)
        if norm and norm not in self._blocked_prefixes:
            self._blocked_prefixes.append(norm)

    def _is_protected_drive_root_dir(self, normalized: str) -> str:
        drive, tail = os.path.splitdrive(normalized)
        if not drive or not tail:
            return ""
        stripped = tail.replace("/", "\\").lstrip("\\")
        if not stripped:
            return ""
        first_seg = stripped.split("\\", 1)[0].lower()
        if first_seg in _PROTECTED_DRIVE_ROOT_DIRS or _FOUND_DIR_RE.match(first_seg):
            return first_seg
        return ""

    def should_skip_scan_dir(self, dir_path: str, include_elevated: bool = False) -> bool:
        """Fast guard to avoid descending into protected/whitelisted system folders on any drive."""
        norm = _normalize_safe(dir_path)
        if not norm:
            return True

        if self._is_protected_drive_root_dir(norm):
            return True

        for pref in self._blocked_prefixes:
            if is_same_or_subpath(norm, pref):
                return True

        if any(is_same_or_subpath(norm, pref) for pref in self._prefix_whitelist):
            return True

        if is_same_or_subpath(norm, self._windows_root):
            if not include_elevated:
                return True
            # When elevated rules are enabled, only walk along ancestors/subtrees of allowed elevated paths.
            allowed = any(
                is_same_or_subpath(norm, sub) or is_same_or_subpath(sub, norm)
                for sub in self._elevated_subpaths
                if sub
            )
            if not allowed:
                return True

        return False

    def update_whitelist(self, whitelist: WhitelistConfig) -> None:
        self._exact_whitelist = {
            norm.lower()
            for p in whitelist.exact_paths
            if (norm := _normalize_safe(p))
        }
        self._prefix_whitelist = [
            norm
            for p in whitelist.directory_prefixes
            if (norm := _normalize_safe(p))
        ]
        self._glob_whitelist = [
            _compile_glob(pat)
            for pat in whitelist.glob_patterns
            if pat and pat.strip()
        ]

    def _is_whitelisted(self, normalized: str) -> bool:
        low = normalized.lower()
        if low in self._exact_whitelist:
            return True
        if any(is_same_or_subpath(normalized, pref) for pref in self._prefix_whitelist):
            return True
        name = os.path.basename(normalized)
        for rx in self._glob_whitelist:
            if rx.match(normalized) or rx.match(name):
                return True
        return False

    def has_reparse_point_in_chain(self, normalized: str) -> tuple[bool, str]:
        if is_reparse_point(normalized):
            return True, normalized
        cur = os.path.dirname(normalized)
        while cur and not is_drive_root(cur):
            if is_reparse_point(cur):
                return True, cur
            parent = os.path.dirname(cur)
            if parent == cur:
                break
            cur = parent
        return False, ""

    def evaluate(
        self,
        raw_path: str,
        allow_elevated_system_subpaths: bool = False,
        check_reparse: bool = True,
    ) -> SafetyCheckResult:
        try:
            norm = normalize_path(raw_path)
        except Exception as exc:
            return SafetyCheckResult(
                SafetyVerdict.BLOCKED_INVALID_PATH,
                RiskLevel.LOCKED_RESTRICTED,
                str(raw_path or ""),
                f"Некорректный путь: {exc}",
            )

        # 1. Hard blocklist (non-overridable)
        if is_drive_root(norm):
            return SafetyCheckResult(
                SafetyVerdict.BLOCKED_HARD_BLOCKLIST,
                RiskLevel.LOCKED_RESTRICTED,
                norm,
                "Корень диска защищён жёстким блоклистом.",
            )

        protected_seg = self._is_protected_drive_root_dir(norm)
        if protected_seg:
            return SafetyCheckResult(
                SafetyVerdict.BLOCKED_HARD_BLOCKLIST,
                RiskLevel.LOCKED_RESTRICTED,
                norm,
                f"Служебная папка диска защищена жёстким блоклистом: {protected_seg}",
            )

        low = norm.lower()
        for exact in self._blocked_exact:
            if low == exact.lower():
                return SafetyCheckResult(
                    SafetyVerdict.BLOCKED_HARD_BLOCKLIST,
                    RiskLevel.LOCKED_RESTRICTED,
                    norm,
                    "Системный или личный корневой каталог защищён.",
                )

        file_name = os.path.basename(norm).lower()
        parent = os.path.dirname(norm)
        if is_drive_root(parent) and file_name in _BLOCKED_ROOT_FILES:
            return SafetyCheckResult(
                SafetyVerdict.BLOCKED_HARD_BLOCKLIST,
                RiskLevel.LOCKED_RESTRICTED,
                norm,
                f"Системный файл в корне диска защищён: {file_name}",
            )
        if file_name in _BLOCKED_SYSTEM_FILES or any(file_name.startswith(p) for p in _BLOCKED_SYSTEM_PREFIXES):
            return SafetyCheckResult(
                SafetyVerdict.BLOCKED_HARD_BLOCKLIST,
                RiskLevel.LOCKED_RESTRICTED,
                norm,
                f"Критический системный файл защищён: {file_name}",
            )
        _, ext = os.path.splitext(file_name)
        if ext in _BLOCKED_SYSTEM_EXTENSIONS:
            return SafetyCheckResult(
                SafetyVerdict.BLOCKED_HARD_BLOCKLIST,
                RiskLevel.LOCKED_RESTRICTED,
                norm,
                f"Системное расширение {ext} защищено.",
            )

        for pref in self._blocked_prefixes:
            if is_same_or_subpath(norm, pref):
                return SafetyCheckResult(
                    SafetyVerdict.BLOCKED_HARD_BLOCKLIST,
                    RiskLevel.LOCKED_RESTRICTED,
                    norm,
                    f"Путь находится в защищённой области: {pref}",
                )

        # Windows root check (only allow explicit elevated subpaths)
        is_elevated_sub = any(is_same_or_subpath(norm, sub) for sub in self._elevated_subpaths)
        if is_same_or_subpath(norm, self._windows_root) and not is_elevated_sub:
            return SafetyCheckResult(
                SafetyVerdict.BLOCKED_HARD_BLOCKLIST,
                RiskLevel.LOCKED_RESTRICTED,
                norm,
                "Каталог Windows защищён жёстким блоклистом.",
            )

        # 2. Whitelist
        if self._is_whitelisted(norm):
            return SafetyCheckResult(
                SafetyVerdict.BLOCKED_WHITELIST,
                RiskLevel.LOCKED_RESTRICTED,
                norm,
                "Защищено пользовательским белым списком (Whitelist).",
            )

        # 3. Reparse Point Guard
        if check_reparse:
            has_rp, rp_path = self.has_reparse_point_in_chain(norm)
            if has_rp:
                return SafetyCheckResult(
                    SafetyVerdict.BLOCKED_REPARSE_POINT,
                    RiskLevel.LOCKED_RESTRICTED,
                    norm,
                    f"Обнаружен symlink / junction (reparse point): {rp_path}",
                )

        # 4. Elevated Windows subpaths
        if is_elevated_sub:
            if allow_elevated_system_subpaths:
                return SafetyCheckResult(
                    SafetyVerdict.REQUIRES_ELEVATION,
                    RiskLevel.REVIEW,
                    norm,
                    "Системный путь Windows (требуются права UAC).",
                )
            return SafetyCheckResult(
                SafetyVerdict.BLOCKED_HARD_BLOCKLIST,
                RiskLevel.LOCKED_RESTRICTED,
                norm,
                "Системный путь Windows отключён (включите системные правила UAC).",
            )

        return SafetyCheckResult(
            SafetyVerdict.ALLOWED,
            RiskLevel.SAFE,
            norm,
            "",
        )

    def validate_rule_target_path(self, raw_path: str, allow_elevated: bool = False) -> tuple[bool, str]:
        check = self.evaluate(raw_path, allow_elevated_system_subpaths=allow_elevated, check_reparse=False)
        if check.is_blocked:
            return False, check.reason
        return True, check.normalized_path
