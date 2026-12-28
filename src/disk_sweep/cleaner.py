"""Dry-run planner and safe cleanup executor (Quarantine / Recycle Bin)."""

from __future__ import annotations

import ctypes
import os
import threading
import time
from typing import Callable, Iterable

from .drives import is_path_on_allowed_drives, normalize_drive_set
from .locks import LocksInspector
from .models import (
    CleanupActionMode,
    CleanupExecutionResult,
    DryRunPlan,
    DryRunPlanItem,
    ScanItem,
)
from .quarantine import QuarantineManager
from .safety import SafetyGuard, is_reparse_point

_FO_DELETE = 0x0003
_FOF_SILENT = 0x0004
_FOF_NOCONFIRMATION = 0x0010
_FOF_ALLOWUNDO = 0x0040
_FOF_NOERRORUI = 0x0400
_MANIFEST_FLUSH_INTERVAL = 50
_RECYCLE_BATCH_SIZE = 100


class _SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hwnd", ctypes.c_void_p),
        ("wFunc", ctypes.c_uint32),
        ("pFrom", ctypes.c_wchar_p),
        ("pTo", ctypes.c_wchar_p),
        ("fFlags", ctypes.c_uint16),
        ("fAnyOperationsAborted", ctypes.c_int32),
        ("hNameMappings", ctypes.c_void_p),
        ("lpszProgressTitle", ctypes.c_wchar_p),
    ]


def _send_to_recycle_bin(paths: list[str]) -> tuple[bool, str]:
    if not paths:
        return True, ""
    if os.name != "nt":
        for p in paths:
            os.unlink(p)
        return True, ""
    try:
        from_buf = "\0".join(paths) + "\0\0"
        op = _SHFILEOPSTRUCTW()
        op.hwnd = None
        op.wFunc = _FO_DELETE
        op.pFrom = from_buf
        op.pTo = None
        op.fFlags = _FOF_ALLOWUNDO | _FOF_NOCONFIRMATION | _FOF_SILENT | _FOF_NOERRORUI
        rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        if rc == 0 and not op.fAnyOperationsAborted:
            return True, ""
        return False, f"SHFileOperationW код: {rc}"
    except Exception as exc:
        return False, str(exc)


