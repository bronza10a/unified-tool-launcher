"""Offline self-updater for the single-file .exe with SHA-256 verification and .bak rollback."""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from ctypes import wintypes
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from src.action_journal import get_action_journal
from src.paths import (
    get_app_dir,
    get_backups_dir,
    get_data_dir,
    get_scripts_dir,
    get_update_logs_dir,
    get_updates_dir,
    is_frozen,
)
from src.version import APP_VERSION
from src.win_utils import clean_child_env

LAUNCHER_GITHUB_OWNER = "bronza10a"
LAUNCHER_GITHUB_REPO = "unified-tool-launcher"
LAUNCHER_GITHUB_REPO_URL = f"https://github.com/{LAUNCHER_GITHUB_OWNER}/{LAUNCHER_GITHUB_REPO}"
LAUNCHER_EXE_ASSET_NAME = "UnifiedToolLauncher.exe"
LAUNCHER_SETUP_ASSET_NAME = "UnifiedToolLauncher_Setup.exe"
LAUNCHER_SUMS_ASSET_NAME = "SHA256SUMS.txt"


@dataclass
class LauncherUpdateCheckResult:
    update_available: bool
    current_version: str
    latest_version: str = ""
    release: Any = None
    exe_asset: Any = None
    expected_sha256: str = ""
    setup_asset: Any = None
    expected_setup_sha256: str = ""
    etag: str = ""
    not_modified: bool = False
    error: str = ""
    all_releases: list[Any] = field(default_factory=list)
    from_cache: bool = False
    is_stale_cache: bool = False
    cache_warning: str = ""
    fetched_at_iso: str = ""


def _split_version_tag(version_str: str) -> tuple[str, bool]:
    raw = str(version_str or "").strip()
    if raw.startswith(("v", "V")):
        raw = raw[1:].strip()
    core = raw.split("+", 1)[0]
    has_prerelease = "-" in core
    if has_prerelease:
        core = core.split("-", 1)[0]
    return core, has_prerelease


def _core_version_tuple(core: str) -> tuple[int, ...]:
    nums = [int(n) for n in re.findall(r"\d+", core)]
    if not nums:
        return (0, 0, 0, 0)
    while len(nums) < 4:
        nums.append(0)
    return tuple(nums[:4])


def is_newer_launcher_version(remote_tag: str, current_version: str = APP_VERSION) -> bool:
    """Return True only when remote_tag represents a strictly newer launcher version."""
    remote_core, remote_pre = _split_version_tag(remote_tag)
    if not re.search(r"\d", remote_core):
        return False
    cur_core, cur_pre = _split_version_tag(current_version)
    r_tup = _core_version_tuple(remote_core)
    c_tup = _core_version_tuple(cur_core)
    if r_tup != c_tup:
        return r_tup > c_tup
    return bool(cur_pre and not remote_pre)


def is_installer_path(path: Path | str | None) -> bool:
    """Return True if path points to a Setup installer binary rather than the portable .exe."""
    if not path:
        return False
    name = Path(path).name.lower()
    return name.endswith(".exe") and "setup" in name


def pick_launcher_setup_asset(release: Any) -> Any:
    """Select UnifiedToolLauncher_Setup.exe (or fallback *setup*.exe asset) from a GitHubRelease."""
    assets = list(getattr(release, "assets", None) or [])
    if not assets:
        return None
    for asset in assets:
        if getattr(asset, "is_source_zipball", False):
            continue
        if str(getattr(asset, "name", "") or "").lower() == LAUNCHER_SETUP_ASSET_NAME.lower():
            return asset
    for asset in assets:
        if getattr(asset, "is_source_zipball", False):
            continue
        low = str(getattr(asset, "name", "") or "").lower()
        if low.endswith(".exe") and "setup" in low:
            return asset
    return None


