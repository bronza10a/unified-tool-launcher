"""Isolated quarantine manager with manifest.json, SHA-256 verification, rollback, and retention."""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import shutil
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .drives import extract_drive_letter, normalize_drive
from .models import (
    QuarantineEntry,
    QuarantineSession,
    RestoreResult,
    RetentionPreview,
    parse_iso_dt,
    utc_now_iso,
)
from .safety import SafetyGuard, is_reparse_point, normalize_path

MANIFEST_NAME = "manifest.json"
BLOBS_DIR_NAME = "blobs"
DRIVE_QUARANTINE_DIR_NAME = ".disksweep_quarantine"
_FILE_ATTRIBUTE_HIDDEN = 0x02


def compute_sha256(file_path: str, chunk_size: int = 256 * 1024) -> str:
    h = hashlib.sha256()
    with open(file_path, "rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _move_or_copy_verified(src: str, dst: str, expected_size: int, expected_sha256: str) -> None:
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    src_drive = os.path.splitdrive(src)[0].lower()
    dst_drive = os.path.splitdrive(dst)[0].lower()
    if src_drive == dst_drive:
        try:
            os.replace(src, dst)
            return
        except OSError:
            pass
    shutil.copy2(src, dst)
    actual_size = os.path.getsize(dst)
    if actual_size != expected_size:
        os.unlink(dst)
        raise IOError(f"Ошибка верификации размера при переносе: {actual_size} != {expected_size}")
    actual_hash = compute_sha256(dst)
    if actual_hash != expected_sha256:
        os.unlink(dst)
        raise IOError("Ошибка верификации SHA-256 при переносе файла.")
    os.unlink(src)


def _set_hidden_attr(path: Path) -> None:
    if os.name != "nt":
        return
    try:
        fn_get = ctypes.windll.kernel32.GetFileAttributesW
        fn_get.argtypes = [ctypes.c_wchar_p]
        fn_get.restype = ctypes.c_uint32
        attrs = int(fn_get(str(path)))
        if attrs != 0xFFFFFFFF and not (attrs & _FILE_ATTRIBUTE_HIDDEN):
            fn_set = ctypes.windll.kernel32.SetFileAttributesW
            fn_set.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32]
            fn_set.restype = ctypes.c_int
            fn_set(str(path), attrs | _FILE_ATTRIBUTE_HIDDEN)
    except Exception:
        pass


def _calc_dir_stats(dir_path: str) -> tuple[int, int]:
    total_size = 0
    file_count = 0
    stack = [dir_path]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if not is_reparse_point(entry.path):
                                stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            total_size += int(entry.stat(follow_symlinks=False).st_size)
                            file_count += 1
                    except OSError:
                        continue
        except OSError:
            continue
    return total_size, file_count


def _move_dir_verified(src: str, dst: str) -> None:
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    src_drive = extract_drive_letter(src)
    dst_drive = extract_drive_letter(dst)
    if src_drive == dst_drive:
        try:
            os.replace(src, dst)
            return
        except OSError:
            # Atomic rename failed (e.g. locked file inside or EXDEV); if on same drive,
            # do not partially copy-delete a directory that has a locked file.
            raise
    shutil.copytree(src, dst, symlinks=False)
    try:
        shutil.rmtree(src)
    except Exception:
        shutil.rmtree(dst, ignore_errors=True)
        raise