class CleanerService:
    def __init__(
        self,
        safety_guard: SafetyGuard,
        locks_inspector: LocksInspector,
        quarantine_manager: QuarantineManager,
    ) -> None:
        self._safety = safety_guard
        self._locks = locks_inspector
        self._quarantine = quarantine_manager

    def _find_locked_file_in_dir(self, dir_path: str, max_files: int = 200) -> str:
        checked = 0
        stack = [dir_path]
        while stack and checked < max_files:
            cur = stack.pop()
            try:
                with os.scandir(cur) as it:
                    for entry in it:
                        if checked >= max_files:
                            break
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                if not is_reparse_point(entry.path):
                                    stack.append(entry.path)
                            elif entry.is_file(follow_symlinks=False):
                                checked += 1
                                lock = self._locks.inspect_file(entry.path)
                                if lock.is_locked:
                                    return f"Внутри папки занят файл ({lock.summary}): {entry.name}"
                        except OSError:
                            continue
            except OSError as exc:
                return f"Нет доступа к папке: {exc}"
        return ""

    def build_dry_run_plan(
        self,
        items: Iterable[ScanItem],
        cancel_event: threading.Event | None = None,
        allowed_drives: Iterable[str] | None = None,
    ) -> DryRunPlan:
        cancel = cancel_event or threading.Event()
        norm_allowed = normalize_drive_set(allowed_drives)
        plan = DryRunPlan()
        seen: set[str] = set()

        for item in items:
            if cancel.is_set():
                break
            low = item.path.lower()
            if low in seen:
                continue
            seen.add(low)

            if norm_allowed is not None and not is_path_on_allowed_drives(item.path, norm_allowed):
                plan.skipped_items.append(
                    DryRunPlanItem(
                        path=item.path,
                        size_bytes=item.size_bytes,
                        last_write_ts=item.last_write_ts,
                        rule_id=item.rule_id,
                        category=item.category,
                        risk_level=item.risk_level,
                        requires_elevation=item.requires_elevation,
                        can_execute=False,
                        skip_reason="Диск не выбран в панели дисков.",
                        is_directory=item.is_directory,
                        file_count=item.file_count,
                    )
                )
                continue

            check = self._safety.evaluate(item.path, allow_elevated_system_subpaths=item.requires_elevation)
            if check.is_blocked:
                plan.skipped_items.append(
                    DryRunPlanItem(
                        path=item.path,
                        size_bytes=item.size_bytes,
                        last_write_ts=item.last_write_ts,
                        rule_id=item.rule_id,
                        category=item.category,
                        risk_level=item.risk_level,
                        requires_elevation=item.requires_elevation,
                        can_execute=False,
                        skip_reason=check.reason,
                        is_directory=item.is_directory,
                        file_count=item.file_count,
                    )
                )
                continue

            if item.is_directory:
                if not os.path.isdir(check.normalized_path):
                    plan.skipped_items.append(
                        DryRunPlanItem(
                            path=check.normalized_path,
                            size_bytes=item.size_bytes,
                            rule_id=item.rule_id,
                            category=item.category,
                            risk_level=item.risk_level,
                            can_execute=False,
                            skip_reason="Папка больше не существует.",
                            is_directory=True,
                            file_count=item.file_count,
                        )
                    )
                    continue
                lock_reason = self._find_locked_file_in_dir(check.normalized_path)
                if lock_reason:
                    plan.skipped_items.append(
                        DryRunPlanItem(
                            path=check.normalized_path,
                            size_bytes=item.size_bytes,
                            rule_id=item.rule_id,
                            category=item.category,
                            risk_level=item.risk_level,
                            can_execute=False,
                            skip_reason=lock_reason,
                            is_directory=True,
                            file_count=item.file_count,
                        )
                    )
                    continue
                plan.actionable_items.append(
                    DryRunPlanItem(
                        path=check.normalized_path,
                        size_bytes=item.size_bytes,
                        last_write_ts=item.last_write_ts,
                        rule_id=item.rule_id,
                        category=item.category,
                        risk_level=item.risk_level,
                        requires_elevation=item.requires_elevation or check.needs_elevation,
                        can_execute=True,
                        is_directory=True,
                        file_count=item.file_count,
                    )
                )
                continue

            if not os.path.isfile(check.normalized_path):
                plan.skipped_items.append(
                    DryRunPlanItem(
                        path=check.normalized_path,
                        size_bytes=item.size_bytes,
                        rule_id=item.rule_id,
                        category=item.category,
                        risk_level=item.risk_level,
                        can_execute=False,
                        skip_reason="Файл больше не существует.",
                    )
                )
                continue

            lock_res = self._locks.inspect_file(check.normalized_path)
            if lock_res.is_locked:
                plan.skipped_items.append(
                    DryRunPlanItem(
                        path=check.normalized_path,
                        size_bytes=item.size_bytes,
                        rule_id=item.rule_id,
                        category=item.category,
                        risk_level=item.risk_level,
                        can_execute=False,
                        skip_reason=lock_res.summary,
                    )
                )
                continue

            try:
                st = os.stat(check.normalized_path)
                fsize = int(st.st_size)
                mtime = float(st.st_mtime)
            except OSError as exc:
                plan.skipped_items.append(
                    DryRunPlanItem(
                        path=check.normalized_path,
                        size_bytes=item.size_bytes,
                        rule_id=item.rule_id,
                        category=item.category,
                        risk_level=item.risk_level,
                        can_execute=False,
                        skip_reason=str(exc),
                    )
                )
                continue

            plan.actionable_items.append(
                DryRunPlanItem(
                    path=check.normalized_path,
                    size_bytes=fsize,
                    last_write_ts=mtime,
                    rule_id=item.rule_id,
                    category=item.category,
                    risk_level=item.risk_level,
                    requires_elevation=item.requires_elevation or check.needs_elevation,
                    can_execute=True,
                )
            )
        return plan

    def execute_plan(
        self,
        plan: DryRunPlan,
        mode: CleanupActionMode,
        cancel_event: threading.Event | None = None,
        progress_cb: Callable[[int, int, str, int], None] | None = None,
        allowed_drives: Iterable[str] | None = None,
    ) -> CleanupExecutionResult:
        if mode == CleanupActionMode.DRY_RUN:
            raise ValueError("DryRun mode does not execute deletions.")

        cancel = cancel_event or threading.Event()
        norm_allowed = normalize_drive_set(allowed_drives)
        result = CleanupExecutionResult(mode=mode)
        items = list(plan.actionable_items)
        total = max(1, len(items))
        last_report = 0.0

        def report(done: int, path: str, force: bool = False) -> None:
            nonlocal last_report
            if not progress_cb:
                return
            now = time.time()
            if not force and (now - last_report) < 0.08:
                return
            last_report = now
            progress_cb(done, total, path, result.freed_bytes)

        if mode == CleanupActionMode.QUARANTINE:
            session = self._quarantine.create_session() if items else None
            if session is not None:
                result.quarantine_session_id = session.session_id
            pending_flush = 0
            try:
                for idx, item in enumerate(items, start=1):
                    if cancel.is_set():
                        result.was_cancelled = True
                        break
                    report(idx, item.path)
                    if norm_allowed is not None and not is_path_on_allowed_drives(item.path, norm_allowed):
                        result.skipped_count += 1
                        result.messages.append(f"Пропущен (диск не выбран): {item.path}")
                        continue
                    try:
                        if item.is_directory:
                            entry = self._quarantine.quarantine_directory(
                                session,  # type: ignore[arg-type]
                                item.path,
                                size_bytes=item.size_bytes,
                                file_count=item.file_count,
                                rule_id=item.rule_id,
                                allow_elevated=item.requires_elevation,
                                defer_manifest=True,
                            )
                        else:
                            # Re-verify lock right before move
                            lock = self._locks.inspect_file(item.path)
                            if lock.is_locked:
                                result.skipped_count += 1
                                result.messages.append(f"Пропущен ({lock.summary}): {item.path}")
                                continue
                            entry = self._quarantine.quarantine_file(
                                session,  # type: ignore[arg-type]
                                item.path,
                                rule_id=item.rule_id,
                                allow_elevated=item.requires_elevation,
                                defer_manifest=True,
                            )
                        result.succeeded_count += 1
                        result.freed_bytes += entry.size_bytes
                        result.succeeded_paths.append(item.path)
                        pending_flush += 1
                        if pending_flush >= _MANIFEST_FLUSH_INTERVAL:
                            self._quarantine.flush_manifest(session)  # type: ignore[arg-type]
                            pending_flush = 0
                    except Exception as exc:
                        result.failed_count += 1
                        result.messages.append(f"Ошибка: {item.path} — {exc}")
            finally:
                if session is not None:
                    self._quarantine.flush_manifest(session)
        else:
            # Recycle Bin batched
            for start in range(0, len(items), _RECYCLE_BATCH_SIZE):
                if cancel.is_set():
                    result.was_cancelled = True
                    break
                batch = items[start:start + _RECYCLE_BATCH_SIZE]
                valid_batch: list[DryRunPlanItem] = []
                for it in batch:
                    if norm_allowed is not None and not is_path_on_allowed_drives(it.path, norm_allowed):
                        result.skipped_count += 1
                        continue
                    check = self._safety.evaluate(it.path, allow_elevated_system_subpaths=it.requires_elevation)
                    if check.is_blocked:
                        result.skipped_count += 1
                        continue
                    if it.is_directory:
                        if not os.path.isdir(check.normalized_path):
                            result.skipped_count += 1
                            continue
                        valid_batch.append(it)
                        continue
                    if not os.path.isfile(check.normalized_path):
                        result.skipped_count += 1
                        continue
                    lock = self._locks.inspect_file(check.normalized_path)
                    if lock.is_locked:
                        result.skipped_count += 1
                        result.messages.append(f"Пропущен ({lock.summary}): {it.path}")
                        continue
                    valid_batch.append(it)
                if not valid_batch:
                    continue
                ok, err = _send_to_recycle_bin([it.path for it in valid_batch])
                if ok:
                    for it in valid_batch:
                        result.succeeded_count += 1
                        result.freed_bytes += it.size_bytes
                        result.succeeded_paths.append(it.path)
                else:
                    # Fallback one-by-one so one locked file doesn't kill the batch
                    for it in valid_batch:
                        one_ok, one_err = _send_to_recycle_bin([it.path])
                        if one_ok:
                            result.succeeded_count += 1
                            result.freed_bytes += it.size_bytes
                            result.succeeded_paths.append(it.path)
                        else:
                            result.failed_count += 1
                            result.messages.append(f"Ошибка Корзины: {it.path} — {one_err or err}")
                report(min(total, start + len(batch)), valid_batch[-1].path)

        report(total, "", force=True)
        return result