def pick_launcher_exe_asset(release: Any) -> Any:
    """Select UnifiedToolLauncher.exe (or fallback first non-setup .exe asset) from a GitHubRelease."""
    assets = list(getattr(release, "assets", None) or [])
    if not assets:
        return None
    for asset in assets:
        if getattr(asset, "is_source_zipball", False):
            continue
        if str(getattr(asset, "name", "") or "").lower() == LAUNCHER_EXE_ASSET_NAME.lower():
            return asset
    for asset in assets:
        if getattr(asset, "is_source_zipball", False):
            continue
        low = str(getattr(asset, "name", "") or "").lower()
        if low.endswith(".exe") and "setup" not in low:
            return asset
    return None


def _parse_sha256_for_asset(text: str, asset_name: str) -> str:
    if not text:
        return ""
    target = re.escape(asset_name) if asset_name else r"UnifiedToolLauncher\.exe"
    m = re.search(rf"([0-9a-fA-F]{{64}})\s+\*?`?{target}", text, flags=re.IGNORECASE)
    if m:
        return m.group(1).lower()
    if asset_name:
        return ""
    return ""


def extract_launcher_expected_sha256(release: Any, exe_asset: Any, client: Any = None) -> str:
    """Resolve expected SHA-256 for the launcher binary from asset digest, release notes, or SHA256SUMS.txt."""
    if release is None:
        return ""
    asset_name = str(getattr(exe_asset, "name", "") or LAUNCHER_EXE_ASSET_NAME)
    asset_sha = str(getattr(exe_asset, "sha256", "") or "").strip().lower()
    if re.fullmatch(r"[0-9a-f]{64}", asset_sha):
        return asset_sha

    body = str(getattr(release, "body", "") or "")
    from_body = _parse_sha256_for_asset(body, asset_name)
    if from_body:
        return from_body

    if client is None:
        return ""

    sums_asset = next(
        (
            a
            for a in (getattr(release, "assets", None) or [])
            if not getattr(a, "is_source_zipball", False)
            and str(getattr(a, "name", "") or "").lower() == LAUNCHER_SUMS_ASSET_NAME.lower()
            and int(getattr(a, "size", 0) or 0) <= 65536
        ),
        None,
    )
    if sums_asset is None:
        return ""

    try:
        with tempfile.TemporaryDirectory(prefix="utl_sums_") as tmp:
            sums_path = Path(tmp) / LAUNCHER_SUMS_ASSET_NAME
            client.download_file(
                sums_asset.download_url,
                sums_path,
                expected_size=int(getattr(sums_asset, "size", 0) or 0),
                expected_sha256=str(getattr(sums_asset, "sha256", "") or ""),
            )
            content = sums_path.read_text(encoding="utf-8", errors="replace")
            found = _parse_sha256_for_asset(content, asset_name)
            if found:
                return found
            lines = [ln.strip() for ln in content.splitlines() if ln.strip()]
            if len(lines) == 1:
                m = re.match(r"^([0-9a-fA-F]{64})(?:\s|$)", lines[0])
                if m:
                    return m.group(1).lower()
    except Exception:
        return ""
    return ""


def check_launcher_github_update(
    client: Any,
    current_version: str = APP_VERSION,
    etag: str = "",
) -> LauncherUpdateCheckResult:
    """Check GitHub Releases of bronza10a/unified-tool-launcher for a newer stable launcher build."""
    try:
        releases, new_etag, not_modified = client.fetch_releases(
            LAUNCHER_GITHUB_OWNER,
            LAUNCHER_GITHUB_REPO,
            etag=etag,
        )
        if not_modified:
            return LauncherUpdateCheckResult(
                update_available=False,
                current_version=current_version,
                etag=new_etag,
                not_modified=True,
            )
        eligible = [
            r
            for r in (releases or [])
            if not getattr(r, "prerelease", False) and not getattr(r, "is_tag_fallback", False)
        ]
        if not eligible:
            return LauncherUpdateCheckResult(
                update_available=False,
                current_version=current_version,
                etag=new_etag,
            )
        latest = eligible[0]
        latest_tag = str(getattr(latest, "tag_name", "") or "").strip()
        newer = is_newer_launcher_version(latest_tag, current_version)
        exe_asset = pick_launcher_exe_asset(latest)
        setup_asset = pick_launcher_setup_asset(latest)
        sha = extract_launcher_expected_sha256(latest, exe_asset, client=None) if exe_asset is not None else ""
        setup_sha = extract_launcher_expected_sha256(latest, setup_asset, client=None) if setup_asset is not None else ""
        return LauncherUpdateCheckResult(
            update_available=newer,
            current_version=current_version,
            latest_version=latest_tag,
            release=latest,
            exe_asset=exe_asset,
            expected_sha256=sha,
            setup_asset=setup_asset,
            expected_setup_sha256=setup_sha,
            etag=new_etag,
        )
    except Exception as exc:
        return LauncherUpdateCheckResult(
            update_available=False,
            current_version=current_version,
            etag=etag,
            error=str(exc),
        )


