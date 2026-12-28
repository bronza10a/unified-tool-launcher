"""Data models and enums for DiskSweep."""

from __future__ import annotations

import os
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any

_SIZE_UNITS = ("Б", "КБ", "МБ", "ГБ", "ТБ")


def format_bytes(size_bytes: int | float) -> str:
    val = max(0.0, float(size_bytes))
    unit = 0
    while val >= 1024.0 and unit < len(_SIZE_UNITS) - 1:
        val /= 1024.0
        unit += 1
    if unit == 0:
        return f"{int(val)} {_SIZE_UNITS[0]}"
    return f"{val:.2f}".rstrip("0").rstrip(".") + f" {_SIZE_UNITS[unit]}"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_iso_dt(value: str | None) -> datetime:
    if not value:
        return datetime.now(timezone.utc)
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return datetime.now(timezone.utc)


class RiskLevel(str, Enum):
    SAFE = "Safe"
    REVIEW = "Review"
    LOCKED_RESTRICTED = "LockedRestricted"


class SafetyVerdict(str, Enum):
    ALLOWED = "Allowed"
    BLOCKED_HARD_BLOCKLIST = "BlockedHardBlocklist"
    BLOCKED_WHITELIST = "BlockedWhitelist"
    BLOCKED_REPARSE_POINT = "BlockedReparsePoint"
    BLOCKED_INVALID_PATH = "BlockedInvalidPath"
    REQUIRES_ELEVATION = "RequiresElevation"


class CleanupActionMode(str, Enum):
    DRY_RUN = "DryRun"
    QUARANTINE = "Quarantine"
    RECYCLE_BIN = "RecycleBin"


class ScanProfileKind(str, Enum):
    QUICK_CLEAN = "QuickClean"
    DEEP_AUDIT = "DeepAudit"
    DUPLICATE_FINDER = "DuplicateFinder"
    DEV_ARTIFACTS = "DevArtifacts"
    CUSTOM = "Custom"


class DriveKind(str, Enum):
    FIXED = "Fixed"
    REMOVABLE = "Removable"
    REMOTE = "Remote"
    CDROM = "CdRom"
    RAMDISK = "RamDisk"
    UNKNOWN = "Unknown"


class DuplicateKeepStrategy(str, Enum):
    OLDEST = "Oldest"
    NON_SYSTEM_DRIVE = "NonSystemDrive"
    SYSTEM_DRIVE = "SystemDrive"
    NEWEST = "Newest"


@dataclass
class DriveInfo:
    letter: str
    root_path: str
    label: str = ""
    fstype: str = ""
    kind: DriveKind = DriveKind.FIXED
    is_system: bool = False
    total_bytes: int = 0
    used_bytes: int = 0
    free_bytes: int = 0
    recycle_bin_bytes: int = 0
    recycle_bin_items: int = 0
    quarantine_bytes: int = 0

    @property
    def used_percent(self) -> float:
        if self.total_bytes <= 0:
            return 0.0
        return round(min(100.0, max(0.0, (self.used_bytes / self.total_bytes) * 100.0)), 1)

    @property
    def default_selected(self) -> bool:
        return self.kind == DriveKind.FIXED

    @property
    def kind_badge(self) -> str:
        if self.is_system:
            return "Система"
        if self.kind == DriveKind.FIXED:
            return "Локальный"
        if self.kind == DriveKind.REMOVABLE:
            return "USB / Съёмный"
        if self.kind == DriveKind.REMOTE:
            return "Сетевой"
        if self.kind == DriveKind.RAMDISK:
            return "RAM-диск"
        if self.kind == DriveKind.CDROM:
            return "Привод"
        return "Диск"


@dataclass(frozen=True)
class SafetyCheckResult:
    verdict: SafetyVerdict
    risk_level: RiskLevel
    normalized_path: str
    reason: str

    @property
    def is_allowed(self) -> bool:
        return self.verdict in (SafetyVerdict.ALLOWED, SafetyVerdict.REQUIRES_ELEVATION)

    @property
    def is_blocked(self) -> bool:
        return not self.is_allowed

    @property
    def needs_elevation(self) -> bool:
        return self.verdict == SafetyVerdict.REQUIRES_ELEVATION


