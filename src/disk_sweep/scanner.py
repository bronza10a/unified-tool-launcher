"""Disk scanner with pause/cancel, reparse guard, directory size tree, top files, and 3-stage duplicate finder."""

from __future__ import annotations

import fnmatch
import hashlib
import heapq
import os
import sys
import threading
import time
from typing import Callable, Iterable

from .drives import (
    extract_drive_letter,
    get_system_drive,
    is_path_on_allowed_drives,
    normalize_drive_set,
)
from .models import (
    DirectoryNode,
    DuplicateGroup,
    DuplicateKeepStrategy,
    RiskLevel,
    ScanItem,
    ScanProfile,
    ScanProgress,
    ScanResult,
    SkippedEntry,
)
from .quarantine import compute_sha256
from .rules import RulesEngine
from .safety import SafetyGuard, is_reparse_point, is_same_or_subpath, normalize_path

_PARTIAL_CHUNK = 64 * 1024

_ALWAYS_DEV_ARTIFACT_DIRS = {
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".gradle",
    ".next",
    ".nuxt",
    ".turbo",
    ".parcel-cache",
}
_CONTEXT_DEV_ARTIFACT_DIRS = {"target", "build", "dist", "obj"}
_PROJECT_MARKER_FILES = {
    "cargo.toml",
    "pom.xml",
    "package.json",
    "pyproject.toml",
    "setup.py",
    "cmakelists.txt",
    "gradlew",
    "gradlew.bat",
    "build.gradle",
    "build.gradle.kts",
}
_PROJECT_MARKER_EXTS = (".csproj", ".sln")


def _has_project_marker(parent_dir: str) -> bool:
    try:
        with os.scandir(parent_dir) as it:
            for entry in it:
                name_low = entry.name.lower()
                if name_low in _PROJECT_MARKER_FILES or name_low.endswith(_PROJECT_MARKER_EXTS):
                    return True
    except OSError:
        return False
    return False


def _is_dev_artifact_dir(dir_path: str, name: str, parent_dir: str) -> bool:
    low = name.lower()
    if low not in _ALWAYS_DEV_ARTIFACT_DIRS and low not in _CONTEXT_DEV_ARTIFACT_DIRS:
        return False
    # Never flag the active Python environment running this process.
    try:
        norm_dir = normalize_path(dir_path)
        norm_prefix = normalize_path(sys.prefix)
        if is_same_or_subpath(norm_dir, norm_prefix) or is_same_or_subpath(norm_prefix, norm_dir):
            return False
    except Exception:
        pass
    if low in _CONTEXT_DEV_ARTIFACT_DIRS:
        return _has_project_marker(parent_dir)
    return True


def choose_duplicate_paths_to_remove(
    groups: Iterable[DuplicateGroup],
    strategy: DuplicateKeepStrategy,
    system_drive: str | None = None,
    allowed_drives: Iterable[str] | None = None,
) -> set[str]:
    """Select duplicate copies to remove per group while always keeping at least 1 original."""
    sys_drv = (system_drive or get_system_drive()).upper()
    norm_allowed = normalize_drive_set(allowed_drives)
    to_remove: set[str] = set()

    for grp in groups:
        if len(grp.files) < 2:
            continue
        files = list(grp.files)
        if strategy == DuplicateKeepStrategy.NEWEST:
            keep = max(files, key=lambda f: f.last_write_ts)
        elif strategy == DuplicateKeepStrategy.NON_SYSTEM_DRIVE:
            keep = min(
                files,
                key=lambda f: (1 if f.drive_letter == sys_drv else 0, f.last_write_ts, f.path.lower()),
            )
        elif strategy == DuplicateKeepStrategy.SYSTEM_DRIVE:
            keep = min(
                files,
                key=lambda f: (0 if f.drive_letter == sys_drv else 1, f.last_write_ts, f.path.lower()),
            )
        else:
            keep = min(files, key=lambda f: (f.last_write_ts, f.path.lower()))

        for item in files:
            if item.path == keep.path:
                continue
            if norm_allowed is None or is_path_on_allowed_drives(item.path, norm_allowed):
                to_remove.add(item.path)

    return to_remove