def check_launcher_catalog_update(
    catalog_client: Any,
    current_version: str = APP_VERSION,
    channel: str = "stable",
    force_refresh: bool = False,
) -> LauncherUpdateCheckResult:
    """Check static catalog.json for launcher updates and full version history (no API / token)."""
    res = catalog_client.fetch_catalog(force_refresh=force_refresh)
    if res.manifest is None:
        return LauncherUpdateCheckResult(
            update_available=False,
            current_version=current_version,
            error=res.error or "Не удалось загрузить catalog.json.",
        )

    all_releases = list(res.manifest.launcher or [])
    eligible = [
        r for r in all_releases if channel == "prerelease" or str(getattr(r, "channel", "stable")) != "prerelease"
    ]
    if not eligible:
        return LauncherUpdateCheckResult(
            update_available=False,
            current_version=current_version,
            all_releases=all_releases,
            etag=res.etag,
            not_modified=res.not_modified,
            from_cache=res.from_cache,
            is_stale_cache=res.is_stale,
            cache_warning=res.warning,
            fetched_at_iso=res.fetched_at_iso,
        )

    latest = eligible[0]
    latest_ver = str(getattr(latest, "version", "") or "").strip()
    newer = is_newer_launcher_version(latest_ver, current_version)
    gh_rel = latest.to_github_release()
    exe_asset = pick_launcher_exe_asset(gh_rel)
    setup_asset = pick_launcher_setup_asset(gh_rel)
    sha = str(getattr(latest, "sha256", "") or "").strip().lower()
    setup_sha = str(getattr(latest, "installer_sha256", "") or "").strip().lower()
    return LauncherUpdateCheckResult(
        update_available=newer,
        current_version=current_version,
        latest_version=latest_ver,
        release=gh_rel,
        exe_asset=exe_asset,
        expected_sha256=sha,
        setup_asset=setup_asset,
        expected_setup_sha256=setup_sha,
        etag=res.etag,
        not_modified=res.not_modified,
        all_releases=all_releases,
        from_cache=res.from_cache,
        is_stale_cache=res.is_stale,
        cache_warning=res.warning,
        fetched_at_iso=res.fetched_at_iso,
    )


def _fetch_sha256_from_sums_url(
    catalog_client: Any,
    artifact_url: str,
    asset_name: str,
) -> str:
    if not artifact_url or "/" not in artifact_url:
        return ""
    sums_url = artifact_url.rsplit("/", 1)[0] + f"/{LAUNCHER_SUMS_ASSET_NAME}"
    try:
        with tempfile.TemporaryDirectory(prefix="utl_sums_") as tmp_s:
            sums_path = Path(tmp_s) / LAUNCHER_SUMS_ASSET_NAME
            catalog_client.download_verified(
                sums_url,
                sums_path,
                expected_sha256="",
                require_sha256=False,
            )
            content = sums_path.read_text(encoding="utf-8", errors="replace")
            found = _parse_sha256_for_asset(content, asset_name)
            if not found:
                lines = [ln.strip() for ln in content.splitlines() if ln.strip()]
                if len(lines) == 1:
                    m = re.match(r"^([0-9a-fA-F]{64})(?:\s|$)", lines[0])
                    if m:
                        found = m.group(1).lower()
            return found
    except Exception:
        return ""


def _resolve_updates_target_dir(dest_dir: Path | None = None) -> Path:
    if dest_dir is not None:
        target_dir = Path(dest_dir)
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            return target_dir
        except OSError:
            pass
    try:
        return get_updates_dir()
    except OSError:
        target_dir = Path(tempfile.gettempdir()) / "utl_updates"
        target_dir.mkdir(parents=True, exist_ok=True)
        return target_dir