@dataclass
class FileLockInfo:
    process_id: int
    process_name: str
    app_type: str = ""

    def __str__(self) -> str:
        return f"{self.process_name} (PID {self.process_id})" if self.process_id > 0 else self.process_name


@dataclass
class CleanupRule:
    id: str = field(default_factory=lambda: f"rule_{uuid.uuid4().hex[:8]}")
    name: str = ""
    category: str = "Общее"
    description: str = ""
    risk_description: str = ""
    recreation_cost: str = ""
    risk_level: RiskLevel = RiskLevel.SAFE
    requires_elevation: bool = False
    is_enabled: bool = True
    target_paths: list[str] = field(default_factory=list)
    include_patterns: list[str] = field(default_factory=lambda: ["*"])
    exclude_patterns: list[str] = field(default_factory=list)
    min_age_days: int = 0
    min_size_bytes: int = 0

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["risk_level"] = self.risk_level.value
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CleanupRule:
        raw_risk = str(data.get("risk_level") or RiskLevel.REVIEW.value)
        try:
            risk = RiskLevel(raw_risk)
        except ValueError:
            risk = RiskLevel.REVIEW
        return cls(
            id=str(data.get("id") or f"rule_{uuid.uuid4().hex[:8]}"),
            name=str(data.get("name") or "Правило"),
            category=str(data.get("category") or "Общее"),
            description=str(data.get("description") or ""),
            risk_description=str(data.get("risk_description") or ""),
            recreation_cost=str(data.get("recreation_cost") or ""),
            risk_level=risk,
            requires_elevation=bool(data.get("requires_elevation", False)),
            is_enabled=bool(data.get("is_enabled", True)),
            target_paths=[str(x) for x in (data.get("target_paths") or []) if str(x).strip()],
            include_patterns=[str(x) for x in (data.get("include_patterns") or ["*"]) if str(x).strip()] or ["*"],
            exclude_patterns=[str(x) for x in (data.get("exclude_patterns") or []) if str(x).strip()],
            min_age_days=max(0, int(data.get("min_age_days") or 0)),
            min_size_bytes=max(0, int(data.get("min_size_bytes") or 0)),
        )


@dataclass
class WhitelistConfig:
    exact_paths: list[str] = field(default_factory=list)
    directory_prefixes: list[str] = field(default_factory=list)
    glob_patterns: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> WhitelistConfig:
        return cls(
            exact_paths=[str(x) for x in (data.get("exact_paths") or []) if str(x).strip()],
            directory_prefixes=[str(x) for x in (data.get("directory_prefixes") or []) if str(x).strip()],
            glob_patterns=[str(x) for x in (data.get("glob_patterns") or []) if str(x).strip()],
        )