def _partial_sha256(file_path: str, size_bytes: int) -> str:
    h = hashlib.sha256()
    with open(file_path, "rb") as fh:
        head = fh.read(_PARTIAL_CHUNK)
        h.update(head)
        if size_bytes > _PARTIAL_CHUNK * 2:
            fh.seek(max(0, size_bytes - _PARTIAL_CHUNK))
            h.update(fh.read(_PARTIAL_CHUNK))
    return h.hexdigest()


_MAX_SKIPPED_ENTRIES = 2000


def _build_node_shares(root_node: DirectoryNode, root_total: int) -> None:
    """Iterative calculation of share percentages and child sorting (no Python recursion)."""
    stack: list[tuple[DirectoryNode, int]] = [(root_node, root_total)]
    while stack:
        node, parent_total = stack.pop()
        if parent_total > 0:
            node.share_percent = round(min(100.0, (node.total_size_bytes / parent_total) * 100.0), 1)
        else:
            node.share_percent = 0.0
        if node.children:
            node.children.sort(key=lambda c: c.total_size_bytes, reverse=True)
            for child in node.children:
                stack.append((child, node.total_size_bytes))


class DiskScanner:
    def __init__(self, safety_guard: SafetyGuard, rules_engine: RulesEngine) -> None:
        self._safety = safety_guard
        self._rules = rules_engine

    def scan(
        self,
        profile: ScanProfile,
        target_roots: list[str] | None = None,
        include_elevated: bool = False,
        top_files_limit: int = 150,
        cancel_event: threading.Event | None = None,
        pause_event: threading.Event | None = None,
        progress_cb: Callable[[ScanProgress], None] | None = None,
        allowed_drives: Iterable[str] | None = None,
        dev_artifact_min_age_days: int | None = None,
        dev_artifact_min_size_bytes: int | None = None,
    ) -> ScanResult:
        cancel = cancel_event or threading.Event()
        pause = pause_event or threading.Event()  # set = paused
        started = time.time()
        last_report = 0.0
        norm_allowed = normalize_drive_set(allowed_drives)

        eff_dev_age = profile.dev_artifact_min_age_days if dev_artifact_min_age_days is None else max(0, int(dev_artifact_min_age_days))
        eff_dev_size = profile.dev_artifact_min_size_bytes if dev_artifact_min_size_bytes is None else max(0, int(dev_artifact_min_size_bytes))

        result = ScanResult(
            profile_id=profile.id,
            profile_name=profile.name,
            selected_drives=sorted(norm_allowed) if norm_allowed is not None else [],
            started_at=started,
        )

        # Determine scan roots (strictly filtered by allowed_drives)
        roots: list[str] = []
        seen_roots: set[str] = set()

        def _add_root(raw_root: str) -> None:
            try:
                norm = normalize_path(raw_root)
            except Exception:
                return
            if norm_allowed is not None and not is_path_on_allowed_drives(norm, norm_allowed):
                return
            if not os.path.isdir(norm):
                return
            low = norm.lower()
            if low not in seen_roots:
                seen_roots.add(low)
                roots.append(norm)

        if target_roots:
            for r in target_roots:
                _add_root(r)
        elif profile.use_rules and not (profile.build_directory_tree or profile.find_duplicates or profile.find_dev_artifacts):
            for _rule, rpath in self._rules.get_active_rule_roots(
                include_elevated=include_elevated,
                allowed_drives=norm_allowed,
            ):
                _add_root(rpath)
        else:
            if norm_allowed is not None:
                for drv in sorted(norm_allowed):
                    _add_root(f"{drv}\\")
            if profile.use_rules:
                for _rule, rpath in self._rules.get_active_rule_roots(
                    include_elevated=include_elevated,
                    allowed_drives=norm_allowed,
                ):
                    _add_root(rpath)
        result.roots = list(roots)

        top_heap: list[tuple[int, int, ScanItem]] = []
        heap_seq = 0
        findings_seen: set[str] = set()
        size_buckets: dict[int, list[ScanItem]] = {}
        files_scanned = 0
        dirs_scanned = 0
        bytes_scanned = 0
        skipped_count = 0
        now_ts = time.time()

        def _record_skip(path: str, reason: str, category: str) -> None:
            nonlocal skipped_count
            skipped_count += 1
            if len(result.skipped_entries) < _MAX_SKIPPED_ENTRIES:
                result.skipped_entries.append(SkippedEntry(path, reason, category))

        def _push_top_file(item: ScanItem) -> None:
            nonlocal heap_seq
            if top_files_limit <= 0:
                return
            heap_seq += 1
            entry = (item.size_bytes, heap_seq, item)
            if len(top_heap) < top_files_limit:
                heapq.heappush(top_heap, entry)
            elif item.size_bytes > top_heap[0][0]:
                heapq.heapreplace(top_heap, entry)

        def wait_pause() -> bool:
            while pause.is_set() and not cancel.is_set():
                if progress_cb:
                    progress_cb(
                        ScanProgress(
                            phase="Пауза",
                            files_scanned=files_scanned,
                            directories_scanned=dirs_scanned,
                            bytes_scanned=bytes_scanned,
                            skipped_count=skipped_count,
                            is_paused=True,
                        )
                    )
                time.sleep(0.15)
            return cancel.is_set()

        def emit(phase: str, cur_path: str, percent: float = 0.0, force: bool = False) -> None:
            nonlocal last_report
            if not progress_cb:
                return
            now = time.time()
            if not force and (now - last_report) < 0.08:
                return
            last_report = now
            elapsed = max(0.05, now - started)
            progress_cb(
                ScanProgress(
                    phase=phase,
                    current_path=cur_path,
                    files_scanned=files_scanned,
                    directories_scanned=dirs_scanned,
                    bytes_scanned=bytes_scanned,
                    skipped_count=skipped_count,
                    files_per_second=files_scanned / elapsed,
                    percent=percent,
                    is_paused=pause.is_set(),
                )
            )

        def measure_artifact_dir(dir_path: str) -> tuple[int, int, float]:
            nonlocal files_scanned, dirs_scanned, bytes_scanned, skipped_count
            total_size = 0
            file_count = 0
            max_mtime = 0.0
            try:
                max_mtime = float(os.stat(dir_path, follow_symlinks=False).st_mtime)
            except OSError:
                pass
            stack = [dir_path]
            while stack:
                if wait_pause():
                    break
                cur = stack.pop()
                dirs_scanned += 1
                try:
                    with os.scandir(cur) as it:
                        for entry in it:
                            if wait_pause():
                                break
                            ep = entry.path
                            try:
                                if is_reparse_point(ep):
                                    skipped_count += 1
                                    continue
                                if entry.is_dir(follow_symlinks=False):
                                    stack.append(ep)
                                elif entry.is_file(follow_symlinks=False):
                                    st = entry.stat(follow_symlinks=False)
                                    fsize = int(st.st_size)
                                    fmtime = float(st.st_mtime)
                                    total_size += fsize
                                    file_count += 1
                                    if fmtime > max_mtime:
                                        max_mtime = fmtime
                                    files_scanned += 1
                                    bytes_scanned += fsize
                            except (PermissionError, OSError):
                                skipped_count += 1
                except (PermissionError, OSError):
                    skipped_count += 1
                emit("Поиск артефактов разработки...", cur)
            return total_size, file_count, max_mtime

        def walk_dir_iterative(start_dir: str, build_tree: bool) -> DirectoryNode | None:
            """Strictly iterative os.scandir traversal (zero Python call-stack recursion)."""
            nonlocal files_scanned, dirs_scanned, bytes_scanned
            if wait_pause():
                return None
            if norm_allowed is not None and not is_path_on_allowed_drives(start_dir, norm_allowed):
                return None
            if is_reparse_point(start_dir):
                _record_skip(start_dir, "Reparse point (symlink/junction)", "Reparse Point")
                return None

            root_node = (
                DirectoryNode(path=start_dir, name=os.path.basename(start_dir) or start_dir)
                if build_tree
                else None
            )
            # Stack items: (dir_path, depth, node, parent_node, expanded)
            stack: list[tuple[str, int, DirectoryNode | None, DirectoryNode | None, bool]] = [
                (start_dir, 0, root_node, None, False)
            ]

            while stack:
                dir_path, depth, node, parent_node, expanded = stack.pop()
                if expanded:
                    if parent_node is not None and node is not None:
                        parent_node.subdirectory_count += 1 + node.subdirectory_count
                        parent_node.file_count += node.file_count
                        parent_node.total_size_bytes += node.total_size_bytes
                        if node.total_size_bytes > 0 and len(parent_node.children) < 80:
                            parent_node.children.append(node)
                    continue

                if wait_pause():
                    break
                if norm_allowed is not None and not is_path_on_allowed_drives(dir_path, norm_allowed):
                    continue
                if is_reparse_point(dir_path):
                    _record_skip(dir_path, "Reparse point (symlink/junction)", "Reparse Point")
                    continue

                dirs_scanned += 1
                emit("Сканирование...", dir_path)

                if parent_node is not None and node is not None:
                    stack.append((dir_path, depth, node, parent_node, True))

                try:
                    with os.scandir(dir_path) as it:
                        entries = list(it)
                except (PermissionError, OSError) as exc:
                    _record_skip(dir_path, str(exc), "Access Denied")
                    if node is not None:
                        node.is_skipped = True
                        node.skip_reason = str(exc)
                    continue

                subdirs_to_push: list[tuple[str, int, DirectoryNode | None, DirectoryNode | None, bool]] = []
                for entry in entries:
                    if wait_pause():
                        break
                    ep = entry.path
                    try:
                        if is_reparse_point(ep):
                            _record_skip(ep, "Reparse point", "Reparse Point")
                            continue

                        if entry.is_dir(follow_symlinks=False):
                            if self._safety.should_skip_scan_dir(ep, include_elevated=include_elevated):
                                _record_skip(ep, "Skipped protected/excluded directory", "Excluded")
                                continue

                            if profile.find_dev_artifacts and _is_dev_artifact_dir(ep, entry.name, dir_path):
                                art_check = self._safety.evaluate(
                                    ep, allow_elevated_system_subpaths=False, check_reparse=False
                                )
                                if art_check.is_allowed:
                                    art_size, art_files, art_mtime = measure_artifact_dir(ep)
                                    if node is not None:
                                        node.subdirectory_count += 1
                                        node.file_count += art_files
                                        node.total_size_bytes += art_size
                                        if art_size > 0 and len(node.children) < 80:
                                            node.children.append(
                                                DirectoryNode(
                                                    path=ep,
                                                    name=entry.name,
                                                    own_size_bytes=art_size,
                                                    total_size_bytes=art_size,
                                                    file_count=art_files,
                                                )
                                            )
                                    age_ok = eff_dev_age <= 0 or (now_ts - art_mtime) >= eff_dev_age * 86400.0
                                    if art_size >= eff_dev_size and age_ok:
                                        low = ep.lower()
                                        if low not in findings_seen:
                                            age_days = max(0, int((now_ts - art_mtime) // 86400.0))
                                            art_item = ScanItem(
                                                path=ep,
                                                size_bytes=art_size,
                                                last_write_ts=art_mtime,
                                                rule_id="dev-artifact",
                                                category="Артефакты разработки",
                                                description=f"Папка артефактов '{entry.name}' ({art_files} файлов, не менялась ~{age_days} дн.).",
                                                risk_description="Средний риск: убедитесь, что проект не требует офлайн-сборки без интернета.",
                                                recreation_cost="Средняя (пересоздаётся пакетным менеджером / сборкой).",
                                                risk_level=RiskLevel.REVIEW,
                                                safety_verdict=art_check.verdict,
                                                is_selected=False,
                                                is_directory=True,
                                                file_count=max(1, art_files),
                                            )
                                            findings_seen.add(low)
                                            result.dev_artifacts.append(art_item)
                                            result.findings.append(art_item)
                                    continue

                            child_build = build_tree and depth < 5
                            child_node = (
                                DirectoryNode(path=ep, name=entry.name or ep) if child_build else None
                            )
                            # Accumulate into root/ancestor node even past depth 5
                            accum_node = child_node if child_build else node
                            if child_build:
                                subdirs_to_push.append((ep, depth + 1, child_node, node, False))
                            else:
                                subdirs_to_push.append((ep, depth + 1, accum_node, None, False))
                        elif entry.is_file(follow_symlinks=False):
                            st = entry.stat(follow_symlinks=False)
                            fsize = int(st.st_size)
                            files_scanned += 1
                            bytes_scanned += fsize
                            if node is not None:
                                node.own_size_bytes += fsize
                                node.total_size_bytes += fsize
                                node.file_count += 1

                            scan_item = ScanItem(
                                path=ep,
                                size_bytes=fsize,
                                last_write_ts=float(st.st_mtime),
                                last_access_ts=float(st.st_atime),
                            )

                            if profile.build_directory_tree:
                                _push_top_file(scan_item)

                            if profile.find_duplicates and fsize >= profile.min_duplicate_bytes:
                                size_buckets.setdefault(fsize, []).append(scan_item)

                            if profile.use_rules:
                                low = ep.lower()
                                if low not in findings_seen:
                                    rule = self._rules.match_file(
                                        ep,
                                        fsize,
                                        float(st.st_mtime),
                                        include_elevated=include_elevated,
                                        now_ts=now_ts,
                                    )
                                    if rule is not None:
                                        check = self._safety.evaluate(
                                            ep,
                                            allow_elevated_system_subpaths=rule.requires_elevation,
                                            check_reparse=False,
                                        )
                                        RulesEngine.apply_rule_metadata(scan_item, rule)
                                        scan_item.safety_verdict = check.verdict
                                        if check.is_blocked:
                                            scan_item.risk_level = RiskLevel.LOCKED_RESTRICTED
                                            scan_item.status_reason = check.reason
                                        else:
                                            scan_item.is_selected = scan_item.risk_level == RiskLevel.SAFE
                                        findings_seen.add(low)
                                        result.findings.append(scan_item)
                    except (PermissionError, OSError) as exc:
                        _record_skip(ep, str(exc), "Access Denied")

                for sub in reversed(subdirs_to_push):
                    stack.append(sub)

            return root_node

        # Execute walk across unique roots (skip nested roots inside already-visited roots)
        visited_roots: list[str] = []
        for root in sorted(roots, key=len):
            if cancel.is_set():
                break
            root_low = root.lower().rstrip("\\")
            if any(root_low == vr or root_low.startswith(vr + "\\") for vr in visited_roots):
                continue
            visited_roots.append(root_low)
            node = walk_dir_iterative(root, profile.build_directory_tree)
            if node is not None:
                _build_node_shares(node, node.total_size_bytes)
                result.directory_tree.append(node)

        result.directory_tree.sort(key=lambda n: n.total_size_bytes, reverse=True)
        result.findings.sort(key=lambda f: f.size_bytes, reverse=True)

        if profile.build_directory_tree:
            result.top_files = [item for _, _, item in sorted(top_heap, key=lambda x: x[0], reverse=True)]

        # 3-stage duplicate detection
        if profile.find_duplicates and not cancel.is_set():
            dup_groups: list[DuplicateGroup] = []
            candidates = [items for items in size_buckets.values() if len(items) >= 2]
            total_c = max(1, len(candidates))
            for idx, bucket in enumerate(candidates, start=1):
                if wait_pause():
                    break
                emit("Поиск дубликатов (частичный хеш)...", bucket[0].path, percent=(idx / total_c) * 100.0)
                partial_map: dict[str, list[ScanItem]] = {}
                for it in bucket:
                    if cancel.is_set():
                        break
                    try:
                        ph = _partial_sha256(it.path, it.size_bytes)
                        partial_map.setdefault(ph, []).append(it)
                    except OSError:
                        continue

                for p_items in partial_map.values():
                    if len(p_items) < 2 or cancel.is_set():
                        continue
                    full_map: dict[str, list[ScanItem]] = {}
                    for it in p_items:
                        if cancel.is_set():
                            break
                        try:
                            fh = compute_sha256(it.path)
                            it.sha256 = fh
                            full_map.setdefault(fh, []).append(it)
                        except OSError:
                            continue
                    for sha, group_items in full_map.items():
                        if len(group_items) >= 2:
                            gid = sha[:10]
                            for gi in group_items:
                                gi.duplicate_group_id = gid
                            group_items.sort(key=lambda x: x.last_write_ts)
                            dup_groups.append(
                                DuplicateGroup(
                                    group_id=gid,
                                    sha256=sha,
                                    file_size_bytes=group_items[0].size_bytes,
                                    files=group_items,
                                )
                            )
            dup_groups.sort(key=lambda g: g.wasted_bytes, reverse=True)
            result.duplicate_groups = dup_groups

        result.total_files_scanned = files_scanned
        result.total_directories_scanned = dirs_scanned
        result.total_bytes_scanned = bytes_scanned
        result.was_cancelled = cancel.is_set()
        result.finished_at = time.time()
        emit("Отменено" if result.was_cancelled else "Готово", "", percent=100.0, force=True)
        return result