def download_launcher_catalog_release(
    launcher_rel: Any,
    catalog_client: Any,
    dest_dir: Path | None = None,
    progress_cb: Callable[[int, int, str], None] | None = None,
    cancel_event: threading.Event | None = None,
    *,
    prefer_installer: bool = True,
) -> tuple[bool, Path | None, UpdateBinaryInfo | None, str]:
    """Download a launcher release from catalog.json (preferring Setup.exe with fallback to portable .exe)."""
    ver = str(getattr(launcher_rel, "version", "") or "release").strip()
    inst_url = str(getattr(launcher_rel, "installer_url", "") or "").strip()
    inst_sha = str(getattr(launcher_rel, "installer_sha256", "") or "").strip().lower()
    inst_size = max(0, int(getattr(launcher_rel, "installer_size", 0) or 0))

    exe_url = str(getattr(launcher_rel, "url", "") or "").strip()
    exe_sha = str(getattr(launcher_rel, "sha256", "") or "").strip().lower()
    exe_size = max(0, int(getattr(launcher_rel, "size", 0) or 0))

    use_installer = False
    url = ""
    sha = ""
    size = 0

    if prefer_installer and inst_url:
        if not re.fullmatch(r"[0-9a-f]{64}", inst_sha):
            inst_sha = _fetch_sha256_from_sums_url(catalog_client, inst_url, LAUNCHER_SETUP_ASSET_NAME)
        if re.fullmatch(r"[0-9a-f]{64}", inst_sha):
            use_installer = True
            url, sha, size = inst_url, inst_sha, inst_size

    if not use_installer:
        if not exe_url:
            return False, None, None, "В манифесте не указана ссылка на скачивание."
        url, sha, size = exe_url, exe_sha, exe_size
        if not re.fullmatch(r"[0-9a-f]{64}", sha) and url.lower().endswith(f"/{LAUNCHER_EXE_ASSET_NAME.lower()}"):
            sha = _fetch_sha256_from_sums_url(catalog_client, url, LAUNCHER_EXE_ASSET_NAME)

    if not re.fullmatch(r"[0-9a-f]{64}", sha):
        return False, None, None, "В манифесте отсутствует корректный SHA-256 для этой версии."

    target_dir = _resolve_updates_target_dir(dest_dir)
    safe_tag = re.sub(r"[^A-Za-z0-9._-]+", "_", ver).strip("._") or "release"
    filename = (
        f"UnifiedToolLauncher_Setup_{safe_tag}.exe"
        if use_installer
        else f"UnifiedToolLauncher_{safe_tag}.exe"
    )
    dest_path = target_dir / filename
    try:
        catalog_client.download_verified(
            url,
            dest_path,
            expected_sha256=sha,
            expected_size=size,
            require_sha256=True,
            progress_cb=progress_cb,
            cancel_event=cancel_event,
        )
    except Exception as exc:
        dest_path.unlink(missing_ok=True)
        return False, None, None, str(exc)

    info = inspect_update_binary(dest_path)
    if not info.pe_valid:
        dest_path.unlink(missing_ok=True)
        return False, None, info, info.error or "Некорректный PE-файл."
    if info.sha256.lower() != sha:
        dest_path.unlink(missing_ok=True)
        return False, None, info, "Проверка целостности SHA-256 не пройдена."
    return True, dest_path, info, ""