@dataclass
class DiskSweepSettings:
    default_cleanup_mode: CleanupActionMode = CleanupActionMode.QUARANTINE
    quarantine_max_age_days: int = 14
    quarantine_max_total_bytes: int = 5 * 1024 * 1024 * 1024
    min_duplicate_bytes: int = 5 * 1024 * 1024
    top_files_limit: int = 150
    last_scan_path: str = ""
    last_profile_id: str = "quick-clean"
    selected_drives: list[str] = field(default_factory=list)
    auto_purge_quarantine: bool = False
    scan_dev_artifacts: bool = True
    dev_artifact_min_age_days: int = 30
    dev_artifact_min_size_bytes: int = 20 * 1024 * 1024

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["default_cleanup_mode"] = self.default_cleanup_mode.value
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DiskSweepSettings:
        raw_mode = str(data.get("default_cleanup_mode") or CleanupActionMode.QUARANTINE.value)
        try:
            mode = CleanupActionMode(raw_mode)
        except ValueError:
            mode = CleanupActionMode.QUARANTINE

        def _safe_int(val: Any, default: int, min_val: int, max_val: int | None = None) -> int:
            try:
                parsed = int(val)
            except (TypeError, ValueError):
                parsed = default
            if parsed < min_val:
                parsed = min_val
            if max_val is not None and parsed > max_val:
                parsed = max_val
            return parsed

        raw_drives = data.get("selected_drives")
        selected_drives: list[str] = []
        if isinstance(raw_drives, list):
            seen: set[str] = set()
            for item in raw_drives:
                s = str(item or "").strip().rstrip("\\/").upper()
                if len(s) == 1 and s.isalpha():
                    s = f"{s}:"
                if len(s) == 2 and s[0].isalpha() and s[1] == ":" and s not in seen:
                    seen.add(s)
                    selected_drives.append(s)

        return cls(
            default_cleanup_mode=mode,
            quarantine_max_age_days=_safe_int(data.get("quarantine_max_age_days"), 14, 1, 3650),
            quarantine_max_total_bytes=_safe_int(
                data.get("quarantine_max_total_bytes"),
                5 * 1024 * 1024 * 1024,
                10 * 1024 * 1024,
            ),
            min_duplicate_bytes=_safe_int(data.get("min_duplicate_bytes"), 5 * 1024 * 1024, 1024),
            top_files_limit=_safe_int(data.get("top_files_limit"), 150, 20, 1000),
            last_scan_path=str(data.get("last_scan_path") or ""),
            last_profile_id=str(data.get("last_profile_id") or "quick-clean"),
            selected_drives=selected_drives,
            auto_purge_quarantine=bool(data.get("auto_purge_quarantine", False)),
            scan_dev_artifacts=bool(data.get("scan_dev_artifacts", True)),
            dev_artifact_min_age_days=_safe_int(data.get("dev_artifact_min_age_days"), 30, 0, 3650),
            dev_artifact_min_size_bytes=_safe_int(
                data.get("dev_artifact_min_size_bytes"),
                20 * 1024 * 1024,
                1024,
            ),
        )


@dataclass
class ScanProfile:
    id: str
    name: str
    description: str
    kind: ScanProfileKind = ScanProfileKind.QUICK_CLEAN
    use_rules: bool = True
    build_directory_tree: bool = True
    find_duplicates: bool = True
    min_duplicate_bytes: int = 5 * 1024 * 1024
    include_elevated_rules: bool = False
    custom_paths: list[str] = field(default_factory=list)
    find_dev_artifacts: bool = False
    dev_artifact_min_age_days: int = 30
    dev_artifact_min_size_bytes: int = 20 * 1024 * 1024


@dataclass
class ScanItem:
    path: str
    size_bytes: int = 0
    last_write_ts: float = 0.0
    last_access_ts: float = 0.0
    rule_id: str = ""
    category: str = "Общее"
    description: str = ""
    risk_description: str = ""
    recreation_cost: str = ""
    risk_level: RiskLevel = RiskLevel.REVIEW
    safety_verdict: SafetyVerdict = SafetyVerdict.ALLOWED
    status_reason: str = ""
    requires_elevation: bool = False
    is_locked: bool = False
    lock_details: str = ""
    is_selected: bool = False
    duplicate_group_id: str = ""
    sha256: str = ""
    is_directory: bool = False
    file_count: int = 1

    @property
    def drive_letter(self) -> str:
        return os.path.splitdrive(self.path)[0].upper()

    @property
    def file_name(self) -> str:
        return os.path.basename(self.path)

    @property
    def formatted_size(self) -> str:
        return format_bytes(self.size_bytes)

    @property
    def risk_badge(self) -> str:
        if self.risk_level == RiskLevel.SAFE:
            return "Safe"
        if self.risk_level == RiskLevel.REVIEW:
            return "Review"
        return "Locked / Restricted"


@dataclass
class DirectoryNode:
    path: str
    name: str
    own_size_bytes: int = 0
    total_size_bytes: int = 0
    file_count: int = 0
    subdirectory_count: int = 0
    is_skipped: bool = False
    skip_reason: str = ""
    share_percent: float = 0.0
    children: list[DirectoryNode] = field(default_factory=list)

    @property
    def formatted_size(self) -> str:
        return format_bytes(self.total_size_bytes)


