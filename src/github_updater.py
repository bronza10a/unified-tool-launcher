"""Managed GitHub tool installation, safe updates with preserve_paths, single backup, and rollback."""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import threading
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .github_client import (
    GitHubAsset,
    GitHubClient,
    GitHubRelease,
    parse_github_repo_url,
)
from .models import ToolItem
from .paths import get_apps_dir

_BACKUP_META = "backup_meta.json"
_MAX_BACKUPS = 1
_SHA256_FULL_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def sanitize_segment(value: str) -> str:
    cleaned = "".join(c if (c.isalnum() or c in ("-", "_", ".")) else "_" for c in str(value or "").strip())
    return cleaned.strip("._") or "version"


def get_tool_managed_dir(tool_id: str, apps_dir: Path | None = None) -> Path:
    base = Path(apps_dir) if apps_dir is not None else get_apps_dir()
    return base / sanitize_segment(tool_id)


def _is_within(base: Path, target: Path) -> bool:
    try:
        target.resolve().relative_to(base.resolve())
        return True
    except ValueError:
        return False


def _remove_dir_contents_safe(path: Path) -> None:
    if not path.exists():
        return
    try:
        shutil.rmtree(path)
    except PermissionError as exc:
        raise RuntimeError(
            f"Нет доступа к файлу при замене ({exc}). Возможно, файл занят процессом или заблокирован Windows Defender."
        ) from exc


def extract_archive_safe(archive_path: Path, dest_dir: Path) -> Path:
    """Safely extracts a .zip archive (with zip-slip protection) or copies a single binary asset."""
    archive_path = Path(archive_path)
    dest_dir = Path(dest_dir)
    if dest_dir.exists():
        _remove_dir_contents_safe(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)

    lower = archive_path.name.lower()
    if lower.endswith(".zip"):
        try:
            with tempfile.TemporaryDirectory(prefix="utl_extract_") as tmp:
                tmp_root = Path(tmp)
                with zipfile.ZipFile(archive_path, "r") as zf:
                    for member in zf.infolist():
                        target = tmp_root / member.filename
                        if not _is_within(tmp_root, target):
                            raise RuntimeError(f"Небезопасный путь в архиве: {member.filename}")
                        zf.extract(member, tmp_root)

                top_entries = list(tmp_root.iterdir())
                if len(top_entries) == 1 and top_entries[0].is_dir():
                    src_root = top_entries[0]
                else:
                    src_root = tmp_root

                for item in src_root.iterdir():
                    dst = dest_dir / item.name
                    if item.is_dir():
                        shutil.copytree(item, dst, dirs_exist_ok=True)
                    else:
                        shutil.copy2(item, dst)
        except zipfile.BadZipFile as exc:
            raise RuntimeError(
                "Повреждённый архив .zip. Возможно, файл был заблокирован антивирусом/Defender при загрузке."
            ) from exc
        except PermissionError as exc:
            raise RuntimeError(
                f"Ошибка доступа при распаковке ({exc}). Проверьте Windows Defender или права на папку."
            ) from exc
        return dest_dir

    # Single executable / script asset
    try:
        shutil.copy2(archive_path, dest_dir / archive_path.name)
    except PermissionError as exc:
        raise RuntimeError(
            f"Не удалось скопировать файл ({exc}). Проверьте блокировку Windows Defender."
        ) from exc
    return dest_dir


def _stage_preserve_paths(current_dir: Path, preserve_paths: list[str], stage_dir: Path) -> list[str]:
    copied: list[str] = []
    if not current_dir.exists():
        return copied
    for rel in preserve_paths:
        rel_clean = str(rel or "").strip().replace("/", os.sep).strip(os.sep)
        if not rel_clean:
            continue
        src = current_dir / rel_clean
        if not _is_within(current_dir, src) or not src.exists():
            continue
        dst = stage_dir / rel_clean
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            shutil.copytree(src, dst, dirs_exist_ok=True)
        else:
            shutil.copy2(src, dst)
        copied.append(rel_clean)
    return copied


def _restore_preserve_paths(stage_dir: Path, current_dir: Path, rel_paths: list[str]) -> None:
    for rel in rel_paths:
        src = stage_dir / rel
        if not src.exists():
            continue
        dst = current_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            shutil.copytree(src, dst, dirs_exist_ok=True)
        else:
            shutil.copy2(src, dst)


def _cleanup_legacy_dirs(managed_dir: Path) -> None:
    """Remove obsolete downloads/ and versions/ folders left by older launcher versions."""
    for name in ("downloads", "versions"):
        legacy = managed_dir / name
        if legacy.exists():
            shutil.rmtree(legacy, ignore_errors=True)