def download_launcher_github_update(
    release: Any,
    exe_asset: Any,
    client: Any,
    dest_dir: Path | None = None,
    expected_sha256: str = "",
    progress_cb: Callable[[int, int, str], None] | None = None,
    cancel_event: threading.Event | None = None,
    *,
    setup_asset: Any = None,
    expected_setup_sha256: str = "",
    prefer_installer: bool = True,
) -> tuple[bool, Path | None, UpdateBinaryInfo | None, str]:
    """Download a launcher release from GitHub (preferring Setup.exe with fallback to portable .exe)."""
    if release is None:
        return False, None, None, "Релиз не найден."

    chosen_setup = setup_asset if setup_asset is not None else pick_launcher_setup_asset(release)
    use_installer = bool(prefer_installer and chosen_setup is not None)
    asset = chosen_setup if use_installer else exe_asset
    if asset is None:
        return False, None, None, "В релизе не найден файл UnifiedToolLauncher.exe или UnifiedToolLauncher_Setup.exe."

    sha = (expected_setup_sha256 if use_installer else expected_sha256).strip().lower()
    if not sha:
        sha = extract_launcher_expected_sha256(release, asset, client=client)

    target_dir = _resolve_updates_target_dir(dest_dir)
    raw_tag = str(getattr(release, "tag_name", "") or "latest")
    safe_tag = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_tag).strip("._") or "latest"
    filename = (
        f"UnifiedToolLauncher_Setup_{safe_tag}.exe"
        if use_installer
        else f"UnifiedToolLauncher_{safe_tag}.exe"
    )
    dest_path = target_dir / filename

    try:
        client.download_file(
            asset.download_url,
            dest_path,
            expected_size=int(getattr(asset, "size", 0) or 0),
            expected_sha256=sha,
            progress_cb=progress_cb,
            cancel_event=cancel_event,
        )
    except Exception as exc:
        dest_path.unlink(missing_ok=True)
        return False, None, None, str(exc)

    info = inspect_update_binary(dest_path)
    if not info.pe_valid:
        dest_path.unlink(missing_ok=True)
        return False, None, info, info.error or "Некорректный PE-файл."
    if sha and info.sha256.lower() != sha.lower():
        dest_path.unlink(missing_ok=True)
        return False, None, info, "Проверка целостности SHA-256 не пройдена."
    return True, dest_path, info, ""


@dataclass
class UpdateBinaryInfo:
    path: Path
    size_bytes: int
    sha256: str
    pe_valid: bool
    file_version: str
    error: str = ""


def compute_file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def read_pe_file_version(path: Path) -> str:
    """Read VS_FIXEDFILEINFO FileVersion using WinAPI version.dll (no external packages)."""
    if sys.platform != "win32" or not path.exists():
        return ""
    try:
        version_dll = ctypes.windll.version
        version_dll.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
        version_dll.GetFileVersionInfoSizeW.restype = wintypes.DWORD
        version_dll.GetFileVersionInfoW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
        ]
        version_dll.GetFileVersionInfoW.restype = wintypes.BOOL
        version_dll.VerQueryValueW.argtypes = [
            ctypes.c_void_p,
            wintypes.LPCWSTR,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(wintypes.UINT),
        ]
        version_dll.VerQueryValueW.restype = wintypes.BOOL

        dummy = wintypes.DWORD(0)
        size = int(version_dll.GetFileVersionInfoSizeW(str(path), ctypes.byref(dummy)))
        if size <= 0:
            return ""
        buf = ctypes.create_string_buffer(size)
        if not version_dll.GetFileVersionInfoW(str(path), 0, size, buf):
            return ""
        lp_buf = ctypes.c_void_p()
        cb_len = wintypes.UINT(0)
        if not version_dll.VerQueryValueW(buf, "\\", ctypes.byref(lp_buf), ctypes.byref(cb_len)):
            return ""
        if cb_len.value < 52 or not lp_buf.value:
            return ""

        class _VS_FIXEDFILEINFO(ctypes.Structure):
            _fields_ = [
                ("dwSignature", wintypes.DWORD),
                ("dwStrucVersion", wintypes.DWORD),
                ("dwFileVersionMS", wintypes.DWORD),
                ("dwFileVersionLS", wintypes.DWORD),
            ]

        info = _VS_FIXEDFILEINFO.from_address(lp_buf.value)
        if info.dwSignature != 0xFEEF04BD:
            return ""
        major = (info.dwFileVersionMS >> 16) & 0xFFFF
        minor = info.dwFileVersionMS & 0xFFFF
        build = (info.dwFileVersionLS >> 16) & 0xFFFF
        rev = info.dwFileVersionLS & 0xFFFF
        return f"{major}.{minor}.{build}.{rev}"
    except Exception:
        return ""