@dataclass
class DuplicateGroup:
    group_id: str
    sha256: str
    file_size_bytes: int
    files: list[ScanItem] = field(default_factory=list)

    @property
    def wasted_bytes(self) -> int:
        return self.file_size_bytes * max(0, len(self.files) - 1)

    @property
    def formatted_file_size(self) -> str:
        return format_bytes(self.file_size_bytes)

    @property
    def formatted_wasted_size(self) -> str:
        return format_bytes(self.wasted_bytes)


@dataclass
class SkippedEntry:
    path: str
    reason: str
    category: str = "Access Denied"


@dataclass
class ScanProgress:
    phase: str = ""
    current_path: str = ""
    files_scanned: int = 0
    directories_scanned: int = 0
    bytes_scanned: int = 0
    skipped_count: int = 0
    files_per_second: float = 0.0
    percent: float = 0.0
    is_paused: bool = False


@dataclass
class ScanResult:
    profile_id: str = ""
    profile_name: str = ""
    roots: list[str] = field(default_factory=list)
    selected_drives: list[str] = field(default_factory=list)
    started_at: float = 0.0
    finished_at: float = 0.0
    was_cancelled: bool = False
    total_files_scanned: int = 0
    total_directories_scanned: int = 0
    total_bytes_scanned: int = 0
    findings: list[ScanItem] = field(default_factory=list)
    top_files: list[ScanItem] = field(default_factory=list)
    directory_tree: list[DirectoryNode] = field(default_factory=list)
    duplicate_groups: list[DuplicateGroup] = field(default_factory=list)
    dev_artifacts: list[ScanItem] = field(default_factory=list)
    skipped_entries: list[SkippedEntry] = field(default_factory=list)

    @property
    def duration_sec(self) -> float:
        return max(0.0, self.finished_at - self.started_at)

    @property
    def reclaimable_bytes(self) -> int:
        return sum(f.size_bytes for f in self.findings if f.risk_level != RiskLevel.LOCKED_RESTRICTED)

    def reclaimable_by_drive(self, only_selected: bool = False) -> dict[str, int]:
        totals: dict[str, int] = {}
        for f in self.findings:
            if f.risk_level == RiskLevel.LOCKED_RESTRICTED:
                continue
            if only_selected and not f.is_selected:
                continue
            drv = f.drive_letter
            if drv:
                totals[drv] = totals.get(drv, 0) + f.size_bytes
        return totals


@dataclass
class QuarantineEntry:
    id: str
    original_path: str
    quarantine_path: str
    size_bytes: int
    sha256: str
    rule_id: str
    status: str = "quarantined"
    timestamp: str = field(default_factory=utc_now_iso)
    is_directory: bool = False
    file_count: int = 1
    drive_letter: str = ""

    @property
    def file_name(self) -> str:
        return os.path.basename(self.original_path)

    @property
    def formatted_size(self) -> str:
        return format_bytes(self.size_bytes)

    @property
    def can_restore(self) -> bool:
        return self.status.lower() == "quarantined"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> QuarantineEntry:
        orig = str(data.get("original_path") or "")
        raw_drv = str(data.get("drive_letter") or "").strip().upper()
        if not raw_drv and orig:
            raw_drv = os.path.splitdrive(orig)[0].upper()
        return cls(
            id=str(data.get("id") or ""),
            original_path=orig,
            quarantine_path=str(data.get("quarantine_path") or ""),
            size_bytes=max(0, int(data.get("size_bytes") or 0)),
            sha256=str(data.get("sha256") or ""),
            rule_id=str(data.get("rule_id") or ""),
            status=str(data.get("status") or "quarantined"),
            timestamp=str(data.get("timestamp") or utc_now_iso()),
            is_directory=bool(data.get("is_directory", False)),
            file_count=max(1, int(data.get("file_count") or 1)),
            drive_letter=raw_drv,
        )