class QuarantineManager:
    def __init__(
        self,
        quarantine_root: str | Path,
        safety_guard: SafetyGuard,
        drive_quarantine_roots: dict[str, str | Path] | None = None,
    ) -> None:
        self._root = Path(normalize_path(str(quarantine_root)))
        self._safety = safety_guard
        self._root.mkdir(parents=True, exist_ok=True)
        self._drive_roots: dict[str, Path] = {}
        if drive_quarantine_roots:
            for drv, rpath in drive_quarantine_roots.items():
                nd = normalize_drive(drv)
                if nd:
                    p = Path(normalize_path(str(rpath)))
                    self._drive_roots[nd] = p
                    self._safety.register_quarantine_root(str(p))

    @property
    def quarantine_root(self) -> Path:
        return self._root

    def _drive_base_for(self, drive_letter: str) -> Path:
        nd = normalize_drive(drive_letter)
        if nd in self._drive_roots:
            return self._drive_roots[nd]
        root_drive = extract_drive_letter(str(self._root))
        if not nd or nd == root_drive:
            return self._root
        return Path(f"{nd}\\{DRIVE_QUARANTINE_DIR_NAME}")

    def _resolve_blobs_dir(self, session: QuarantineSession, source_path: str) -> Path:
        src_drive = extract_drive_letter(source_path)
        root_drive = extract_drive_letter(str(self._root))
        has_override = src_drive in self._drive_roots
        if (not src_drive or src_drive == root_drive) and not has_override:
            blobs = Path(session.session_directory) / BLOBS_DIR_NAME
            blobs.mkdir(parents=True, exist_ok=True)
            return blobs

        base = self._drive_base_for(src_drive)
        self._safety.register_quarantine_root(str(base))
        try:
            existed = base.exists()
            blobs = base / session.session_id / BLOBS_DIR_NAME
            blobs.mkdir(parents=True, exist_ok=True)
            if not existed and base.name.lower() == DRIVE_QUARANTINE_DIR_NAME:
                _set_hidden_attr(base)
            return blobs
        except OSError:
            fallback = Path(session.session_directory) / BLOBS_DIR_NAME
            fallback.mkdir(parents=True, exist_ok=True)
            return fallback

    def create_session(self) -> QuarantineSession:
        now = datetime.now(timezone.utc)
        short_id = uuid.uuid4().hex[:8]
        session_id = f"session_{now.strftime('%Y%m%d_%H%M%S')}_{short_id}"
        session_dir = self._root / session_id
        blobs_dir = session_dir / BLOBS_DIR_NAME
        blobs_dir.mkdir(parents=True, exist_ok=True)
        manifest_path = session_dir / MANIFEST_NAME
        session = QuarantineSession(
            session_id=session_id,
            session_directory=str(session_dir),
            manifest_path=str(manifest_path),
            created_at=now.isoformat(),
            entries=[],
        )
        self.flush_manifest(session)
        return session

    def flush_manifest(self, session: QuarantineSession) -> None:
        payload = {
            "session_id": session.session_id,
            "created_at": session.created_at,
            "mode": "quarantine",
            "entries": [e.to_dict() for e in session.entries],
        }
        _atomic_write_json(Path(session.manifest_path), payload)

    def quarantine_file(
        self,
        session: QuarantineSession,
        source_path: str,
        rule_id: str = "",
        allow_elevated: bool = False,
        defer_manifest: bool = False,
    ) -> QuarantineEntry:
        check = self._safety.evaluate(source_path, allow_elevated_system_subpaths=allow_elevated)
        if check.is_blocked:
            raise PermissionError(f"Перенос в карантин запрещён: {check.reason}")

        norm_src = check.normalized_path
        if not os.path.isfile(norm_src):
            raise FileNotFoundError(f"Файл не найден: {norm_src}")

        size_bytes = os.path.getsize(norm_src)
        sha256 = compute_sha256(norm_src)
        entry_id = uuid.uuid4().hex[:12]
        ext = Path(norm_src).suffix
        blobs_dir = self._resolve_blobs_dir(session, norm_src)
        blob_path = str(blobs_dir / f"{entry_id}{ext}.qblob")
        _move_or_copy_verified(norm_src, blob_path, size_bytes, sha256)

        entry = QuarantineEntry(
            id=entry_id,
            original_path=norm_src,
            quarantine_path=blob_path,
            size_bytes=size_bytes,
            sha256=sha256,
            rule_id=rule_id,
            status="quarantined",
            timestamp=utc_now_iso(),
            is_directory=False,
            file_count=1,
            drive_letter=extract_drive_letter(norm_src),
        )
        session.entries.append(entry)
        if not defer_manifest:
            self.flush_manifest(session)
        return entry

    def quarantine_directory(
        self,
        session: QuarantineSession,
        source_dir: str,
        size_bytes: int = 0,
        file_count: int = 0,
        rule_id: str = "",
        allow_elevated: bool = False,
        defer_manifest: bool = False,
    ) -> QuarantineEntry:
        check = self._safety.evaluate(source_dir, allow_elevated_system_subpaths=allow_elevated)
        if check.is_blocked:
            raise PermissionError(f"Перенос папки в карантин запрещён: {check.reason}")

        norm_src = check.normalized_path
        if not os.path.isdir(norm_src):
            raise FileNotFoundError(f"Папка не найдена: {norm_src}")
        if is_reparse_point(norm_src):
            raise PermissionError(f"Нельзя переносить symlink/junction: {norm_src}")

        if size_bytes <= 0 or file_count <= 0:
            calc_size, calc_files = _calc_dir_stats(norm_src)
            actual_size = size_bytes if size_bytes > 0 else calc_size
            actual_files = file_count if file_count > 0 else max(1, calc_files)
        else:
            actual_size = size_bytes
            actual_files = file_count

        entry_id = uuid.uuid4().hex[:12]
        blobs_dir = self._resolve_blobs_dir(session, norm_src)
        blob_path = str(blobs_dir / f"{entry_id}.qdir")
        _move_dir_verified(norm_src, blob_path)

        entry = QuarantineEntry(
            id=entry_id,
            original_path=norm_src,
            quarantine_path=blob_path,
            size_bytes=actual_size,
            sha256=f"dir:{actual_files}:{actual_size}",
            rule_id=rule_id,
            status="quarantined",
            timestamp=utc_now_iso(),
            is_directory=True,
            file_count=actual_files,
            drive_letter=extract_drive_letter(norm_src),
        )
        session.entries.append(entry)
        if not defer_manifest:
            self.flush_manifest(session)
        return entry

    def list_sessions(self) -> list[QuarantineSession]:
        if not self._root.exists():
            return []
        sessions: list[QuarantineSession] = []
        for child in self._root.glob("session_*"):
            if not child.is_dir():
                continue
            mpath = child / MANIFEST_NAME
            if not mpath.is_file():
                continue
            try:
                raw = json.loads(mpath.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    continue
                entries = [
                    QuarantineEntry.from_dict(e)
                    for e in (raw.get("entries") or [])
                    if isinstance(e, dict)
                ]
                sessions.append(
                    QuarantineSession(
                        session_id=str(raw.get("session_id") or child.name),
                        session_directory=str(child),
                        manifest_path=str(mpath),
                        created_at=str(raw.get("created_at") or utc_now_iso()),
                        entries=entries,
                    )
                )
            except Exception:
                continue
        sessions.sort(key=lambda s: parse_iso_dt(s.created_at), reverse=True)
        return sessions

    def restore_entry(
        self,
        session: QuarantineSession,
        entry_id: str,
        overwrite_existing: bool = False,
        defer_manifest: bool = False,
    ) -> RestoreResult:
        entry = next((e for e in session.entries if e.id.lower() == entry_id.lower()), None)
        if entry is None:
            return RestoreResult(entry_id=entry_id, success=False, message="Запись не найдена в манифесте.")
        if not entry.can_restore:
            return RestoreResult(
                entry_id=entry.id,
                original_path=entry.original_path,
                success=False,
                message=f"Статус записи: {entry.status}",
            )
        is_dir_entry = entry.is_directory or os.path.isdir(entry.quarantine_path)
        if is_dir_entry:
            if not os.path.isdir(entry.quarantine_path):
                return RestoreResult(
                    entry_id=entry.id,
                    original_path=entry.original_path,
                    success=False,
                    message="Папка в карантине отсутствует.",
                )
            if os.path.exists(entry.original_path) and not overwrite_existing:
                return RestoreResult(
                    entry_id=entry.id,
                    original_path=entry.original_path,
                    success=False,
                    conflict_detected=True,
                    message="В исходном пути уже существует папка или файл (конфликт).",
                )
            try:
                if os.path.exists(entry.original_path) and overwrite_existing:
                    if os.path.isdir(entry.original_path) and not is_reparse_point(entry.original_path):
                        shutil.rmtree(entry.original_path)
                    else:
                        os.unlink(entry.original_path)
                parent = os.path.dirname(entry.original_path)
                if parent:
                    os.makedirs(parent, exist_ok=True)
                _move_dir_verified(entry.quarantine_path, entry.original_path)
                entry.status = "restored"
                if not defer_manifest:
                    self.flush_manifest(session)
                return RestoreResult(
                    entry_id=entry.id,
                    original_path=entry.original_path,
                    success=True,
                    message="Папка успешно восстановлена из карантина.",
                )
            except Exception as exc:
                return RestoreResult(
                    entry_id=entry.id,
                    original_path=entry.original_path,
                    success=False,
                    message=f"Ошибка восстановления папки: {exc}",
                )

        if not os.path.isfile(entry.quarantine_path):
            return RestoreResult(
                entry_id=entry.id,
                original_path=entry.original_path,
                success=False,
                message="Файл в карантине отсутствует.",
            )
        if os.path.exists(entry.original_path) and not overwrite_existing:
            return RestoreResult(
                entry_id=entry.id,
                original_path=entry.original_path,
                success=False,
                conflict_detected=True,
                message="В исходном пути уже существует файл (конфликт).",
            )

        try:
            parent = os.path.dirname(entry.original_path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            _move_or_copy_verified(entry.quarantine_path, entry.original_path, entry.size_bytes, entry.sha256)
            actual_hash = compute_sha256(entry.original_path)
            if actual_hash != entry.sha256:
                return RestoreResult(
                    entry_id=entry.id,
                    original_path=entry.original_path,
                    success=False,
                    message="Хеш SHA-256 после восстановления не совпал.",
                )
            entry.status = "restored"
            if not defer_manifest:
                self.flush_manifest(session)
            return RestoreResult(
                entry_id=entry.id,
                original_path=entry.original_path,
                success=True,
                message="Файл восстановлен и проверен (SHA-256).",
            )
        except Exception as exc:
            return RestoreResult(
                entry_id=entry.id,
                original_path=entry.original_path,
                success=False,
                message=f"Ошибка восстановления: {exc}",
            )

    def restore_session(self, session: QuarantineSession, overwrite_existing: bool = False) -> list[RestoreResult]:
        results: list[RestoreResult] = []
        for entry in list(session.entries):
            if entry.can_restore:
                results.append(self.restore_entry(session, entry.id, overwrite_existing=overwrite_existing, defer_manifest=True))
        self.flush_manifest(session)
        return results

    def _is_safe_per_drive_session_dir(self, candidate: Path, session_id: str) -> bool:
        try:
            resolved = candidate.resolve()
        except OSError:
            return False
        if resolved.name != session_id:
            return False
        parent = resolved.parent
        if parent.name.lower() == DRIVE_QUARANTINE_DIR_NAME:
            return True
        for base in self._drive_roots.values():
            try:
                resolved.relative_to(base.resolve())
                return True
            except ValueError:
                continue
        return False

    def purge_session(self, session: QuarantineSession) -> tuple[bool, str]:
        sdir = Path(session.session_directory)
        # Verify central session directory is inside our own quarantine root
        try:
            sdir.resolve().relative_to(self._root.resolve())
        except ValueError:
            return False, "Небезопасный путь сессии."

        errors: list[str] = []
        per_drive_dirs: set[Path] = set()
        for entry in session.entries:
            qp = Path(entry.quarantine_path)
            # Layout: <base>/<session_id>/blobs/<entry>
            if qp.parent.name == BLOBS_DIR_NAME:
                sess_candidate = qp.parent.parent
                if sess_candidate.resolve() != sdir.resolve() and self._is_safe_per_drive_session_dir(
                    sess_candidate, session.session_id
                ):
                    per_drive_dirs.add(sess_candidate)

        for pd in per_drive_dirs:
            if pd.exists():
                try:
                    shutil.rmtree(pd)
                except Exception as exc:
                    errors.append(str(exc))

        if sdir.exists():
            try:
                shutil.rmtree(sdir)
            except Exception as exc:
                errors.append(str(exc))

        if errors:
            return False, "; ".join(errors)
        return True, ""

    def usage_by_drive(self) -> dict[str, int]:
        totals: dict[str, int] = {}
        for session in self.list_sessions():
            for entry in session.entries:
                if not entry.can_restore:
                    continue
                drv = (
                    extract_drive_letter(entry.quarantine_path)
                    or entry.drive_letter
                    or extract_drive_letter(entry.original_path)
                )
                if drv:
                    totals[drv] = totals.get(drv, 0) + entry.size_bytes
        return totals

    def apply_auto_retention(self, max_age_days: int, max_total_bytes: int) -> tuple[int, int]:
        preview = self.preview_retention(max_age_days, max_total_bytes)
        purged = 0
        reclaimed = 0
        for session in preview.sessions_to_purge:
            active_b = session.active_size_bytes
            ok, _ = self.purge_session(session)
            if ok:
                purged += 1
                reclaimed += active_b
        return purged, reclaimed

    def preview_retention(self, max_age_days: int, max_total_bytes: int) -> RetentionPreview:
        sessions = self.list_sessions()
        total = sum(s.active_size_bytes for s in sessions)
        cutoff = datetime.now(timezone.utc) - timedelta(days=max(1, max_age_days))

        expired: list[QuarantineSession] = []
        remaining: list[QuarantineSession] = []
        for s in sessions:
            if parse_iso_dt(s.created_at) < cutoff:
                expired.append(s)
            else:
                remaining.append(s)

        over_limit: list[QuarantineSession] = []
        rem_bytes = sum(s.active_size_bytes for s in remaining)
        if rem_bytes > max_total_bytes:
            # Purge oldest non-expired first
            for s in reversed(remaining):
                if rem_bytes <= max_total_bytes:
                    break
                over_limit.append(s)
                rem_bytes -= s.active_size_bytes

        return RetentionPreview(
            max_age_days=max_age_days,
            max_total_bytes=max_total_bytes,
            current_total_bytes=total,
            expired_sessions=expired,
            over_limit_sessions=over_limit,
        )