def inspect_update_binary(exe_path: Path | str) -> UpdateBinaryInfo:
    p = Path(exe_path)
    if not p.exists() or not p.is_file():
        return UpdateBinaryInfo(p, 0, "", False, "", error="Файл не найден.")
    try:
        size = p.stat().st_size
        with open(p, "rb") as fh:
            header = fh.read(2)
        pe_valid = header == b"MZ" and size > 1024
        if not pe_valid:
            return UpdateBinaryInfo(p, size, "", False, "", error="Файл не является корректным Windows PE (.exe).")
        sha = compute_file_sha256(p)
        ver = read_pe_file_version(p)
        return UpdateBinaryInfo(p, size, sha, True, ver)
    except OSError as exc:
        return UpdateBinaryInfo(p, 0, "", False, "", error=str(exc))


def get_managed_launcher_backup_dir(data_dir: Path | None = None) -> Path:
    bdir = get_backups_dir(data_dir) / "launcher_prev"
    bdir.mkdir(parents=True, exist_ok=True)
    return bdir


def stage_current_launcher_backup(
    exe_path: Path | None = None,
    version: str = APP_VERSION,
    data_dir: Path | None = None,
) -> Path | None:
    """Copy current launcher executable into data\\backups\\launcher_prev\\ with metadata for offline rollback."""
    src = Path(exe_path).resolve() if exe_path is not None else (Path(sys.executable).resolve() if is_frozen() else None)
    if src is None or not src.is_file():
        return None
    try:
        bdir = get_managed_launcher_backup_dir(data_dir)
        dst = bdir / LAUNCHER_EXE_ASSET_NAME
        shutil.copy2(src, dst)
        meta = {
            "version": str(version or APP_VERSION),
            "sha256": compute_file_sha256(dst),
            "created_at": datetime.now(timezone.utc).isoformat(),
            "source_name": src.name,
        }
        (bdir / "backup_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return dst
    except OSError:
        return None


def get_launcher_backup_info(data_dir: Path | None = None) -> dict[str, Any] | None:
    """Return path and metadata of the most recent local backup for offline launcher rollback."""
    candidates: list[dict[str, Any]] = []
    if is_frozen():
        cur = Path(sys.executable).resolve()
        bak = cur.with_name(f"{cur.name}.bak")
        if bak.is_file():
            candidates.append(
                {
                    "path": bak,
                    "version": read_pe_file_version(bak),
                    "created_at": datetime.fromtimestamp(bak.stat().st_mtime, tz=timezone.utc).isoformat(),
                }
            )
    managed_dir = get_backups_dir(data_dir) / "launcher_prev"
    managed_exe = managed_dir / LAUNCHER_EXE_ASSET_NAME
    if managed_exe.is_file():
        ver = ""
        created_at = ""
        meta_file = managed_dir / "backup_meta.json"
        if meta_file.is_file():
            try:
                meta = json.loads(meta_file.read_text(encoding="utf-8"))
                ver = str(meta.get("version") or "").strip()
                created_at = str(meta.get("created_at") or "").strip()
            except Exception:
                pass
        if not ver:
            ver = read_pe_file_version(managed_exe)
        candidates.append({"path": managed_exe, "version": ver, "created_at": created_at})
    if not candidates:
        return None
    candidates.sort(key=lambda item: item.get("created_at") or "", reverse=True)
    return candidates[0]


def get_current_exe_backup_path(data_dir: Path | None = None) -> Path | None:
    info = get_launcher_backup_info(data_dir)
    return info["path"] if info is not None else None


def backup_user_configs_before_update(
    data_dir: Path | None = None,
    version: str = APP_VERSION,
) -> Path | None:
    """Save settings/tools/profiles/scheduler configs and scripts listing into data\\backups\\."""
    base = data_dir if data_dir is not None else get_data_dir()
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    safe_ver = re.sub(r"[^A-Za-z0-9._-]+", "_", str(version or APP_VERSION)).strip("._") or "unknown"
    backup_dir = get_backups_dir(base) / f"pre_update_{ts}_v{safe_ver}"
    try:
        backup_dir.mkdir(parents=True, exist_ok=True)
        for fname in ("settings.json", "tools.json", "profiles.json", "scheduler.json"):
            src_f = base / fname
            if src_f.is_file():
                shutil.copy2(src_f, backup_dir / fname)
        scripts_dir = get_scripts_dir(base)
        script_files = sorted(
            str(p.relative_to(scripts_dir))
            for p in scripts_dir.rglob("*")
            if p.is_file()
        )
        manifest = {
            "version": str(version or APP_VERSION),
            "created_at": datetime.now(timezone.utc).isoformat(),
            "data_dir": str(base),
            "scripts": script_files,
        }
        (backup_dir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return backup_dir
    except OSError:
        return None


def cleanup_stale_update_files(updates_dir: Path | None = None) -> int:
    """Delete leftover downloaded installers, binaries, and helper .cmd files from updates dir."""
    target = Path(updates_dir) if updates_dir is not None else get_updates_dir()
    if not target.is_dir():
        return 0
    removed = 0
    patterns = (
        "UnifiedToolLauncher_Setup_*.exe",
        "UnifiedToolLauncher_*.exe",
        "utl_update_*.cmd",
        "utl_self_update_*.cmd",
        "pending_cleanup.txt",
    )
    for pat in patterns:
        for item in target.glob(pat):
            try:
                if item.is_file():
                    item.unlink(missing_ok=True)
                    removed += 1
            except OSError:
                continue
    return removed


def launch_installer_self_update(
    setup_exe_path: Path | str,
    *,
    app_dir: Path | None = None,
    silent: bool = True,
) -> tuple[bool, str]:
    """Schedule silent Inno Setup upgrade over current <AppDir> via helper .cmd after this process exits."""
    if not is_frozen():
        return (
            False,
            "Автоматическое обновление через установщик доступно только в собранном UnifiedToolLauncher.exe.",
        )
    setup_path = Path(setup_exe_path).resolve()
    if not setup_path.is_file():
        return False, "Файл установщика не найден."

    target_dir = Path(app_dir).resolve() if app_dir is not None else get_app_dir().resolve()
    stage_current_launcher_backup(Path(sys.executable).resolve(), version=APP_VERSION)
    backup_dir = backup_user_configs_before_update(version=APP_VERSION)

    updates_dir = _resolve_updates_target_dir()
    logs_dir = get_update_logs_dir()
    update_log = logs_dir / "update.log"
    error_log = logs_dir / "update_error.log"

    pid = os.getpid()
    fd, cmd_path_str = tempfile.mkstemp(prefix="utl_update_", suffix=".cmd", dir=str(updates_dir))
    os.close(fd)
    cmd_path = Path(cmd_path_str)

    silent_flags = "/SILENT /SUPPRESSMSGBOXES" if silent else ""
    script = f"""@echo off
chcp 65001 >nul
set /a WAIT_COUNT=0
:waitloop
tasklist /FI "PID eq {pid}" 2>nul | find "{pid}" >nul
if not errorlevel 1 (
    set /a WAIT_COUNT+=1
    if %WAIT_COUNT% GEQ 15 goto runsetup
    timeout /t 1 /nobreak >nul
    goto waitloop
)
:runsetup
set "_PYI_APPLICATION_HOME_DIR="
set "_PYI_ARCHIVE_FILE="
set "_PYI_PARENT_PROCESS_LEVEL="
set "_PYI_SPLASH_IPC="
set "QT_PLUGIN_PATH="
"{setup_path}" {silent_flags} /CLOSEAPPLICATIONS /DIR="{target_dir}" /LOG="{update_log}"
set "UPD_ERR=%ERRORLEVEL%"
if "%UPD_ERR%"=="0" (
    del /Q "{setup_path}" >nul 2>&1
) else (
    echo [%DATE% %TIME%] Setup failed with exit code %UPD_ERR%: "{setup_path}" >> "{error_log}"
)
del "%~f0" >nul 2>&1
"""
    try:
        cmd_path.write_text(script, encoding="utf-8")
        details = f"Setup: {setup_path.name}, DIR: {target_dir}"
        if backup_dir is not None:
            details += f", backup: {backup_dir.name}"
        get_action_journal().log(
            "self_update_installer",
            f"Обновление лаунчера через Setup.exe (из {APP_VERSION})",
            details,
        )
        subprocess.Popen(
            ["cmd.exe", "/c", str(cmd_path)],
            cwd=str(target_dir),
            env=clean_child_env(),
            close_fds=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        return True, "Обновление через установщик запущено. Приложение сейчас закроется и обновится."
    except Exception as exc:
        cmd_path.unlink(missing_ok=True)
        return False, f"Ошибка запуска установщика: {exc}"


def launch_offline_self_update(new_exe_path: Path | str, *, is_rollback: bool = False) -> tuple[bool, str]:
    """Schedule replacement of the running .exe via temp .cmd after this process exits."""
    if not is_frozen():
        return (
            False,
            "Подмена исполняемого файла доступна только в собранном UnifiedToolLauncher.exe (сейчас запуск из исходников).",
        )
    src = Path(new_exe_path).resolve()
    dst = Path(sys.executable).resolve()
    bak = dst.with_name(f"{dst.name}.bak")
    if not src.exists():
        return False, "Файл обновления не найден."

    if not is_rollback:
        stage_current_launcher_backup(dst, version=APP_VERSION)
        backup_user_configs_before_update(version=APP_VERSION)

    pid = os.getpid()
    fd, cmd_path_str = tempfile.mkstemp(prefix="utl_self_update_", suffix=".cmd")
    os.close(fd)
    cmd_path = Path(cmd_path_str)

    if is_rollback:
        script = f"""@echo off
chcp 65001 >nul
:waitloop
tasklist /FI "PID eq {pid}" 2>nul | find "{pid}" >nul
if not errorlevel 1 (
    timeout /t 1 /nobreak >nul
    goto waitloop
)
copy /Y "{src}" "{dst}.new" >nul
if errorlevel 1 exit /b 1
move /Y "{dst}.new" "{dst}" >nul
set "_PYI_APPLICATION_HOME_DIR="
set "_PYI_ARCHIVE_FILE="
set "_PYI_PARENT_PROCESS_LEVEL="
set "_PYI_SPLASH_IPC="
set "QT_PLUGIN_PATH="
start "" "{dst}"
del "%~f0" >nul 2>&1
"""
    else:
        script = f"""@echo off
chcp 65001 >nul
:waitloop
tasklist /FI "PID eq {pid}" 2>nul | find "{pid}" >nul
if not errorlevel 1 (
    timeout /t 1 /nobreak >nul
    goto waitloop
)
copy /Y "{dst}" "{bak}" >nul
copy /Y "{src}" "{dst}.new" >nul
if errorlevel 1 (
    del "{dst}.new" >nul 2>&1
    exit /b 1
)
move /Y "{dst}.new" "{dst}" >nul
set "_PYI_APPLICATION_HOME_DIR="
set "_PYI_ARCHIVE_FILE="
set "_PYI_PARENT_PROCESS_LEVEL="
set "_PYI_SPLASH_IPC="
set "QT_PLUGIN_PATH="
start "" "{dst}"
del "%~f0" >nul 2>&1
"""

    try:
        cmd_path.write_text(script, encoding="utf-8")
        get_action_journal().log(
            "self_update_rollback" if is_rollback else "self_update",
            "Откат лаунчера из .bak" if is_rollback else f"Офлайн-обновление лаунчера (из {APP_VERSION})",
            f"Источник: {src.name}",
            undo_kind="" if is_rollback else "self_update_bak",
            undo_payload={} if is_rollback else {"bak_path": str(bak)},
        )
        subprocess.Popen(
            ["cmd.exe", "/c", str(cmd_path)],
            cwd=str(Path(sys.executable).resolve().parent),
            env=clean_child_env(),
            close_fds=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        return True, "Обновление запущено. Приложение сейчас перезапустится."
    except Exception as exc:
        cmd_path.unlink(missing_ok=True)
        return False, f"Ошибка запуска обновления: {exc}"