@dataclass
class QuarantineSession:
    session_id: str
    session_directory: str
    manifest_path: str
    created_at: str
    entries: list[QuarantineEntry] = field(default_factory=list)

    @property
    def active_entry_count(self) -> int:
        return sum(1 for e in self.entries if e.can_restore)

    @property
    def restored_entry_count(self) -> int:
        return sum(1 for e in self.entries if e.status.lower() == "restored")

    @property
    def active_size_bytes(self) -> int:
        return sum(e.size_bytes for e in self.entries if e.can_restore)

    @property
    def formatted_active_size(self) -> str:
        return format_bytes(self.active_size_bytes)


@dataclass
class RestoreResult:
    entry_id: str
    original_path: str = ""
    success: bool = False
    conflict_detected: bool = False
    message: str = ""


@dataclass
class RetentionPreview:
    max_age_days: int
    max_total_bytes: int
    current_total_bytes: int
    expired_sessions: list[QuarantineSession] = field(default_factory=list)
    over_limit_sessions: list[QuarantineSession] = field(default_factory=list)

    @property
    def sessions_to_purge(self) -> list[QuarantineSession]:
        seen: set[str] = set()
        out: list[QuarantineSession] = []
        for s in self.expired_sessions + self.over_limit_sessions:
            if s.session_id not in seen:
                seen.add(s.session_id)
                out.append(s)
        return out

    @property
    def bytes_to_reclaim(self) -> int:
        return sum(s.active_size_bytes for s in self.sessions_to_purge)

    @property
    def has_warnings(self) -> bool:
        return bool(self.sessions_to_purge)


@dataclass
class DryRunPlanItem:
    path: str
    size_bytes: int = 0
    last_write_ts: float = 0.0
    rule_id: str = ""
    category: str = ""
    risk_level: RiskLevel = RiskLevel.REVIEW
    requires_elevation: bool = False
    can_execute: bool = False
    skip_reason: str = ""
    is_directory: bool = False
    file_count: int = 1


@dataclass
class DryRunPlan:
    created_at: str = field(default_factory=utc_now_iso)
    actionable_items: list[DryRunPlanItem] = field(default_factory=list)
    skipped_items: list[DryRunPlanItem] = field(default_factory=list)

    @property
    def reclaimable_bytes(self) -> int:
        return sum(i.size_bytes for i in self.actionable_items)

    @property
    def skipped_bytes(self) -> int:
        return sum(i.size_bytes for i in self.skipped_items)

    @property
    def requires_elevation(self) -> bool:
        return any(i.requires_elevation for i in self.actionable_items)

    @property
    def formatted_reclaimable(self) -> str:
        return format_bytes(self.reclaimable_bytes)

    @property
    def formatted_skipped(self) -> str:
        return format_bytes(self.skipped_bytes)

    def reclaimable_by_drive(self) -> dict[str, int]:
        totals: dict[str, int] = {}
        for item in self.actionable_items:
            drv = os.path.splitdrive(item.path)[0].upper()
            if drv:
                totals[drv] = totals.get(drv, 0) + item.size_bytes
        return totals


@dataclass
class CleanupExecutionResult:
    mode: CleanupActionMode
    quarantine_session_id: str | None = None
    succeeded_count: int = 0
    skipped_count: int = 0
    failed_count: int = 0
    freed_bytes: int = 0
    was_cancelled: bool = False
    succeeded_paths: list[str] = field(default_factory=list)
    messages: list[str] = field(default_factory=list)

    @property
    def formatted_freed(self) -> str:
        return format_bytes(self.freed_bytes)


@dataclass
class RunHistoryEntry:
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    timestamp: str = field(default_factory=lambda: datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    action: str = ""
    details: str = ""
    items_count: int = 0
    bytes_affected: int = 0
    session_id: str = ""
    status: str = "OK"

    @property
    def formatted_bytes(self) -> str:
        return format_bytes(self.bytes_affected)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RunHistoryEntry:
        return cls(
            id=str(data.get("id") or uuid.uuid4().hex[:8]),
            timestamp=str(data.get("timestamp") or ""),
            action=str(data.get("action") or ""),
            details=str(data.get("details") or ""),
            items_count=int(data.get("items_count") or 0),
            bytes_affected=int(data.get("bytes_affected") or 0),
            session_id=str(data.get("session_id") or ""),
            status=str(data.get("status") or "OK"),
        )