def _prune_old_backups(managed_dir: Path, keep: int = _MAX_BACKUPS) -> None:
    broot = managed_dir / "backups"
    if not broot.exists():
        return
    candidates = [p for p in broot.iterdir() if p.is_dir()]
    candidates.sort(key=lambda p: p.name, reverse=True)
    for old in candidates[max(0, keep):]:
        shutil.rmtree(old, ignore_errors=True)
    try:
        if not any(broot.iterdir()):
            broot.rmdir()
    except OSError:
        pass


def _create_backup(current_dir: Path, managed_dir: Path, old_version: str) -> Path | None:
    if not current_dir.exists() or not any(current_dir.iterdir()):
        return None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    bdir = managed_dir / "backups" / f"{stamp}_{sanitize_segment(old_version or 'prev')}"
    bdir.mkdir(parents=True, exist_ok=True)
    files_dir = bdir / "files"
    try:
        shutil.move(str(current_dir), str(files_dir))
    except PermissionError as exc:
        shutil.rmtree(bdir, ignore_errors=True)
        raise RuntimeError(
            f"Нет доступа к файлу при создании бэкапа ({exc}). Закройте связанные процессы."
        ) from exc
    meta = {
        "version": old_version,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    (bdir / _BACKUP_META).write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return bdir


def _find_latest_backup(managed_dir: Path) -> Path | None:
    broot = managed_dir / "backups"
    if not broot.exists():
        return None
    candidates = [p for p in broot.iterdir() if p.is_dir() and (p / "files").is_dir()]
    if not candidates:
        return None
    candidates.sort(key=lambda p: p.name, reverse=True)
    return candidates[0]


def get_rollback_backup_info(tool: ToolItem, apps_dir: Path | None = None) -> dict[str, str] | None:
    if not tool.is_online_managed and not tool.install_root:
        return None
    managed = Path(tool.install_root) if tool.install_root else get_tool_managed_dir(tool.id, apps_dir)
    backup = _find_latest_backup(managed)
    if backup is None:
        return None
    version = ""
    created_at = ""
    meta_file = backup / _BACKUP_META
    if meta_file.is_file():
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            version = str(meta.get("version") or "").strip()
            created_at = str(meta.get("created_at") or "").strip()
        except Exception:
            pass
    return {"path": str(backup), "version": version, "created_at": created_at}


def has_rollback_backup(tool: ToolItem, apps_dir: Path | None = None) -> bool:
    if not tool.is_online_managed and not tool.install_root:
        return False
    managed = Path(tool.install_root) if tool.install_root else get_tool_managed_dir(tool.id, apps_dir)
    return _find_latest_backup(managed) is not None


def install_local_package(
    tool_id: str,
    source_path: Path,
    apps_dir: Path | None = None,
) -> Path:
    """Install a local .zip archive, single .exe/file, or directory into managed apps/<tool_id>/current/."""
    src = Path(source_path)
    if not src.exists():
        raise RuntimeError(f"Выбранный файл или папка не найдены: {src}")
    managed = get_tool_managed_dir(tool_id, apps_dir)
    managed.mkdir(parents=True, exist_ok=True)
    current = managed / "current"

    with tempfile.TemporaryDirectory(prefix="utl_local_pkg_") as tmp_dir:
        stage_dir = Path(tmp_dir) / "extracted"
        if src.is_dir():
            shutil.copytree(src, stage_dir, dirs_exist_ok=True)
        else:
            extract_archive_safe(src, stage_dir)
        if current.exists():
            _remove_dir_contents_safe(current)
        shutil.move(str(stage_dir), str(current))

    _cleanup_legacy_dirs(managed)
    return current


def _remap_tool_path(old_path: str, old_root: Path, new_root: Path) -> str:
    if not old_path:
        return ""
    p = Path(old_path)
    try:
        rel = p.resolve().relative_to(old_root.resolve())
        candidate = new_root / rel
        if candidate.exists():
            return str(candidate)
    except Exception:
        pass
    matches = list(new_root.rglob(p.name))
    if matches:
        return str(matches[0])
    return str(old_path)


def install_github_release(
    tool_id: str,
    release: GitHubRelease,
    asset: GitHubAsset,
    client: GitHubClient,
    apps_dir: Path | None = None,
    progress_cb: Callable[[int, int, str], None] | None = None,
    cancel_event: threading.Event | None = None,
    require_sha256: bool = False,
) -> tuple[Path, str]:
    if require_sha256 and not _SHA256_FULL_RE.fullmatch(str(asset.sha256 or "").strip()):
        raise RuntimeError("В манифесте отсутствует корректный SHA-256 для проверки файла.")
    managed = get_tool_managed_dir(tool_id, apps_dir)
    managed.mkdir(parents=True, exist_ok=True)
    current = managed / "current"

    with tempfile.TemporaryDirectory(prefix="utl_gh_dl_") as tmp_dl:
        tmp_root = Path(tmp_dl)
        archive_path = tmp_root / f"{sanitize_segment(release.tag_name)}_{sanitize_segment(asset.name)}"
        sha = client.download_file(
            asset.download_url,
            archive_path,
            expected_size=asset.size,
            expected_sha256=asset.sha256,
            progress_cb=progress_cb,
            cancel_event=cancel_event,
        )
        if progress_cb:
            progress_cb(95, 100, "Распаковка...")
        stage_dir = tmp_root / "extracted"
        extract_archive_safe(archive_path, stage_dir)
        archive_path.unlink(missing_ok=True)
        if current.exists():
            _remove_dir_contents_safe(current)
        shutil.move(str(stage_dir), str(current))

    _cleanup_legacy_dirs(managed)
    return current, sha


def update_github_tool(
    tool: ToolItem,
    release: GitHubRelease,
    asset: GitHubAsset,
    client: GitHubClient,
    process_manager=None,
    apps_dir: Path | None = None,
    progress_cb: Callable[[int, int, str], None] | None = None,
    cancel_event: threading.Event | None = None,
    require_sha256: bool = False,
) -> tuple[bool, str]:
    if require_sha256 and not _SHA256_FULL_RE.fullmatch(str(asset.sha256 or "").strip()):
        return False, "В манифесте отсутствует корректный SHA-256 для проверки файла."
    managed = Path(tool.install_root) if tool.install_root else get_tool_managed_dir(tool.id, apps_dir)
    managed.mkdir(parents=True, exist_ok=True)
    current = managed / "current"

    try:
        with tempfile.TemporaryDirectory(prefix="utl_gh_upd_") as tmp_dir:
            tmp_root = Path(tmp_dir)
            archive_path = tmp_root / f"{sanitize_segment(release.tag_name)}_{sanitize_segment(asset.name)}"

            # 1. Download & verify first (don't stop running tool until download succeeds)
            client.download_file(
                asset.download_url,
                archive_path,
                expected_size=asset.size,
                expected_sha256=asset.sha256,
                progress_cb=progress_cb,
                cancel_event=cancel_event,
            )

            if progress_cb:
                progress_cb(92, 100, "Распаковка...")
            extracted = tmp_root / "extracted"
            extract_archive_safe(archive_path, extracted)
            archive_path.unlink(missing_ok=True)

            if progress_cb:
                progress_cb(96, 100, "Остановка процессов...")

            # 2. Stop running process tree before touching files
            if process_manager is not None:
                process_manager._stop_tool_sync(tool)

            # 3. Stage preserve_paths and move current -> backup
            old_version = tool.installed_version
            preserve_stage = tmp_root / "preserve"
            preserve_stage.mkdir(parents=True, exist_ok=True)
            preserved = _stage_preserve_paths(current, tool.preserve_paths, preserve_stage)
            backup_dir = _create_backup(current, managed, old_version)

            try:
                if progress_cb:
                    progress_cb(98, 100, "Применение обновления...")
                shutil.move(str(extracted), str(current))
            except Exception:
                # Restore previous current/ if move failed
                if backup_dir is not None and (backup_dir / "files").exists() and not current.exists():
                    shutil.move(str(backup_dir / "files"), str(current))
                    shutil.rmtree(backup_dir, ignore_errors=True)
                raise

            _restore_preserve_paths(preserve_stage, current, preserved)

        _prune_old_backups(managed, keep=_MAX_BACKUPS)
        _cleanup_legacy_dirs(managed)

        # 4. Update tool paths & metadata
        old_root = current
        if tool.entry_path:
            tool.entry_path = _remap_tool_path(tool.entry_path, old_root, current)
            tool.working_dir = str(Path(tool.entry_path).parent)
        tool.available_scripts = [
            _remap_tool_path(sp, old_root, current) for sp in tool.available_scripts
        ]
        if tool.entry_path and tool.entry_path not in tool.available_scripts:
            tool.available_scripts.insert(0, tool.entry_path)

        from .self_updater import is_newer_launcher_version

        is_downgrade = bool(old_version) and is_newer_launcher_version(old_version, release.tag_name)
        tool.install_root = str(managed)
        tool.installed_version = release.tag_name
        tool.asset_name = asset.name
        tool.last_checked_at = datetime.now(timezone.utc).isoformat()
        if is_downgrade:
            # Keep intentional rollback pinned instead of auto-updating right back
            tool.auto_update = False
        if tool.latest_available_version == release.tag_name:
            tool.latest_available_version = ""
        return True, f"Установлена версия {release.tag_name}."
    except Exception as exc:
        return False, str(exc)


def rollback_github_tool(
    tool: ToolItem,
    process_manager=None,
    apps_dir: Path | None = None,
) -> tuple[bool, str, str]:
    managed = Path(tool.install_root) if tool.install_root else get_tool_managed_dir(tool.id, apps_dir)
    backup = _find_latest_backup(managed)
    if backup is None:
        return False, "", "Резервная копия для отката не найдена."

    current = managed / "current"
    try:
        if process_manager is not None:
            process_manager._stop_tool_sync(tool)

        meta_file = backup / _BACKUP_META
        prev_version = ""
        if meta_file.is_file():
            try:
                prev_version = str(json.loads(meta_file.read_text(encoding="utf-8")).get("version") or "")
            except Exception:
                prev_version = ""

        with tempfile.TemporaryDirectory(prefix="utl_rb_preserve_") as tmp_stage:
            stage_root = Path(tmp_stage)
            preserved = _stage_preserve_paths(current, tool.preserve_paths, stage_root)

            if current.exists():
                _remove_dir_contents_safe(current)
            shutil.copytree(backup / "files", current, dirs_exist_ok=True)
            _restore_preserve_paths(stage_root, current, preserved)

        shutil.rmtree(backup, ignore_errors=True)
        broot = managed / "backups"
        try:
            if broot.exists() and not any(broot.iterdir()):
                broot.rmdir()
        except OSError:
            pass

        if tool.entry_path:
            tool.entry_path = _remap_tool_path(tool.entry_path, current, current)
            tool.working_dir = str(Path(tool.entry_path).parent)
        restored_ver = prev_version or tool.installed_version
        tool.installed_version = restored_ver
        tool.auto_update = False
        if tool.latest_available_version == restored_ver:
            tool.latest_available_version = ""
        return True, tool.installed_version, f"Выполнен откат к версии {tool.installed_version or 'предыдущая'}."
    except Exception as exc:
        return False, "", str(exc)


def _normalize_ver_tag(ver: str) -> str:
    return str(ver or "").strip().lstrip("vV").strip()


def check_tool_update(
    tool: ToolItem,
    client: GitHubClient,
    catalog_manifest: Any = None,
) -> tuple[bool, GitHubRelease | None, str]:
    if not tool.is_online_managed:
        return False, None, ""

    from .self_updater import is_newer_launcher_version

    # 1. Prefer static catalog.json manifest when provided
    if catalog_manifest is not None:
        entry = catalog_manifest.find_tool(tool.catalog_tool_id or tool.id, tool.repo_url)
        if entry is not None:
            tool.last_checked_at = datetime.now(timezone.utc).isoformat()
            eligible = [
                r for r in entry.releases if tool.channel == "prerelease" or r.channel != "prerelease"
            ]
            if not eligible:
                eligible = list(entry.releases)
            if not eligible:
                tool.latest_available_version = ""
                return False, None, ""
            latest = eligible[0]
            if not tool.installed_version:
                newer = True
            elif any(ch.isdigit() for ch in latest.version) or any(ch.isdigit() for ch in tool.installed_version):
                newer = is_newer_launcher_version(latest.version, tool.installed_version)
            else:
                newer = _normalize_ver_tag(latest.version) != _normalize_ver_tag(tool.installed_version)
            if newer:
                tool.latest_available_version = latest.version
                return True, latest.to_github_release(), latest.version
            tool.latest_available_version = ""
            return False, None, ""
        if tool.source_type == "catalog":
            tool.last_checked_at = datetime.now(timezone.utc).isoformat()
            return False, None, ""

    if tool.source_type == "catalog" or not tool.repo_url:
        return False, None, ""

    # 2. Fallback for third-party GitHub repos: token-free releases.atom / tags.atom
    owner, repo = parse_github_repo_url(tool.repo_url)
    releases, new_etag, not_modified = client.fetch_releases_atom(owner, repo, etag=tool.etag)
    tool.last_checked_at = datetime.now(timezone.utc).isoformat()
    if new_etag:
        tool.etag = new_etag
    if not_modified or not releases:
        return False, None, ""

    eligible = [r for r in releases if tool.channel == "prerelease" or not r.prerelease]
    if not eligible:
        eligible = releases
    latest = eligible[0]
    if latest.tag_name and _normalize_ver_tag(latest.tag_name) != _normalize_ver_tag(tool.installed_version):
        client.enrich_release_assets(owner, repo, latest)
        tool.latest_available_version = latest.tag_name
        return True, latest, latest.tag_name
    tool.latest_available_version = ""
    return False, None, ""
